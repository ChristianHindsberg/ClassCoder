"""Turning uploaded course materials into page- or slide-numbered chunks for the tutor."""

import re
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models import Material, MaterialChunk
from app.tutor.embeddings import Embedder

KINDS = {
    ".pdf": "pdf",
    ".pptx": "slides",
    ".md": "markdown",
    ".markdown": "markdown",
    ".txt": "text",
}
MAX_CHUNK_CHARS = 1200
LOCATION_WORDS = {"pdf": "page", "slides": "slide", "markdown": "section", "text": "section"}


def kind_for(filename: str) -> str:
    kind = KINDS.get(Path(filename).suffix.lower())
    if kind is None:
        raise HTTPException(400, "Upload a PDF, a PowerPoint (.pptx), Markdown or a text file.")
    return kind


def location_label(kind: str | None, number) -> str:
    """Where in a material a chunk comes from: "page 3" (PDF), "slide 2" (PowerPoint), or
    "section 1" (Markdown is split at headings; a text file is one section)."""
    return f"{LOCATION_WORDS.get(kind, 'page')} {number}"


def extract_pages(path: Path, kind: str) -> list[tuple[int, str]]:
    """Returns (page or slide number, text). Markdown is numbered by heading section."""
    if kind == "pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        return [(number, page.extract_text() or "") for number, page in enumerate(reader.pages, start=1)]
    if kind == "slides":
        from pptx import Presentation

        pages = []
        for number, slide in enumerate(Presentation(str(path)).slides, start=1):
            parts = [shape.text_frame.text for shape in slide.shapes if shape.has_text_frame]
            if slide.has_notes_slide:
                parts.append(slide.notes_slide.notes_text_frame.text)
            pages.append((number, "\n".join(p for p in parts if p.strip())))
        return pages
    text = path.read_text(encoding="utf-8", errors="replace")
    if kind == "markdown":
        sections = re.split(r"(?m)^(?=#{1,3} )", text)
        return [(number, part) for number, part in enumerate((s for s in sections if s.strip()), start=1)]
    return [(1, text)]


def split_long(text: str) -> list[str]:
    text = text.strip()
    if len(text) <= MAX_CHUNK_CHARS:
        return [text] if text else []
    pieces, current = [], ""
    for paragraph in re.split(r"\n\s*\n", text):
        if current and len(current) + len(paragraph) > MAX_CHUNK_CHARS:
            pieces.append(current.strip())
            current = ""
        while len(paragraph) > MAX_CHUNK_CHARS:
            pieces.append(paragraph[:MAX_CHUNK_CHARS])
            paragraph = paragraph[MAX_CHUNK_CHARS:]
        current += paragraph + "\n\n"
    if current.strip():
        pieces.append(current.strip())
    return pieces


NO_TEXT_IN_PDF = (
    "No text could be read from this PDF, so the tutor cannot use it. It may be scanned pages "
    "(images). Upload a PDF with selectable text, or the slides as .pptx."
)
NO_TEXT = "This file has no text, so the tutor cannot use it."


def ingest_warning(kind: str, chunk_count: int) -> str | None:
    """What to tell the professor after an upload: a file the tutor got no text from is kept,
    but it is useless to the tutor. None when the upload is fine."""
    if chunk_count > 0:
        return None
    return NO_TEXT_IN_PDF if kind == "pdf" else NO_TEXT


def ingest(db: Session, material: Material, path: Path, embedder: Embedder) -> int:
    """Stores the material's chunks and returns how many there are. 0 means no text was found;
    see ingest_warning."""
    chunks = [
        (page, piece) for page, text in extract_pages(path, material.kind) for piece in split_long(text)
    ]
    if not chunks:
        return 0
    vectors = embedder.embed([text for _, text in chunks])
    for (page, text), vector in zip(chunks, vectors, strict=True):
        db.add(MaterialChunk(material_id=material.id, page_or_slide=page, text=text, embedding=vector))
    return len(chunks)
