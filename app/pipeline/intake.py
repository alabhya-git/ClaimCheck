"""Stage 1: intake. Hash, page count, text layer or scan."""
from __future__ import annotations

import hashlib

import fitz

from .. import config


class IntakeError(Exception):
    pass


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def open_pdf(data: bytes):
    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception as e:  # noqa: BLE001
        raise IntakeError(f"Not a readable PDF ({type(e).__name__})") from e
    if doc.needs_pass:
        raise IntakeError("The PDF is password-protected")
    return doc


def inspect(data: bytes) -> dict:
    if not data:
        raise IntakeError("Empty file")
    if len(data) > config.MAX_UPLOAD_BYTES:
        raise IntakeError(f"File is larger than {config.MAX_UPLOAD_BYTES // (1024 * 1024)} MB")
    if not data[:1024].lstrip().startswith(b"%PDF"):
        raise IntakeError("Not a PDF file")
    doc = open_pdf(data)
    pages = len(doc)
    if pages == 0:
        raise IntakeError("The PDF has no pages")
    if pages > config.MAX_PAGES:
        raise IntakeError(f"The PDF has {pages} pages; the limit is {config.MAX_PAGES}")
    words = [len(p.get_text("words")) for p in doc]
    read_type = "text" if sum(words) >= 15 else "scanned"
    return {
        "sha256": sha256(data),
        "page_count": pages,
        "read_type": read_type,
        "words_per_page": words,
        "size_bytes": len(data),
        "page_size": [round(doc[0].rect.width, 1), round(doc[0].rect.height, 1)],
        "doc": doc,
    }
