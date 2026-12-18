"""Paragraph/heading-aware chunking with conservative byte bounds and stable IDs."""

import hashlib
import math
import uuid
from typing import Any


def estimate_tokens(text: str) -> int:
    """Approximate tokens as UTF-8 bytes / 4; this is not a model tokenizer."""
    return math.ceil(len(text.encode("utf-8")) / 4)


def _split_utf8(text: str, max_bytes: int) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    size = 0
    for word in text.split():
        encoded = len(word.encode("utf-8"))
        if encoded > max_bytes:
            if current:
                parts.append(" ".join(current))
                current, size = [], 0
            piece: list[str] = []
            piece_size = 0
            for char in word:
                char_size = len(char.encode("utf-8"))
                if piece and piece_size + char_size > max_bytes:
                    parts.append("".join(piece))
                    piece, piece_size = [], 0
                piece.append(char)
                piece_size += char_size
            if piece:
                parts.append("".join(piece))
            continue
        separator = 1 if current else 0
        if current and size + separator + encoded > max_bytes:
            parts.append(" ".join(current))
            current, size = [], 0
            separator = 0
        current.append(word)
        size += separator + encoded
    if current:
        parts.append(" ".join(current))
    return parts


def _tail_by_bytes(text: str, overlap_bytes: int) -> str:
    tail: list[str] = []
    size = 0
    for char in reversed(text):
        char_size = len(char.encode("utf-8"))
        if size + char_size > overlap_bytes:
            break
        tail.append(char)
        size += char_size
    return "".join(reversed(tail)).lstrip()


def chunk_sections(document_id: str, sections: list[dict[str, Any]], target_tokens: int, overlap_tokens: int) -> list[dict[str, Any]]:
    max_bytes = target_tokens * 4
    overlap_bytes = overlap_tokens * 4
    chunks: list[dict[str, Any]] = []
    current_text = ""
    current_page: int | None = None
    current_heading: str | None = None
    current_start = 0
    current_end = 0

    def append_chunk(text: str, page: int | None, heading: str | None, start: int, end: int) -> None:
        ordinal = len(chunks)
        signature = hashlib.sha256(f"{document_id}:{ordinal}:{text}".encode("utf-8")).hexdigest()
        chunks.append({"id": str(uuid.uuid5(uuid.UUID(document_id), signature)), "document_id": document_id, "ordinal": ordinal, "text": text, "estimated_tokens": estimate_tokens(text), "page_number": page, "heading": heading, "start_char": start, "end_char": end})

    def flush() -> None:
        nonlocal current_text
        if current_text.strip():
            append_chunk(current_text, current_page, current_heading, current_start, current_end)
        current_text = ""

    for section in sections:
        body = section["text"].strip()
        if not body:
            continue
        section_page = section.get("page_number")
        section_heading = section.get("heading")
        pieces = _split_utf8(body, max(1, max_bytes - overlap_bytes - 1))
        for piece in pieces:
            combined = f"{current_text}\n\n{piece}" if current_text else piece
            if current_text and len(combined.encode("utf-8")) > max_bytes:
                previous = current_text
                previous_page, previous_heading, previous_start, previous_end = current_page, current_heading, current_start, current_end
                flush()
                overlap = _tail_by_bytes(previous, overlap_bytes)
                current_text = f"{overlap}\n{piece}" if overlap else piece
                current_page = section_page
                current_heading = section_heading
                current_start = max(0, int(section.get("start_char", 0)) - len(overlap))
                current_end = int(section.get("end_char", 0))
                if previous_page is not None and section_page == previous_page:
                    current_page = previous_page
            else:
                if not current_text:
                    current_page = section_page
                    current_heading = section_heading
                    current_start = int(section.get("start_char", 0))
                current_text = combined
                current_end = int(section.get("end_char", current_end))
    flush()
    return chunks
