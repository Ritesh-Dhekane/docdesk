"""Turn a file into pages of text lines. Text PDFs and plain text only: no OCR."""

import io
import re
from pathlib import PurePosixPath

from pypdf import PdfReader

MAX_BYTES = 25 * 1024 * 1024
MAX_PAGES = 200
MAX_CHARS = 2_000_000
TEXT_TYPES = (".pdf", ".txt")
IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".gif", ".webp", ".heic")
SCANNED = "docdesk does not read scanned images (no OCR). Add a PDF that has selectable text, or a .txt file."


class DocumentError(Exception):
    """A file that cannot be read; the message is meant for the person using docdesk."""


def safe_name(name: str) -> str:
    """Display name only: no directories, control characters or unbounded length."""
    base = PurePosixPath(name.replace("\\", "/")).name
    base = "".join(c for c in base if c.isprintable()).strip().lstrip(".")
    if len(base) > 120:
        suffix = PurePosixPath(base).suffix[:10]
        base = base[: 120 - len(suffix)] + suffix
    if not base:
        raise DocumentError("The file has no usable name.")
    return base


def clean_line(text: str) -> str:
    """Control characters (terminal escapes, text-direction tricks) become spaces; the text is only ever data."""
    return "".join(c if c.isprintable() else " " for c in text)


def read_pages(name: str, data: bytes) -> list[list[str]]:
    """Pages as lists of non-blank lines (trailing spaces removed, leading spaces kept)."""
    ext = PurePosixPath(name).suffix.lower()
    if ext in IMAGE_TYPES:
        raise DocumentError(f"{name}: this is a scanned image. {SCANNED}")
    if ext not in TEXT_TYPES:
        raise DocumentError(f"{name}: only {', '.join(TEXT_TYPES)} files are supported.")
    if len(data) > MAX_BYTES:
        raise DocumentError(f"{name}: larger than the {MAX_BYTES // 1024 // 1024} MB limit.")
    texts = _read_pdf(name, data) if ext == ".pdf" else _read_text(name, data)
    if len(texts) > MAX_PAGES:
        raise DocumentError(f"{name}: more than {MAX_PAGES} pages.")
    if sum(map(len, texts)) > MAX_CHARS:
        raise DocumentError(f"{name}: more text than the {MAX_CHARS:,} character limit.")
    if not any(re.search(r"\w", t) for t in texts):
        hint = f" It looks scanned. {SCANNED}" if ext == ".pdf" else ""
        raise DocumentError(f"{name}: no text found.{hint}")
    return [[clean_line(ln).rstrip() for ln in t.splitlines() if ln.strip()] for t in texts]


def _read_text(name: str, data: bytes) -> list[str]:
    try:
        return data.decode("utf-8-sig").split("\f")
    except UnicodeDecodeError:
        raise DocumentError(f"{name}: not UTF-8 text.") from None


def _read_pdf(name: str, data: bytes) -> list[str]:
    locked = f"{name}: the PDF is password protected. Save an unlocked copy and add that."
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            try:
                opened = reader.decrypt("")
            except Exception:  # e.g. AES without the optional crypto library
                raise DocumentError(locked) from None
            if not opened:
                raise DocumentError(locked)
        if len(reader.pages) > MAX_PAGES:
            raise DocumentError(f"{name}: more than {MAX_PAGES} pages.")
        return [page.extract_text() or "" for page in reader.pages]
    except DocumentError:
        raise
    except Exception:  # pypdf raises many unrelated types on damaged input
        raise DocumentError(f"{name}: could not read this PDF; it may be damaged.") from None
