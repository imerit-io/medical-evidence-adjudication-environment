"""read_pdf_pages, search_pdf and read_page_as_image on small generated PDFs."""

import io
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter
from reportlab.lib.colors import white
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

sys.path.insert(
    0, str(Path(__file__).resolve().parents[2] / "mcp_servers" / "pdf_server")
)

import tools.read_page_as_image as rpi  # noqa: E402
import tools.read_pdf_pages as rpp  # noqa: E402
import tools.search_pdf as sp  # noqa: E402


@pytest.fixture
def root(tmp_path, monkeypatch):
    """Serve virtual '/name.pdf' paths from tmp_path."""

    def resolve(path, **_):
        return str(tmp_path / path.lstrip("/"))

    monkeypatch.setattr(rpi, "resolve_under_root", resolve)
    monkeypatch.setattr(rpp, "resolve_under_root", resolve)
    monkeypatch.setattr(sp, "_resolve_under_root", lambda p: (resolve(p), None))

    plain = tmp_path / "plain.pdf"
    c = canvas.Canvas(str(plain), pagesize=letter)
    c.drawString(72, 720, "Claim number CLM-2026-0042 for patient Jane Roe.")
    c.drawString(72, 700, "Total billed amount: $1,234.56")
    c.showPage()
    c.drawString(72, 720, "Page two mentions the adjuster Bob Smith.")
    c.drawString(72, 680, "OLD VALUE 999")
    c.setFillColor(white)
    c.rect(70, 675, 200, 15, fill=1, stroke=0)
    c.save()

    c = canvas.Canvas(str(tmp_path / "columns.pdf"), pagesize=letter)
    for i in range(5):
        c.drawString(72, 720 - 15 * i, f"Left column line {i}")
        c.drawString(320, 720 - 15 * i, f"Right column line {i}")
    c.save()

    w = PdfWriter(clone_from=PdfReader(str(tmp_path / "columns.pdf")))
    w.pages[0].rotate(90)
    w.write(str(tmp_path / "rotated.pdf"))

    w = PdfWriter(clone_from=PdfReader(str(plain)))
    w.encrypt(user_password="pw", owner_password="owner", algorithm="AES-128")
    w.write(str(tmp_path / "encrypted.pdf"))

    w = PdfWriter()
    for _ in range(4):
        for page in PdfReader(str(plain)).pages:
            w.add_page(page)
    w.write(str(tmp_path / "long.pdf"))

    c = canvas.Canvas(str(tmp_path / "form.pdf"), pagesize=letter)
    form = c.acroForm
    c.drawString(72, 720, "Facility:")
    form.textfield(
        name="facility",
        x=140,
        y=712,
        width=200,
        height=18,
        value="NW Regional Med Center",
    )
    form.checkbox(name="approved", x=140, y=686, size=14, checked=True)
    form.checkbox(name="denied", x=140, y=656, size=14, checked=False)
    form.radio(name="plan", value="gold", x=140, y=626, size=14, selected=False)
    form.radio(name="plan", value="silver", x=170, y=626, size=14, selected=True)
    form.choice(
        name="state",
        x=140,
        y=594,
        width=120,
        height=18,
        options=["CA", "NY"],
        value="NY",
    )
    form.textfield(
        name="secret",
        x=140,
        y=560,
        width=200,
        height=18,
        value="hidden value",
        annotationFlags="hidden",
    )
    c.save()

    img = Image.new("RGB", (600, 200), "white")
    ImageDraw.Draw(img).text((20, 80), "SCANNED INVOICE 7781", fill="black")
    c = canvas.Canvas(str(tmp_path / "scanned.pdf"), pagesize=letter)
    c.drawImage(ImageReader(img), 36, 500, width=540, height=180)
    c.save()
    return tmp_path


async def _read(path: str, **kw) -> str:
    return str(await rpp.read_pdf_pages(rpp.ReadPdfPagesInput(file_path=path, **kw)))


async def test_reads_text_as_is(root):
    out = await _read("/plain.pdf")
    assert "CLM-2026-0042" in out and "$1,234.56" in out and "Bob Smith" in out
    # No preprocessing: text under a later white box still reaches the agent.
    assert "OLD VALUE 999" in out


async def test_columns_and_rotated_page(root):
    out = await _read("/columns.pdf")
    assert "Left column line 4" in out and "Right column line 4" in out
    assert "Left column line 0" in await _read("/rotated.pdf")


async def test_out_of_range_pages_are_named(root):
    assert "Skipped page(s) 5" in await _read("/plain.pdf", pages=[1, 5])


async def test_password_protected(root):
    out = await _read("/encrypted.pdf")
    assert "password" in out.lower() and "CLM" not in out
    assert "incorrect" in await _read("/encrypted.pdf", password="wrong")
    assert "CLM-2026-0042" in await _read("/encrypted.pdf", password="pw")


async def test_form_fields(root):
    out = await _read("/form.pdf")
    fields = out.split("Form fields:", 1)[1]
    assert "facility: NW Regional Med Center" in fields
    assert "approved" in fields and "denied" not in fields
    assert "silver" in fields.lower() and "gold" not in fields.lower()
    assert "state: NY" in fields
    assert "hidden value" not in out


async def test_scanned_page_points_to_image(root):
    out = await _read("/scanned.pdf")
    assert "no text extracted" in out and "rendered image" in out


async def test_search(root):
    res = str(await sp.search_pdf(file_path="/plain.pdf", query="bob smith"))
    assert "1 match" in res and "Page 2" in res
    res = str(await sp.search_pdf(file_path="/long.pdf", query="adjuster"))
    assert "4 match" in res  # > 5 pages: parallel path
    res = str(await sp.search_pdf(file_path="/encrypted.pdf", query="Jane"))
    assert "password" in res.lower()
    res = str(
        await sp.search_pdf(file_path="/encrypted.pdf", query="Jane", password="pw")
    )
    assert "1 match" in res
    res = str(await sp.search_pdf(file_path="/scanned.pdf", query="INVOICE"))
    assert "no text layer" in res


@pytest.mark.parametrize(
    ("path", "kw"),
    [
        ("/plain.pdf", {}),
        ("/encrypted.pdf", {"password": "pw"}),
        ("/scanned.pdf", {}),
        ("/rotated.pdf", {}),
        ("/form.pdf", {}),
    ],
)
async def test_page_image(root, path, kw):
    result = await rpi.read_page_as_image(file_path=path, page_number=1, **kw)
    img = Image.open(io.BytesIO(result.data))
    assert img.format == "JPEG"
    # 144 DPI of a US Letter page, landscape when the page is rotated.
    assert sorted(img.size) == [1224, 1584]


async def test_page_image_draws_form_values(root):
    result = await rpi.read_page_as_image(file_path="/form.pdf", page_number=1)
    img = Image.open(io.BytesIO(result.data)).convert("L")
    # The text field's box (x 140..340, y 712..730 in PDF points) holds dark
    # glyph pixels only when PDFium's form environment drew the value.
    box = img.crop((290, 2 * (792 - 730), 2 * 340, 2 * (792 - 712)))
    assert box.getextrema()[0] < 100


async def test_page_image_errors(root):
    assert "out of range" in str(
        await rpi.read_page_as_image(file_path="/plain.pdf", page_number=9)
    )
    assert (
        "password"
        in str(
            await rpi.read_page_as_image(file_path="/encrypted.pdf", page_number=1)
        ).lower()
    )
