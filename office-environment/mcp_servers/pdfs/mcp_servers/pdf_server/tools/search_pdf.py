import io
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Annotated

import pypdf
from loguru import logger
from pydantic import ConfigDict, Field
from utils.decorators import make_async_background
from utils.path_utils import PathTraversalError, resolve_under_root
from utils.pdf_encoding import apply_winansi_bullet_mapping
from utils.pdf_protection import (
    PdfPasswordIncorrectError,
    PdfPasswordRequiredError,
    password_error_message,
    unlock_pdf_bytes,
)
from utils.schema import OutputBaseModel
from utils.structured_output import StructuredText

# Parallelization settings
MAX_WORKERS = 4  # Number of worker threads for parallel page processing
PARALLEL_THRESHOLD = 5  # Only parallelize if more than this many pages

# A document to search: its plain (decrypted) bytes, which exist only for the
# duration of one call.
PdfSource = bytes


def _open_pdf(source: PdfSource) -> pypdf.PdfReader:
    return pypdf.PdfReader(io.BytesIO(source))


def _page_list(pages: list[int]) -> str:
    shown = ", ".join(str(n) for n in pages[:20])
    more = "..." if len(pages) > 20 else ""
    return f"{shown}{more}"


def _unread_pages_error(failed: list[int], total_pages: int) -> str:
    """Name the pages whose text could not be extracted, so were not searched."""
    if len(failed) >= total_pages:
        return (
            f"text could not be extracted from any of the document's {total_pages} "
            f"page(s), so nothing was searched (pages {_page_list(failed)})"
        )
    return (
        f"{len(failed)} of {total_pages} page(s) could not be read and were not "
        f"searched (pages {_page_list(failed)})"
    )


def _no_text_layer_error(pages: list[int]) -> str:
    """Name the pages that have no text layer, so had nothing to search."""
    return (
        f"{len(pages)} page(s) have no text layer (scanned or image-only) and "
        f"could not be searched; view a rendered image of them to read them "
        f"(pages {_page_list(pages)})"
    )


def _resolve_under_root(path: str) -> tuple[str, str | None]:
    """Resolve a virtual path against the active actor's root.

    Returns:
        Tuple of (resolved_path, error_message). If error_message is not None,
        the path is invalid and should not be used.
    """
    try:
        return resolve_under_root(path), None
    except PathTraversalError:
        return "", "Path traversal detected: path cannot escape PDF root"


class SearchMatch(OutputBaseModel):
    """A single search match result."""

    model_config = ConfigDict(extra="forbid")

    page: int = Field(
        ...,
        description="1-indexed page number where this match was found (e.g., 1 for first page).",
    )
    line: int = Field(
        ...,
        description="1-indexed line number within the page where match was found. Lines are determined by newline characters in extracted text, which may differ from visual lines in the PDF.",
    )
    char_start: int = Field(
        ...,
        description="0-indexed character position where the match starts within the line. First character of line is position 0.",
    )
    char_end: int = Field(
        ...,
        description="0-indexed character position where the match ends (exclusive, like Python slice). Match text is line[char_start:char_end].",
    )
    context: str = Field(
        ...,
        description="Text surrounding the match, with the match included. Truncated to context_chars on each side. Prefixed with '...' if truncated at start, suffixed with '...' if truncated at end.",
    )

    def __str__(self) -> str:
        return f"[Page {self.page}, Line {self.line}, Chars {self.char_start}-{self.char_end}]: {self.context}"


class SearchResult(OutputBaseModel):
    """Search results for PDF text search."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(
        ...,
        description="The original search query string that was used for this search.",
    )
    total_matches: int = Field(
        ...,
        description="Total number of matches found and returned. May equal max_results if search was truncated. Does not represent total matches in document if limit was reached.",
    )
    matches: list[SearchMatch] = Field(
        default_factory=list,
        description="List of SearchMatch objects, each containing location and context for one match. Ordered by page number, then line number, then character position. Empty list if no matches found.",
    )
    error: str | None = Field(
        None,
        description="Error message string if search failed (e.g., file not found, invalid path, password-protected PDF with a missing or wrong password). Also set when there were zero matches and some pages have no text layer (scanned or image-only), and -- alongside the matches that were found -- when some pages could not be read and were not searched. None if every page was searched (even with zero matches).",
    )

    def __str__(self) -> str:
        if self.error and not self.matches:
            return f"Search failed: {self.error}"

        if self.total_matches == 0:
            lines = [f'No matches found for "{self.query}"']
        else:
            lines = [f'Found {self.total_matches} match(es) for "{self.query}":', ""]
            for idx, match in enumerate(self.matches, 1):
                lines.append(f"{idx}. {match}")

        # Partial search: the matches are real, but the caller must not read
        # their count as covering the pages that were never searched.
        if self.error:
            lines.extend(["", f"Warning: {self.error}"])

        return "\n".join(lines)


def _search_in_text(
    text: str,
    query: str,
    page_num: int,
    case_sensitive: bool,
    whole_word: bool,
    context_chars: int,
) -> list[SearchMatch]:
    """Search for query in text and return matches with positions.

    Args:
        text: Text to search in
        query: Search query
        page_num: Page number for results
        case_sensitive: Whether to match case
        whole_word: Whether to match whole words only
        context_chars: Number of characters to show around match

    Returns:
        List of SearchMatch objects
    """
    matches = []
    lines = text.split("\n")

    # Precompute absolute character offset for each line in the full text
    line_offsets: list[int] = []
    offset = 0
    for line in lines:
        line_offsets.append(offset)
        offset += len(line) + 1  # +1 for the \n

    for line_idx, line in enumerate(lines):
        search_text = line if case_sensitive else line.lower()
        search_query = query if case_sensitive else query.lower()

        if whole_word:
            pattern = (
                r"\b" + re.escape(search_query) + r"\b"
                if case_sensitive
                else r"(?i)\b" + re.escape(search_query) + r"\b"
            )
            word_matches = re.finditer(pattern, line)

            for match in word_matches:
                char_start = match.start()
                char_end = match.end()

                abs_start = line_offsets[line_idx] + char_start
                abs_end = line_offsets[line_idx] + char_end
                ctx_start = max(0, abs_start - context_chars)
                ctx_end = min(len(text), abs_end + context_chars)
                context = text[ctx_start:ctx_end].replace("\n", " ").strip()
                if ctx_start > 0:
                    context = "..." + context
                if ctx_end < len(text):
                    context = context + "..."

                matches.append(
                    SearchMatch(
                        page=page_num,
                        line=line_idx + 1,
                        char_start=char_start,
                        char_end=char_end,
                        context=context,
                    )
                )
        else:
            pos = 0
            while True:
                pos = search_text.find(search_query, pos)
                if pos == -1:
                    break

                char_start = pos
                char_end = pos + len(search_query)

                abs_start = line_offsets[line_idx] + char_start
                abs_end = line_offsets[line_idx] + char_end
                ctx_start = max(0, abs_start - context_chars)
                ctx_end = min(len(text), abs_end + context_chars)
                context = text[ctx_start:ctx_end].replace("\n", " ").strip()
                if ctx_start > 0:
                    context = "..." + context
                if ctx_end < len(text):
                    context = context + "..."

                matches.append(
                    SearchMatch(
                        page=page_num,
                        line=line_idx + 1,
                        char_start=char_start,
                        char_end=char_end,
                        context=context,
                    )
                )

                pos = char_end

    return matches


def _search_page_text(
    page_text: str,
    page_num: int,
    query: str,
    case_sensitive: bool,
    whole_word: bool,
    context_chars: int,
) -> list[SearchMatch]:
    """Search a single page's text - designed to be called in parallel."""
    if page_text:
        return _search_in_text(
            page_text,
            query,
            page_num,
            case_sensitive,
            whole_word,
            context_chars,
        )
    return []


def _read_page_text(
    reader: pypdf.PdfReader, page_num: int, failed: list[int]
) -> str | None:
    """One page's text, or None (with the page recorded in ``failed``) if it raised.

    A page that cannot be read is not a page without the query on it. Recording
    it is what lets the result say which pages were never searched instead of
    folding them into the match count.
    """
    try:
        page = reader.pages[page_num - 1]
        try:
            apply_winansi_bullet_mapping(page)
        except Exception:
            pass
        return page.extract_text() or ""
    except Exception as exc:
        logger.debug(f"search_pdf: page {page_num} text extraction failed: {exc!r}")
        failed.append(page_num)
        return None


def _extract_all_page_texts(
    source: PdfSource,
) -> tuple[list[tuple[int, str]], list[int]]:
    """Extract text from all pages in a single PDF open.

    Returns ``(page_texts, failed_pages)``: ``(page_num, text)`` for every page
    that could be read, and the page numbers whose extraction raised.
    """
    page_texts: list[tuple[int, str]] = []
    failed: list[int] = []
    reader = _open_pdf(source)
    for page_num in range(1, len(reader.pages) + 1):
        page_text = _read_page_text(reader, page_num, failed)
        if page_text is not None:
            page_texts.append((page_num, page_text))
    return page_texts, failed


def _search_sequential(
    source: PdfSource,
    total_pages: int,
    query: str,
    case_sensitive: bool,
    whole_word: bool,
    context_chars: int,
    max_results: int,
) -> tuple[list[SearchMatch], list[int], list[int]]:
    """Sequential page processing for small PDFs.

    Returns (matches, failed_pages, no_text_pages).
    """
    all_matches: list[SearchMatch] = []
    failed: list[int] = []
    no_text: list[int] = []

    reader = _open_pdf(source)
    for page_num in range(1, total_pages + 1):
        page_text = _read_page_text(reader, page_num, failed)
        if page_text is None:
            continue
        if not page_text.strip():
            no_text.append(page_num)
            continue
        all_matches.extend(
            _search_in_text(
                page_text, query, page_num, case_sensitive, whole_word, context_chars
            )
        )
        if len(all_matches) >= max_results:
            return all_matches[:max_results], failed, no_text

    return all_matches, failed, no_text


def _search_parallel(
    source: PdfSource,
    query: str,
    case_sensitive: bool,
    whole_word: bool,
    context_chars: int,
    max_results: int,
) -> tuple[list[SearchMatch], list[int], list[int]]:
    """Parallel page processing for large PDFs.

    Returns (matches, failed_pages, no_text_pages). Extracts all page texts
    first (single PDF open), then parallelizes the search.
    """
    # Step 1: Extract all page texts with a single PDF open
    page_texts, failed = _extract_all_page_texts(source)
    no_text = [page_num for page_num, text in page_texts if not text.strip()]

    # Step 2: Search in parallel across extracted texts (CPU bound)
    all_matches: list[SearchMatch] = []

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {
            executor.submit(
                _search_page_text,
                page_text,
                page_num,
                query,
                case_sensitive,
                whole_word,
                context_chars,
            ): page_num
            for page_num, page_text in page_texts
        }

        for future in as_completed(futures):
            page_matches = future.result()
            all_matches.extend(page_matches)

    # Sort since parallel results are unordered
    all_matches.sort(key=lambda m: (m.page, m.line, m.char_start))
    return all_matches[:max_results], failed, no_text


def _result(result: SearchResult) -> StructuredText[SearchResult]:
    """The tool's text, str(result), carrying result as its structured form."""
    return StructuredText(str(result), result)


@make_async_background
def search_pdf(
    file_path: Annotated[
        str,
        Field(
            description="Absolute path to the PDF file. Must start with '/' and end with '.pdf'."
        ),
    ],
    query: Annotated[
        str,
        Field(
            description="The text string to search for within the PDF. Must be non-empty."
        ),
    ],
    case_sensitive: Annotated[
        bool,
        Field(
            description="If True, match the exact letter casing of the query. Defaults to False (case-insensitive)."
        ),
    ] = False,
    whole_word: Annotated[
        bool,
        Field(
            description="If True, only match the query as a complete word (bounded by word boundaries). Defaults to False."
        ),
    ] = False,
    max_results: Annotated[
        int,
        Field(
            description="Maximum number of matches to return. Defaults to 100. Must be a positive integer."
        ),
    ] = 100,
    context_chars: Annotated[
        int,
        Field(
            description="Number of characters of context before and after each match. Defaults to 50."
        ),
    ] = 50,
    password: Annotated[
        str | None,
        Field(
            description="Password for a password-protected (encrypted) PDF. Omit it for "
            "ordinary PDFs and for PDFs that open with an empty password. Without it a "
            "protected PDF returns an error (never a silent zero-match result); a wrong "
            "password returns a distinct 'password ... is incorrect' error."
        ),
    ] = None,
) -> StructuredText[SearchResult]:
    """Search for text occurrences across all pages of a PDF document.

    Extracts text from each page and performs substring or whole-word
    matching against the query. Uses parallel processing for PDFs with
    more than a few pages. Returns match count, positions (page, line,
    character offsets), and surrounding context for each hit. Pages whose
    text could not be extracted, or that have no text layer, are named in a
    warning. For a
    password-protected PDF, pass its password in ``password``.
    """

    # Validate inputs
    if not isinstance(file_path, str) or not file_path:
        return _result(
            SearchResult(
                query=query or "", total_matches=0, error="File path is required"
            )
        )

    if not file_path.startswith("/"):
        return _result(
            SearchResult(
                query=query or "", total_matches=0, error="File path must start with /"
            )
        )

    if not file_path.lower().endswith(".pdf"):
        return _result(
            SearchResult(
                query=query or "", total_matches=0, error="File path must end with .pdf"
            )
        )

    if not isinstance(query, str) or not query:
        return _result(
            SearchResult(
                query=query or "", total_matches=0, error="Search query is required"
            )
        )

    if not isinstance(max_results, int) or max_results < 1:
        max_results = 100

    if not isinstance(context_chars, int) or context_chars < 0:
        context_chars = 50

    # Resolve path with security check
    target_path, path_error = _resolve_under_root(file_path)
    if path_error:
        return _result(SearchResult(query=query, total_matches=0, error=path_error))

    try:
        # Check file exists
        if not os.path.exists(target_path):
            return _result(
                SearchResult(
                    query=query, total_matches=0, error=f"File not found: {file_path}"
                )
            )

        if not os.path.isfile(target_path):
            return _result(
                SearchResult(
                    query=query, total_matches=0, error=f"Not a file: {file_path}"
                )
            )

        # Every page of a locked document raises on extraction. Searching it
        # without decrypting would report zero matches on a document never read
        # -- an answer indistinguishable from the term genuinely being absent.
        with open(target_path, "rb") as f:
            file_bytes = f.read()
        try:
            source, _ = unlock_pdf_bytes(file_bytes, password)
        except (PdfPasswordRequiredError, PdfPasswordIncorrectError) as exc:
            return _result(
                SearchResult(
                    query=query,
                    total_matches=0,
                    error=password_error_message(file_path, exc),
                )
            )
        total_pages = len(_open_pdf(source).pages)

        # Use sequential for small PDFs, parallel for large ones
        if total_pages <= PARALLEL_THRESHOLD:
            all_matches, failed_pages, no_text_pages = _search_sequential(
                source,
                total_pages,
                query,
                case_sensitive,
                whole_word,
                context_chars,
                max_results,
            )
        else:
            all_matches, failed_pages, no_text_pages = _search_parallel(
                source,
                query,
                case_sensitive,
                whole_word,
                context_chars,
                max_results,
            )

        error = None
        if failed_pages:
            error = _unread_pages_error(failed_pages, total_pages)
        if not all_matches and no_text_pages:
            gap = _no_text_layer_error(no_text_pages)
            error = f"{error}; {gap}" if error else gap

        result = SearchResult(
            query=query,
            total_matches=len(all_matches),
            matches=all_matches,
            error=error,
        )

        return _result(result)

    except Exception as exc:
        # The library's own message (e.g. "Failed to open file '...'") is kept;
        # its repr (exception class, quoting) is not, and SearchResult already
        # prefixes "Search failed:" -- the old f"Search failed: {exc!r}" printed
        # that prefix twice.
        logger.warning(f"search_pdf: unexpected failure on {file_path}: {exc!r}")
        detail = str(exc).strip() or "the PDF could not be opened or searched"
        return _result(SearchResult(query=query, total_matches=0, error=detail))
