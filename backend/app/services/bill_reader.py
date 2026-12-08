"""Turn an uploaded bill (PDF or image) into something the AI can read.

Two routes, cheapest and most accurate first
  1. PDF with a real text layer (e-bills: Swiggy, Amazon, utility PDFs): read the text with pypdf.
     No guessing, ~100% accurate, and nothing leaves our server except that text.
  2. Everything else (photos, screenshots, scanned PDFs, handwriting): shrink each page to a JPEG
     and hand it to a vision model, which reads the picture directly.

All functions here are blocking (CPU work): call `read_bill` through `asyncio.to_thread`.
Nothing is written to disk: the upload only ever lives in memory.

Errors are `BillProcessingError` subclasses whose message is safe to show to the user.
"""
from __future__ import annotations

import base64
import io
import logging
import re
from dataclasses import dataclass
from typing import Optional

from PIL import Image, ImageOps, UnidentifiedImageError
from pypdf import PdfReader

logger = logging.getLogger("vaultai.bills")

MAX_PAGES = 3                   # also the vision model's limit on images per request
MAX_PIXELS = 40_000_000         # refuse absurdly large images (decompression bombs)
MIN_PDF_TEXT_CHARS = 40         # less than this means "this PDF is really a scan"
RENDER_DPI = 150                # for rasterising scanned PDF pages
MAX_SIDE = 2000                 # longest side sent to the model: enough for handwriting, small to upload
JPEG_QUALITY = 85
MAX_IMAGE_BYTES = 3_000_000     # per image, before base64 (which adds a third); the API limit is 4 MB


# ---------------------------------------------------------------------------
# Errors (messages are shown to the user)
# ---------------------------------------------------------------------------

class BillProcessingError(Exception):
    """A problem reading the file. str(exc) is safe to show to the user."""


class UnsupportedFileError(BillProcessingError):
    pass


class TooManyPagesError(BillProcessingError):
    pass


@dataclass(frozen=True)
class BillContent:
    """What the AI will be shown: either the bill's text, or one JPEG per page (as data URLs)."""
    source: str                      # "pdf_text" | "vision"
    pages: int
    text: str = ""
    images: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# File type detection (never trust the browser's Content-Type)
# ---------------------------------------------------------------------------

def sniff_type(content: bytes) -> Optional[str]:
    """MIME type from the file's first bytes, or None if it is not a supported format."""
    if content.startswith(b"%PDF-"):
        return "application/pdf"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    return None


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def read_bill(content: bytes, mime: str) -> BillContent:
    """Blocking. Returns the bill as text or page images, or raises a BillProcessingError."""
    if mime == "application/pdf":
        return _read_pdf(content)
    return _read_image(content)


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------

def _read_pdf(content: bytes) -> BillContent:
    try:
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted and not reader.decrypt(""):
            raise UnsupportedFileError("This PDF is password protected. Remove the password and upload it again.")
        pages = len(reader.pages)
    except BillProcessingError:
        raise
    except Exception as exc:
        logger.info("unreadable PDF: %s: %s", type(exc).__name__, exc)
        raise UnsupportedFileError("This PDF could not be read. Try exporting or re-saving it.") from exc

    if pages == 0:
        raise UnsupportedFileError("This PDF has no pages.")
    if pages > MAX_PAGES:
        raise TooManyPagesError(f"This PDF has {pages} pages; the limit is {MAX_PAGES}. Upload just the bill pages.")

    try:
        text = "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception as exc:                       # a damaged text layer: treat it as a scan
        logger.info("PDF text layer failed: %s: %s", type(exc).__name__, exc)
        text = ""

    if len(text.strip()) >= MIN_PDF_TEXT_CHARS:
        return BillContent(source="pdf_text", pages=pages, text=_clean(text))

    # A scan: no usable text layer, so show the model a picture of each page.
    return BillContent(source="vision", pages=pages, images=tuple(_to_data_url(p) for p in _render_pdf_pages(content)))


def _render_pdf_pages(content: bytes) -> list[Image.Image]:
    import pypdfium2 as pdfium

    try:
        pdf = pdfium.PdfDocument(content)
        try:
            return [pdf[i].render(scale=RENDER_DPI / 72).to_pil() for i in range(len(pdf))]
        finally:
            pdf.close()
    except Exception as exc:
        logger.info("PDF rendering failed: %s: %s", type(exc).__name__, exc)
        raise UnsupportedFileError("This PDF could not be turned into images to read.") from exc


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------

def _read_image(content: bytes) -> BillContent:
    try:
        image = Image.open(io.BytesIO(content))
        if image.width * image.height > MAX_PIXELS:          # size is known before decoding
            raise UnsupportedFileError("This image is too large. Upload a smaller photo.")
        image.load()
    except BillProcessingError:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, ValueError) as exc:
        raise UnsupportedFileError("This image could not be read. Upload a JPG, PNG or WEBP photo.") from exc
    return BillContent(source="vision", pages=1, images=(_to_data_url(image),))


def _to_data_url(image: Image.Image) -> str:
    """Upright, opaque RGB, at most MAX_SIDE on the longest edge, as a base64 JPEG data URL.

    The original EXIF data (GPS, camera, time) is dropped because only the pixels are re-encoded.
    """
    image = ImageOps.exif_transpose(image)                    # honour the phone's rotation flag
    if image.mode in ("RGBA", "LA", "P"):                     # transparency would turn black in a JPEG
        image = image.convert("RGBA")
        backdrop = Image.new("RGB", image.size, "white")
        backdrop.paste(image, mask=image.getchannel("A"))
        image = backdrop
    else:
        image = image.convert("RGB")

    longest = max(image.size)
    if longest > MAX_SIDE:
        scale = MAX_SIDE / longest
        image = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))), Image.LANCZOS)

    quality = JPEG_QUALITY
    for _ in range(4):                                        # a very detailed photo: lower quality until it fits
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=quality, optimize=True)
        if buffer.tell() <= MAX_IMAGE_BYTES or quality <= 45:
            break
        quality -= 15
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


# ---------------------------------------------------------------------------
# Text cleanup
# ---------------------------------------------------------------------------

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _clean(text: str) -> str:
    text = _CONTROL.sub("", text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
