"""Format-specific, bounded local text extraction with section provenance."""

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pymupdf
from docx import Document as WordDocument
from docx.table import Table
from docx.text.paragraph import Paragraph

from .errors import DocumentCancelled, DocumentError


@dataclass
class ExtractionResult:
    sections: list[dict[str, Any]]
    page_count: int | None
    char_count: int
    metadata: dict[str, str]
    warnings: list[str]


class DocumentExtractionService:
    def __init__(self, max_pages: int, max_chars: int) -> None:
        self.max_pages = max_pages
        self.max_chars = max_chars

    def extract(self, path: Path, file_type: str, cancel: threading.Event | None = None) -> ExtractionResult:
        if file_type == "pdf":
            return self._pdf(path, cancel)
        if file_type == "docx":
            return self._docx(path, cancel)
        if file_type == "txt":
            return self._txt(path, cancel)
        raise DocumentError("unsupported_file_type", "This document type cannot be extracted.", 415)

    def _check_cancel(self, cancel: threading.Event | None) -> None:
        if cancel and cancel.is_set():
            raise DocumentCancelled

    def _check_limit(self, text_size: int) -> None:
        if text_size > self.max_chars:
            raise DocumentError("extracted_text_too_large", "Extracted text exceeds the configured processing limit.", 413)

    def _pdf(self, path: Path, cancel: threading.Event | None) -> ExtractionResult:
        sections: list[dict[str, Any]] = []
        warnings: list[str] = []
        char_count = 0
        try:
            with pymupdf.open(path) as document:
                if document.page_count > self.max_pages:
                    raise DocumentError("too_many_pages", f"PDFs may contain at most {self.max_pages} pages.", 413)
                metadata = {key: str(value) for key, value in (document.metadata or {}).items() if value not in (None, "") and key in {"title", "author", "subject", "keywords", "creator", "producer", "creationDate", "modDate"}}
                any_text = False
                for page_index, page in enumerate(document):
                    self._check_cancel(cancel)
                    content = page.get_text("text")
                    char_count += len(content)
                    self._check_limit(char_count)
                    if content.strip():
                        any_text = True
                    else:
                        warnings.append(f"Page {page_index + 1} contains no extractable text.")
                    sections.append(self._section(len(sections), "page", f"Page {page_index + 1}", content, page_index + 1, None, char_count - len(content), char_count))
                if document.page_count and not any_text:
                    warnings.append("This PDF appears image-only or scanned. OCR is required but is not available in Phase 2.")
                return ExtractionResult(sections, document.page_count, char_count, metadata, warnings)
        except (DocumentCancelled, DocumentError):
            raise
        except Exception as exc:
            raise DocumentError("malformed_document", "The PDF text could not be extracted.") from exc

    def _docx(self, path: Path, cancel: threading.Event | None) -> ExtractionResult:
        sections: list[dict[str, Any]] = []
        char_count = 0
        current_heading: str | None = None
        try:
            document = WordDocument(str(path))
            for block in document.iter_inner_content():
                self._check_cancel(cancel)
                if isinstance(block, Paragraph):
                    content = block.text
                    if not content.strip():
                        continue
                    style_name = block.style.name if block.style is not None else ""
                    is_heading = style_name.lower().startswith("heading") or style_name.lower() in {"title", "subtitle"}
                    if is_heading:
                        current_heading = content.strip()
                    char_count += len(content) + 1
                    self._check_limit(char_count)
                    kind = "heading" if is_heading else "paragraph"
                    label = f"Heading: {current_heading}" if is_heading else (current_heading or f"Paragraph {len(sections) + 1}")
                    sections.append(self._section(len(sections), kind, label, content, None, current_heading if not is_heading else None, char_count - len(content), char_count))
                elif isinstance(block, Table):
                    rows: list[str] = []
                    for row in block.rows:
                        cells = [cell.text.strip().replace("\n", " / ") for cell in row.cells]
                        rows.append(" | ".join(cells))
                    content = "\n".join(rows)
                    if not content.strip():
                        continue
                    char_count += len(content) + 1
                    self._check_limit(char_count)
                    sections.append(self._section(len(sections), "table", current_heading or f"Table {sum(1 for item in sections if item['kind'] == 'table') + 1}", content, None, current_heading, char_count - len(content), char_count))
            metadata = {"paragraph_count": str(len(document.paragraphs)), "table_count": str(len(document.tables))}
            return ExtractionResult(sections, None, char_count, metadata, [])
        except (DocumentCancelled, DocumentError):
            raise
        except Exception as exc:
            raise DocumentError("malformed_document", "The DOCX text could not be extracted.") from exc

    def _txt(self, path: Path, cancel: threading.Event | None) -> ExtractionResult:
        self._check_cancel(cancel)
        try:
            content = path.read_bytes().decode("utf-8", errors="strict")
        except (UnicodeDecodeError, OSError) as exc:
            raise DocumentError("invalid_text_encoding", "The TXT document is not valid UTF-8.") from exc
        if "\x00" in content:
            raise DocumentError("unsupported_text_content", "The TXT document contains binary data.")
        self._check_limit(len(content))
        sections: list[dict[str, Any]] = []
        cursor = 0
        for paragraph in content.split("\n\n"):
            self._check_cancel(cancel)
            if paragraph.strip():
                start = content.find(paragraph, cursor)
                end = start + len(paragraph)
                sections.append(self._section(len(sections), "paragraph", f"Paragraph {len(sections) + 1}", paragraph, None, None, start, end))
                cursor = end
        if not sections and content:
            sections.append(self._section(0, "text", "Text", content, None, None, 0, len(content)))
        return ExtractionResult(sections, None, len(content), {"encoding": "UTF-8"}, [])

    @staticmethod
    def _section(ordinal: int, kind: str, label: str, text: str, page: int | None, heading: str | None, start: int, end: int) -> dict[str, Any]:
        return {"ordinal": ordinal, "kind": kind, "source_label": label, "text": text, "page_number": page, "heading": heading, "start_char": start, "end_char": end}
