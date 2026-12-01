"""Turn an uploaded bill (PDF or image) into text.

Strategy, cheapest and most accurate first
  1. PDF with a real text layer (e-bills: Swiggy, Amazon, utility PDFs): read it with pypdf.
     No OCR, no guessing, ~100% accurate.
  2. Scanned PDF or a photo: preprocess with Pillow, then Tesseract OCR.
     Photos of handwriting are poorly read by Tesseract: the confidence number we return lets
     the review screen warn the user to check every field.

All functions here are blocking (CPU work): call `extract_text` through `asyncio.to_thread`.
Nothing is written to disk: the upload only ever lives in memory.

Errors are `BillProcessingError` subclasses whose message is safe to show to the user.
"""
from __future__ import annotations

import io
import logging
import os
import re
from dataclasses import dataclass
from typing import Optional

from PIL import Image, ImageOps, UnidentifiedImageError
from pypdf import PdfReader

logger = logging.getLogger("vaultai.ocr")

MAX_PAGES = 3
MAX_PIXELS = 40_000_000         # refuse absurdly large images (decompression bombs)
MIN_PDF_TEXT_CHARS = 40         # less than this means "this PDF is really a scan"
RENDER_DPI = 200                # for rasterising scanned PDF pages
MAX_SIDE = 2600                 # shrink bigger photos: OCR slows down with no accuracy gain
MIN_SIDE = 1200                 # grow tiny images up to this (at most 3x): Tesseract needs big glyphs
OCR_TIMEOUT_S = 60              # per page
OCR_LANG = "eng"
OCR_CONFIG = "--psm 6"          # "one uniform block of text": the best layout guess for receipts


# ---------------------------------------------------------------------------
# Errors (messages are shown to the user)
# ---------------------------------------------------------------------------

class BillProcessingError(Exception):
    """A problem reading the file. str(exc) is safe to show to the user."""


class UnsupportedFileError(BillProcessingError):
    pass


class TooManyPagesError(BillProcessingError):
    pass


class NoTextFoundError(BillProcessingError):
    pass


class OCRUnavailableError(BillProcessingError):
    pass


@dataclass(frozen=True)
class ExtractedText:
    text: str
    source: str                      # "pdf_text" | "ocr"
    confidence: Optional[float]      # mean OCR word confidence 0-100; None for a PDF text layer
    pages: int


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

def extract_text(content: bytes, mime: str) -> ExtractedText:
    """Blocking. Returns the bill's text, or raises a BillProcessingError."""
    if mime == "application/pdf":
        return _extract_pdf(content)
    return _extract_image(content)


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------

def _extract_pdf(content: bytes) -> ExtractedText:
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
    except Exception as exc:                       # a damaged text layer: fall back to OCR below
        logger.info("PDF text layer failed: %s: %s", type(exc).__name__, exc)
        text = ""

    if len(text.strip()) >= MIN_PDF_TEXT_CHARS:
        return ExtractedText(_clean(text), "pdf_text", None, pages)

    # A scan: no usable text layer, so rasterise each page and OCR it.
    return _ocr_images(_render_pdf_pages(content), pages)


def _render_pdf_pages(content: bytes) -> list[Image.Image]:
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise OCRUnavailableError("Scanned PDFs cannot be read on this server right now.") from exc

    try:
        pdf = pdfium.PdfDocument(content)
        try:
            return [pdf[i].render(scale=RENDER_DPI / 72).to_pil() for i in range(len(pdf))]
        finally:
            pdf.close()
    except Exception as exc:
        logger.info("PDF rendering failed: %s: %s", type(exc).__name__, exc)
        raise UnsupportedFileError("This PDF could not be rendered for text recognition.") from exc


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------

def _extract_image(content: bytes) -> ExtractedText:
    try:
        image = Image.open(io.BytesIO(content))
        if image.width * image.height > MAX_PIXELS:          # size is known before decoding
            raise UnsupportedFileError("This image is too large. Upload a smaller photo.")
        image.load()
    except BillProcessingError:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, ValueError) as exc:
        raise UnsupportedFileError("This image could not be read. Upload a JPG, PNG or WEBP photo.") from exc
    return _ocr_images([image], 1)


def preprocess(image: Image.Image) -> Image.Image:
    """Make a photo easier for Tesseract: upright, grayscale, sensible size, stretched contrast.

    The original EXIF data (GPS, camera, time) is dropped because we only keep the pixels.
    """
    image = ImageOps.exif_transpose(image)            # honour the phone's rotation flag
    image = image.convert("L")                        # grayscale
    longest = max(image.size)
    if longest > MAX_SIDE:
        scale = MAX_SIDE / longest
    elif longest < MIN_SIDE:
        scale = min(MIN_SIDE / longest, 3.0)
    else:
        scale = 1.0
    if scale != 1.0:
        new_size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
        image = image.resize(new_size, Image.LANCZOS)
    return ImageOps.autocontrast(image, cutoff=1)


def _run_tesseract(image: Image.Image) -> dict:
    """Run Tesseract and return its word-level table. Isolated so tests can replace it."""
    try:
        import pytesseract
    except ImportError as exc:
        raise OCRUnavailableError("Text recognition is not available on this server right now.") from exc

    command = os.getenv("TESSERACT_CMD", "").strip()
    if command:
        pytesseract.pytesseract.tesseract_cmd = command

    try:
        return pytesseract.image_to_data(
            image,
            lang=OCR_LANG,
            config=OCR_CONFIG,
            output_type=pytesseract.Output.DICT,
            timeout=OCR_TIMEOUT_S,
        )
    except pytesseract.TesseractNotFoundError as exc:
        raise OCRUnavailableError("Text recognition is not available on this server right now.") from exc
    except RuntimeError as exc:                         # pytesseract raises RuntimeError on timeout
        logger.warning("Tesseract failed: %s", exc)
        raise BillProcessingError("Reading this page took too long. Try a smaller or clearer image.") from exc


def _text_from_data(data: dict) -> tuple[str, list[float]]:
    """Rebuild lines of text, and the list of word confidences, from Tesseract's word table."""
    lines: dict[tuple, list[str]] = {}
    confidences: list[float] = []
    for i, raw_word in enumerate(data.get("text", [])):
        word = (raw_word or "").strip()
        try:
            confidence = float(data["conf"][i])
        except (KeyError, IndexError, TypeError, ValueError):
            confidence = -1.0
        if not word or confidence < 0:                  # conf -1 marks layout rows, not words
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        lines.setdefault(key, []).append(word)
        confidences.append(confidence)
    return "\n".join(" ".join(words) for words in lines.values()), confidences


def _ocr_images(images: list[Image.Image], pages: int) -> ExtractedText:
    texts: list[str] = []
    confidences: list[float] = []
    for image in images:
        text, page_confidences = _text_from_data(_run_tesseract(preprocess(image)))
        if text.strip():
            texts.append(text)
            confidences.extend(page_confidences)

    full = _clean("\n\n".join(texts))
    if not full:
        raise NoTextFoundError("No readable text was found. Try a clearer, well-lit, straight-on photo.")
    mean = round(sum(confidences) / len(confidences), 1) if confidences else None
    return ExtractedText(full, "ocr", mean, pages)


# ---------------------------------------------------------------------------
# Text cleanup
# ---------------------------------------------------------------------------

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _clean(text: str) -> str:
    text = _CONTROL.sub("", text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
