import base64
import io
import os
from typing import Annotated, Any, cast

import pypdf
from loguru import logger
from models.pdf_read import (
    FormFieldInfo,
    ImageInfo,
    PdfPagesRead,
    ReadPdfPagesResult,
    StrikethroughInfo,
)
from PIL import Image
from pydantic import Field
from pypdf.errors import FileNotDecryptedError
from pypdf.generic import DictionaryObject, TextStringObject
from utils.decorators import make_async_background
from utils.image_cache import (
    IMAGE_CACHE,
    IMAGE_QUALITY,
    MAX_IMAGE_HEIGHT,
    MAX_IMAGE_WIDTH,
)
from utils.path_utils import PathTraversalError, resolve_under_root
from utils.pdf_encoding import apply_winansi_bullet_mapping
from utils.pdf_protection import (
    PASSWORD_PROTECTED_NOTE,
    PdfPasswordIncorrectError,
    PdfPasswordRequiredError,
    image_cache_prefix,
    password_error_message,
    password_protected_error,
    unlock_pdf_bytes,
)
from utils.schema import GeminiBaseModel
from utils.structured_output import StructuredText

# Maximum file size to load (100MB)
MAX_FILE_SIZE_BYTES = 100 * 1024 * 1024

# pypdf's layout extractor walks the page content stream only, so text drawn
# through a Form XObject, rotated text, and text in a font it cannot interpret
# are dropped from its output. pypdf's plain extractor follows those paths, so
# it is the yardstick for whether layout mode saw the whole page. Layout mode is
# kept while it stays this close to the plain character count; below that it has
# lost content, and complete text matters more than column alignment.
LAYOUT_COMPLETENESS_RATIO = 0.95

# Real documents embed image XObjects Pillow refuses — JPEG2000 and JBIG2
# streams, CCITT masks, bytes whose length disagrees with /Width x /Height. That
# is a property of the document rather than a malfunction, so the note the caller
# gets has to be short and identical on every read of the same file. The
# exception's repr is neither: it names the `_io.BytesIO` buffer Pillow was
# handed, including its process memory address, which changes between calls.
UNDECODABLE_IMAGE_NOTE = (
    "Page {page_num}: an embedded image could not be decoded and was skipped"
)

# A page with no text layer (a scan, a photo, a page drawn as outlines) has no
# characters to extract. The note names no tool, deliberately: a rollout can
# serve this server's tools under per-world aliases, and a tool result is passed
# back to the model verbatim, so it describes the capability instead.
NO_TEXT_NOTE = (
    "Page {page_num}: no text extracted (the page may be scanned or image-only); "
    "view a rendered image of the page to read it"
)


def _visible_char_count(text: str) -> int:
    """Count the characters a reader would see, ignoring layout padding.

    Layout mode pads with spaces and newlines to place text horizontally, so raw
    lengths are not comparable between the two extractors.
    """
    return len("".join(text.split()))


def _compress_image_to_base64(
    image_bytes: bytes, width: int, height: int, color_space: str
) -> str:
    """Compress and convert image to base64.

    Args:
        image_bytes: Raw image bytes from PDF (already decompressed by pypdf)
        width: Image width in pixels
        height: Image height in pixels
        color_space: PDF color space (e.g., /DeviceRGB, /DeviceGray, /DeviceCMYK)

    Returns:
        Base64 encoded string of compressed JPEG image
    """
    try:
        # Determine PIL mode from PDF color space
        if color_space == "/DeviceRGB":
            mode = "RGB"
        elif color_space == "/DeviceGray":
            mode = "L"
        elif color_space == "/DeviceCMYK":
            mode = "CMYK"
        else:
            # Try to decode as RGB by default
            mode = "RGB"

        # Create PIL Image from raw bytes
        try:
            img = Image.frombytes(mode, (width, height), image_bytes)
        except ValueError:
            buffer = io.BytesIO(image_bytes)
            img = Image.open(buffer)

        if img.mode in ("RGBA", "LA"):
            background = Image.new("RGB", img.size, (255, 255, 255))
            background.paste(img, mask=img.split()[-1])
            img = background
        elif img.mode == "P":
            img = img.convert("RGBA")
            background = Image.new("RGB", img.size, (255, 255, 255))
            background.paste(img, mask=img.split()[-1])
            img = background
        elif img.mode == "CMYK":
            img = img.convert("RGB")
        elif img.mode != "RGB" and img.mode != "L":
            img = img.convert("RGB")

        if img.width > MAX_IMAGE_WIDTH or img.height > MAX_IMAGE_HEIGHT:
            img.thumbnail((MAX_IMAGE_WIDTH, MAX_IMAGE_HEIGHT), Image.Resampling.LANCZOS)

        output_buffer = io.BytesIO()
        img.save(output_buffer, format="JPEG", quality=IMAGE_QUALITY, optimize=True)
        compressed_bytes = output_buffer.getvalue()

        return base64.b64encode(compressed_bytes).decode("utf-8")

    except Exception:
        raise


def _extract_images_from_page(
    page: pypdf.PageObject,
    page_num: int,
    cache_prefix: str,
    errors: list[str] | None = None,
) -> list[ImageInfo]:
    """Extract images from a PDF page and store in memory cache.

    Args:
        page: PyPDF page object
        page_num: Page number (1-indexed)
        cache_prefix: Cache key prefix from ``image_cache_prefix``: the resolved
            physical path of the PDF (per-actor roots keep cached images
            tenant-scoped), plus a password token when the document needed one
        errors: Optional list to append error messages to

    Returns:
        List of ImageInfo objects for images found on the page
    """
    images = []

    try:
        resources = page.get("/Resources")
        if resources is None:
            return images

        xobjects = resources.get("/XObject")
        if xobjects is None:
            return images

        image_count = 0
        for _xobj_idx, (obj_name, obj_ref) in enumerate(xobjects.items()):
            try:
                obj = obj_ref.get_object()

                if obj.get("/Subtype") != "/Image":
                    continue

                width = int(obj.get("/Width", 0))
                height = int(obj.get("/Height", 0))

                color_space = str(obj.get("/ColorSpace", "/DeviceRGB"))

                image_bytes = obj.get_data()

                base64_data = _compress_image_to_base64(
                    image_bytes, width, height, color_space
                )

                annotation_key = f"page{page_num}_img{image_count}"

                cache_key = f"{cache_prefix}::{annotation_key}"
                IMAGE_CACHE.set(cache_key, base64_data)

                image_info = ImageInfo(
                    annotation=annotation_key,
                    page_number=page_num,
                    image_index=image_count,
                    width=width if width > 0 else None,
                    height=height if height > 0 else None,
                )
                images.append(image_info)
                image_count += 1

            except Exception as exc:
                # The XObject name and the exception stay server-side: they are
                # the operator's handle on which image failed and why, and
                # neither is something the caller can act on.
                logger.debug(
                    f"read_pdf_pages: page {page_num} image {obj_name} "
                    f"could not be decoded: {repr(exc)}"
                )
                if errors is not None:
                    errors.append(UNDECODABLE_IMAGE_NOTE.format(page_num=page_num))
                continue

    except Exception as exc:
        if errors is not None:
            errors.append(f"Page {page_num} image extraction: {repr(exc)}")

    return images


def warm_page_image_cache(
    physical_path: str, page_num: int, password: str | None = None
) -> int:
    """Extract one page's embedded images into ``IMAGE_CACHE`` on demand.

    ``read_image`` calls this when an annotation is not cached, so retrieving an
    image never depends on a prior ``read_pdf_pages`` call in the same process.
    Only the requested page is parsed.

    Args:
        physical_path: Resolved physical path of the PDF
        page_num: Page number (1-indexed)
        password: The document's password, when it has a user password. The
            images are cached under ``image_cache_prefix(physical_path, ...)``.

    Returns:
        The number of images cached for that page.

    Raises:
        ValueError: The document is missing, unreadable, too large, or has no
            such page.
        PdfPasswordRequiredError / PdfPasswordIncorrectError: the document
            needs a password and none, or the wrong one, was given (both are
            ``ValueError`` subclasses).
    """
    if not os.path.exists(physical_path):
        raise ValueError("the document does not exist")
    if not os.path.isfile(physical_path):
        raise ValueError("the path is not a file")

    file_size = os.path.getsize(physical_path)
    if file_size > MAX_FILE_SIZE_BYTES:
        size_mb = file_size / (1024 * 1024)
        max_mb = MAX_FILE_SIZE_BYTES / (1024 * 1024)
        raise ValueError(
            f"the document is too large ({size_mb:.1f}MB, max {max_mb:.0f}MB)"
        )

    with open(physical_path, "rb") as f:
        file_bytes = f.read()

    file_bytes, unlocked = unlock_pdf_bytes(file_bytes, password)
    cache_prefix = image_cache_prefix(physical_path, password if unlocked else None)

    pdf_reader = pypdf.PdfReader(io.BytesIO(file_bytes))
    try:
        total_pages = len(pdf_reader.pages)
    except FileNotDecryptedError as exc:
        raise ValueError(PASSWORD_PROTECTED_NOTE) from exc
    if page_num < 1 or page_num > total_pages:
        raise ValueError(
            f"page {page_num} is out of range (the document has {total_pages} page(s))"
        )

    errors: list[str] = []
    images = _extract_images_from_page(
        pdf_reader.pages[page_num - 1], page_num, cache_prefix, errors
    )
    if errors:
        logger.warning(
            f"read_image: on-demand extraction of page {page_num} reported errors: {errors}"
        )
    return len(images)


def _extract_strikethrough_from_pypdf_page(
    page: pypdf.PageObject, page_num: int, errors: list[str] | None = None
) -> list[StrikethroughInfo]:
    """Extract StrikeOut annotations from a PDF page using pypdf.

    Args:
        page: PyPDF page object
        page_num: Page number (1-indexed)
        errors: Optional list to append error messages to

    Returns:
        List of StrikethroughInfo objects for StrikeOut annotations found on the page
    """
    strikethrough_items = []

    try:
        annotations = page.get("/Annots")
        if annotations is None:
            return strikethrough_items

        for annot_idx, annot_ref in enumerate(annotations):
            try:
                annot = annot_ref.get_object()
                subtype = annot.get("/Subtype")

                if subtype == "/StrikeOut":
                    contents = annot.get("/Contents")
                    if contents is not None:
                        if isinstance(contents, TextStringObject):
                            contents = str(contents)
                        elif isinstance(contents, bytes):
                            contents = contents.decode("utf-8", errors="replace")
                        else:
                            contents = str(contents) if contents else None
                    else:
                        contents = None

                    rect = annot.get("/Rect")
                    rect_coords = None
                    if rect:
                        try:
                            rect_coords = [float(x) for x in rect]
                        except (TypeError, ValueError):
                            rect_coords = None

                    strikethrough_info = StrikethroughInfo(
                        page_number=page_num,
                        contents=contents,
                        rect=rect_coords,
                    )
                    strikethrough_items.append(strikethrough_info)

            except Exception as exc:
                if errors is not None:
                    errors.append(
                        f"Page {page_num} annotation {annot_idx}: {repr(exc)}"
                    )
                continue

    except Exception as exc:
        if errors is not None:
            errors.append(f"Page {page_num} strikethrough extraction: {repr(exc)}")

    return strikethrough_items


# Interactive form (AcroForm) fields keep their value in the field's `/V`, which
# names no position on the page, and text extraction does not read widget
# appearance streams, so a filled form reads back as `Facility:` with nothing
# after it. The values are reported under their own heading, each with the
# field name that puts it back next to its label.
FORM_FIELDS_HEADING = "Form fields:"

# Check boxes and radio buttons draw a tick, not their export value, so their
# `/V` ("On", "Yes", a radio group's chosen state) is a state name rather than
# page text. Everything else paints its value verbatim.
_BUTTON_FIELD_TYPES = frozenset({"CheckBox", "RadioButton"})

# A signature holds a certificate rather than a value a reader could have typed,
# so there is no text to put next to a label.
_SIGNATURE_FIELD_TYPE = "Signature"

# `/V` of an unset check box or of a radio widget that is not the chosen one.
_UNCHECKED_STATE = "off"

# Annotation `/F` bits 2 (Hidden) and 6 (NoView): the widget is not painted for a
# reader, so its value is not page content either. ReadOnly and Locked are not in
# this set -- a form locked after being filled is the normal state of a completed
# form, and those are exactly the values that have to come back.
_HIDDEN_ANNOT_FLAGS = 2 | 32

# A field value is a form entry, not a document body. Anything past this is a
# pasted-in blob that would bury the rest of the page.
MAX_FORM_FIELD_VALUE_CHARS = 500

# Field types as /FT and the /Ff flag bits name them (PDF 32000-1:2008 12.7.4).
_FF_RADIO = 1 << 15
_FF_PUSHBUTTON = 1 << 16
_FF_COMBO = 1 << 17

# Widgets on one visual row rarely share an exact `/Rect` top, so reading order
# groups them into rows by a fraction of their own height before ordering each
# row left to right.
_FORM_FIELD_ROW_TOLERANCE = 0.5


def _error(message: str) -> StructuredText[ReadPdfPagesResult]:
    return StructuredText(message, ReadPdfPagesResult(error=message))


def _form_field_value(raw: Any) -> str:
    """Normalize a widget's ``/V`` to one line of text.

    Multi-select choice fields hand back a sequence of selections; text fields
    may carry newlines. Both are flattened so each field occupies exactly one
    line of the ``Form fields:`` block.
    """
    if raw is None:
        return ""
    if isinstance(raw, (list, tuple)):
        parts = [" ".join(str(item).split()) for item in cast(list[Any], raw)]
        return ", ".join(part for part in parts if part)
    return " ".join(str(raw).split())


def _parent(node: Any) -> Any:
    parent = node.get("/Parent")
    return parent.get_object() if parent is not None else None


def _inherited(widget: DictionaryObject, key: str) -> Any:
    """A field attribute, looked up on the widget and then up its /Parent chain."""
    node: Any = widget
    for _ in range(32):  # bound the walk; real field trees are shallow
        if node is None:
            return None
        value = node.get(key)
        if value is not None:
            return value.get_object() if hasattr(value, "get_object") else value
        node = _parent(node)
    return None


def _field_name(widget: DictionaryObject) -> str:
    """The fully qualified field name: each /T up the tree, joined with dots."""
    parts: list[str] = []
    node: Any = widget
    for _ in range(32):
        if node is None:
            break
        part = node.get("/T")
        if part is not None:
            parts.append(str(part))
        node = _parent(node)
    return ".".join(reversed(parts)).strip()


def _field_type(widget: DictionaryObject) -> str:
    """The field's type, named as the ``FormFieldInfo.field_type`` values."""
    ft = str(_inherited(widget, "/FT") or "")
    flags = int(_inherited(widget, "/Ff") or 0)
    if ft == "/Tx":
        return "Text"
    if ft == "/Btn":
        if flags & _FF_PUSHBUTTON:
            return "Button"
        return "RadioButton" if flags & _FF_RADIO else "CheckBox"
    if ft == "/Ch":
        return "ComboBox" if flags & _FF_COMBO else "ListBox"
    if ft == "/Sig":
        return _SIGNATURE_FIELD_TYPE
    return ""


def _extract_form_fields_from_page(
    page: pypdf.PageObject,
    page_num: int,
    errors: list[str] | None = None,
) -> list[FormFieldInfo]:
    """Collect the page's filled form fields in reading order.

    Args:
        page: pypdf page object
        page_num: Page number (1-indexed)
        errors: Optional list to append error messages to

    Returns:
        The FormFieldInfo objects for widgets on this page that hold a value,
        ordered top-to-bottom then left-to-right with repeated name/value pairs
        collapsed.
    """
    # (top, left, height) in PDF space, where y grows upwards.
    placed: list[tuple[tuple[float, float, float], FormFieldInfo]] = []
    seen: set[tuple[str, str]] = set()

    try:
        annots = page.get("/Annots")
        annots = annots.get_object() if annots is not None else []
    except Exception as exc:
        if errors is not None:
            errors.append(f"Page {page_num} form fields: {repr(exc)}")
        return []

    for annot_ref in annots or []:
        try:
            widget = annot_ref.get_object()
            if not isinstance(widget, DictionaryObject):
                continue
            if widget.get("/Subtype") != "/Widget":
                continue
            if int(widget.get("/F", 0)) & _HIDDEN_ANNOT_FLAGS:
                continue

            field_type = _field_type(widget)
            if field_type in (_SIGNATURE_FIELD_TYPE, "Button", ""):
                continue

            if field_type in _BUTTON_FIELD_TYPES:
                # A button widget's own appearance state says whether *this*
                # widget is the ticked one; a radio group's /V sits on the parent.
                state = widget.get("/AS")
                value = _form_field_value(
                    state if state is not None else _inherited(widget, "/V")
                ).lstrip("/")
                if value.casefold() == _UNCHECKED_STATE:
                    continue
            else:
                value = _form_field_value(_inherited(widget, "/V"))
            if not value:
                continue

            name = _field_name(widget) or str(widget.get("/TU") or "").strip()
            if not name:
                continue

            if len(value) > MAX_FORM_FIELD_VALUE_CHARS:
                value = (
                    f"{value[:MAX_FORM_FIELD_VALUE_CHARS]}"
                    f"... (truncated, {len(value)} characters)"
                )

            if (name, value) in seen:
                continue
            seen.add((name, value))

            rect = [float(x) for x in widget.get("/Rect", [0, 0, 0, 0])]
            top = max(rect[1], rect[3])
            left = min(rect[0], rect[2])
            height = abs(rect[3] - rect[1])
            placed.append(
                (
                    (top, left, height),
                    FormFieldInfo(
                        name=name,
                        value=value,
                        field_type=field_type,
                        page_number=page_num,
                    ),
                )
            )
        except Exception as exc:
            if errors is not None:
                errors.append(f"Page {page_num} form fields: {repr(exc)}")
            continue

    # Top of the page first: in PDF space that is the largest y.
    placed.sort(key=lambda entry: (-entry[0][0], entry[0][1]))

    ordered: list[FormFieldInfo] = []
    row: list[tuple[tuple[float, float, float], FormFieldInfo]] = []
    row_top = 0.0
    row_tolerance = 0.0
    for box, info in placed:
        if row and row_top - box[0] > row_tolerance:
            ordered.extend(entry[1] for entry in sorted(row, key=lambda e: e[0][1]))
            row = []
        if not row:
            row_top = box[0]
            row_tolerance = max(box[2], 1.0) * _FORM_FIELD_ROW_TOLERANCE
        row.append((box, info))
    ordered.extend(entry[1] for entry in sorted(row, key=lambda e: e[0][1]))

    return ordered


def _form_fields_block(fields: list[FormFieldInfo]) -> str:
    """Render *fields* as the trailing ``Form fields:`` block, or "" if empty."""
    if not fields:
        return ""
    return "\n".join([FORM_FIELDS_HEADING, *(str(field) for field in fields)])


class ReadPdfPagesInput(GeminiBaseModel):
    file_path: str = Field(
        ...,
        description="Absolute path to the PDF file. Must start with '/' and end with '.pdf'.",
    )
    pages: list[int] | None = Field(
        None,
        description="Optional list of 1-indexed page numbers to read (e.g., [1, 3, 5]). "
        "When None or omitted, all pages in the document are read.",
    )
    password: str | None = Field(
        None,
        description="Password for a password-protected (encrypted) PDF. Omit it for "
        "ordinary PDFs and for PDFs that open with an empty password. When a document "
        "needs a password and none is given, the tool says so; a wrong password returns "
        "a distinct 'password ... is incorrect' error.",
    )


@make_async_background
def read_pdf_pages(
    input: Annotated[
        ReadPdfPagesInput,
        Field(
            description="PDF reading settings, including the file path and optional page selection."
        ),
    ],
) -> StructuredText[ReadPdfPagesResult]:
    """Read PDF pages and return text, images, and strikethrough annotations.

    Reads the specified (or all) pages of a PDF and returns per-page text,
    image annotation keys (format 'page{N}_img{M}') for later retrieval
    via read_image, and any strikethrough annotations found. Filled
    interactive form (AcroForm) fields are listed by name under a
    'Form fields:' heading at the end of the page that holds them. Use this
    tool to read and analyze PDF content. The text is the document's text
    layer as-is: when a page's text is missing, incomplete or reads oddly
    (a scan, a chart, covered or struck-through text), view a rendered image
    of the page. For a password-protected PDF, pass
    its password in ``password``.
    """
    file_path = input.file_path
    pages = input.pages
    password = input.password

    if not file_path.startswith("/"):
        return _error("File path must start with /")
    if not file_path.lower().endswith(".pdf"):
        return _error("File path must end with .pdf")

    try:
        target_path = resolve_under_root(file_path)
    except PathTraversalError:
        return _error(f"Invalid path: {file_path}")

    try:
        if not os.path.exists(target_path):
            return _error(f"File not found: {file_path}")
        if not os.path.isfile(target_path):
            return _error(f"Not a file: {file_path}")

        # Check file size before loading
        file_size = os.path.getsize(target_path)
        if file_size > MAX_FILE_SIZE_BYTES:
            size_mb = file_size / (1024 * 1024)
            max_mb = MAX_FILE_SIZE_BYTES / (1024 * 1024)
            return _error(f"File too large: {size_mb:.1f}MB (max: {max_mb:.0f}MB)")

        with open(target_path, "rb") as f:
            file_bytes = f.read()

        content = {}
        all_images = []
        all_strikethrough = []
        all_form_fields: list[FormFieldInfo] = []
        errors = []

        # Decrypt up front with pypdf.
        try:
            file_bytes, unlocked = unlock_pdf_bytes(file_bytes, password)
        except (PdfPasswordRequiredError, PdfPasswordIncorrectError) as exc:
            return _error(password_error_message(file_path, exc))
        cache_prefix = image_cache_prefix(target_path, password if unlocked else None)

        pdf_reader = pypdf.PdfReader(io.BytesIO(file_bytes))
        try:
            total_pages = len(pdf_reader.pages)
        except FileNotDecryptedError:
            return _error(password_protected_error(file_path))

        # Determine which pages to read
        if pages is None or not pages:
            pages_to_read = list(range(1, total_pages + 1))
        else:
            pages_to_read = [p for p in pages if 1 <= p <= total_pages]
            # Read the pages that exist, and say which were left out.
            skipped = [p for p in pages if not 1 <= p <= total_pages]
            if skipped:
                errors.append(
                    f"Skipped page(s) {', '.join(map(str, skipped))}: the document "
                    f"has {total_pages} page(s)."
                )

        for page_num in pages_to_read:
            try:
                pypdf_page = pdf_reader.pages[page_num - 1]
                try:
                    apply_winansi_bullet_mapping(pypdf_page)
                except Exception:
                    pass

                # Layout mode keeps columns and tables aligned; plain mode is
                # the fallback when layout mode lost part of the page.
                layout_text = ""
                plain_text = ""
                try:
                    layout_text = (
                        pypdf_page.extract_text(extraction_mode="layout") or ""
                    )
                except Exception:
                    pass
                try:
                    plain_text = pypdf_page.extract_text() or ""
                except Exception:
                    pass

                text = layout_text
                layout_chars = _visible_char_count(layout_text)
                plain_chars = _visible_char_count(plain_text)
                if (
                    plain_chars
                    and layout_chars < plain_chars * LAYOUT_COMPLETENESS_RATIO
                ):
                    text = plain_text
                    logger.debug(
                        f"read_pdf_pages: page {page_num} layout extraction kept "
                        f"{layout_chars} of {plain_chars} characters; "
                        "returning plain text instead"
                    )

                if not text.strip():
                    errors.append(NO_TEXT_NOTE.format(page_num=page_num))

                page_form_fields = _extract_form_fields_from_page(
                    pypdf_page, page_num, errors
                )
                fields_block = _form_fields_block(page_form_fields)
                if fields_block:
                    text = f"{text}\n\n{fields_block}" if text.strip() else fields_block
                all_form_fields.extend(page_form_fields)

                content[page_num] = text

                page_images = _extract_images_from_page(
                    pypdf_page, page_num, cache_prefix, errors
                )
                all_images.extend(page_images)

                page_strikethrough = _extract_strikethrough_from_pypdf_page(
                    pypdf_page, page_num, errors
                )
                all_strikethrough.extend(page_strikethrough)

            except Exception as exc:
                errors.append(f"Page {page_num}: {repr(exc)}")

    except Exception as exc:
        return _error(f"Failed to process PDF: {repr(exc)}")

    try:
        result = PdfPagesRead(
            content=content,
            total_pages=total_pages,
            requested_pages=pages_to_read,
            images=all_images,
            strikethrough=all_strikethrough,
            form_fields=all_form_fields,
            errors=errors if errors else None,
        )
        return StructuredText(str(result), ReadPdfPagesResult.from_pages_read(result))
    except Exception as exc:
        return _error(f"Failed to create result: {repr(exc)}")
