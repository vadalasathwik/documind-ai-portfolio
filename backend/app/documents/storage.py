"""Private local file storage and defensive upload validation."""

import asyncio
import hashlib
import json
import os
import re
import tempfile
import unicodedata
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import pymupdf
from docx import Document as WordDocument
from fastapi import UploadFile

from .errors import DocumentError
from ..config import Settings
from ..runtime import MARKER_NAME, validate_cleanup_root

MAX_DOCX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
MAX_DOCX_FILES = 2000
MAX_ZIP_RATIO = 1000
STORAGE_KEY = re.compile(r"^[0-9a-f-]{36}/[0-9a-f]{32}\.(?:pdf|docx|txt)$")


@dataclass(frozen=True)
class StoredDocumentFile:
    id: str
    original_filename: str
    file_type: str
    size: int
    sha256: str
    storage_key: str
    file_metadata: dict[str, str]


class FileStorageService:
    def __init__(self, settings: Settings, max_size: int, max_pages: int, namespace: str = "documents") -> None:
        if namespace not in {"documents", "medical_documents"}:
            raise ValueError("Unsupported document storage namespace")
        data_dir = settings.data_dir
        self.settings = settings
        self.root = data_dir / namespace
        self.temp_root = data_dir / ("medical_tmp" if namespace == "medical_documents" else "tmp")
        self.max_size = max_size
        self.max_pages = max_pages

    def initialize(self) -> None:
        for path in (self.root, self.temp_root):
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.chmod(0o700)

    @staticmethod
    def safe_display_name(name: str | None) -> str:
        if not name:
            raise DocumentError("invalid_filename", "A filename is required.")
        leaf = name.replace("\\", "/").split("/")[-1]
        cleaned = "".join(char for char in leaf if unicodedata.category(char) not in {"Cc", "Cf", "Cs"}).strip(" .")
        if not cleaned or cleaned in {".", ".."}:
            raise DocumentError("invalid_filename", "The filename is not valid.")
        return cleaned[:255]

    async def store_upload(self, upload: UploadFile, owner_id: str) -> StoredDocumentFile:
        filename = self.safe_display_name(upload.filename)
        extension = Path(filename).suffix.lower()
        if extension not in {".pdf", ".docx", ".txt"}:
            raise DocumentError("unsupported_file_type", "Only PDF, DOCX, and UTF-8 TXT files are supported.", 415)

        fd, temp_name = tempfile.mkstemp(prefix="upload-", suffix=".tmp", dir=self.temp_root)
        temp_path = Path(temp_name)
        digest = hashlib.sha256()
        size = 0
        prefix = bytearray()
        try:
            with os.fdopen(fd, "wb") as destination:
                while chunk := await upload.read(64 * 1024):
                    size += len(chunk)
                    if size > self.max_size:
                        raise DocumentError("file_too_large", f"Each document must be no larger than {self.max_size // (1024 * 1024)} MB.", 413)
                    if len(prefix) < 16:
                        prefix.extend(chunk[: 16 - len(prefix)])
                    digest.update(chunk)
                    await asyncio.to_thread(destination.write, chunk)
            if size == 0:
                raise DocumentError("empty_file", "The file is empty.")

            kind = extension[1:]
            metadata = await asyncio.to_thread(self._validate_file, temp_path, kind, bytes(prefix), size)
            document_id = uuid.uuid4().hex
            key = f"{owner_id}/{document_id}.{kind}"
            target = self.root / key
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.replace(temp_path, target)
            target.chmod(0o600)
            return StoredDocumentFile(document_id, filename, kind, size, digest.hexdigest(), key, metadata)
        except BaseException:
            temp_path.unlink(missing_ok=True)
            raise
        finally:
            await upload.close()

    def _validate_file(self, path: Path, kind: str, prefix: bytes, size: int) -> dict[str, Any]:
        if kind == "pdf":
            if not prefix.startswith(b"%PDF-"):
                raise DocumentError("invalid_file_signature", "The file content does not match a PDF document.")
            try:
                with pymupdf.open(path) as document:
                    if not document.is_pdf:
                        raise DocumentError("malformed_document", "The PDF structure is not valid.")
                    if document.page_count > self.max_pages:
                        raise DocumentError("too_many_pages", f"PDFs may contain at most {self.max_pages} pages.", 413)
                    return {key: str(value) for key, value in (document.metadata or {}).items() if value not in (None, "") and key in {"title", "author", "subject", "keywords", "creator", "producer", "creationDate", "modDate"}}
            except DocumentError:
                raise
            except Exception as exc:
                raise DocumentError("malformed_document", "The PDF could not be opened safely.") from exc

        if kind == "docx":
            if not prefix.startswith(b"PK\x03\x04"):
                raise DocumentError("invalid_file_signature", "The file content does not match a DOCX container.")
            try:
                with zipfile.ZipFile(path) as archive:
                    infos = archive.infolist()
                    if len(infos) > MAX_DOCX_FILES:
                        raise DocumentError("archive_too_large", "The DOCX archive contains too many entries.", 413)
                    if "[Content_Types].xml" not in archive.namelist() or "word/document.xml" not in archive.namelist():
                        raise DocumentError("invalid_file_signature", "The ZIP file is not a Word document.")
                    total = 0
                    for info in infos:
                        member = PurePosixPath(info.filename)
                        if member.is_absolute() or ".." in member.parts or info.flag_bits & 0x1:
                            raise DocumentError("unsafe_archive", "The DOCX archive contains an unsafe entry.")
                        mode = info.external_attr >> 16
                        if (mode & 0o170000) == 0o120000:
                            raise DocumentError("unsafe_archive", "The DOCX archive contains a symbolic link.")
                        total += info.file_size
                        if total > MAX_DOCX_UNCOMPRESSED_BYTES or info.file_size > MAX_ZIP_RATIO * max(info.compress_size, 1):
                            raise DocumentError("archive_too_large", "The DOCX expands beyond the allowed processing limit.", 413)
                    if archive.testzip() is not None:
                        raise DocumentError("malformed_document", "The DOCX archive is not valid.")
                word = WordDocument(str(path))
                return {"paragraph_count": str(len(word.paragraphs)), "table_count": str(len(word.tables))}
            except DocumentError:
                raise
            except Exception as exc:
                raise DocumentError("malformed_document", "The DOCX structure could not be opened.") from exc

        if kind == "txt":
            if prefix.startswith((b"%PDF-", b"PK\x03\x04")):
                raise DocumentError("invalid_file_signature", "The file extension does not match its content.")
            try:
                with path.open("rb") as source:
                    raw = source.read(self.max_size + 1)
                text = raw.decode("utf-8", errors="strict")
            except UnicodeDecodeError as exc:
                raise DocumentError("invalid_text_encoding", "Text documents must use valid UTF-8 encoding.") from exc
            if "\x00" in text or any(unicodedata.category(char) == "Cs" for char in text):
                raise DocumentError("unsupported_text_content", "The file contains binary or unsupported text content.")
            return {"encoding": "UTF-8"}

        raise DocumentError("unsupported_file_type", "This file type is not supported.", 415)

    def path_for_key(self, key: str) -> Path:
        if not STORAGE_KEY.fullmatch(key):
            raise DocumentError("invalid_storage_key", "The document storage key is invalid.", 404)
        path = (self.root / key).resolve()
        if self.root.resolve() not in path.parents:
            raise DocumentError("invalid_storage_key", "The document storage key is invalid.", 404)
        return path

    def delete(self, key: str) -> None:
        self.path_for_key(key).unlink(missing_ok=True)

    def clear_temporary_files(self) -> None:
        validate_cleanup_root(self.settings, self.temp_root)
        if self.settings.runtime_environment != "personal":
            marker_path = self.settings.data_dir / MARKER_NAME
            try:
                marker = json.loads(marker_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise RuntimeError("Refusing cleanup without a valid DocuMind runtime marker") from exc
            if marker.get("runtime_environment") != self.settings.runtime_environment:
                raise RuntimeError("Refusing cleanup for a different runtime environment")
        for item in self.temp_root.iterdir():
            if item.is_file() and not item.is_symlink():
                item.unlink(missing_ok=True)

    def remove_unreferenced_files(self, referenced: set[str]) -> None:
        validate_cleanup_root(self.settings, self.temp_root)
        if self.settings.runtime_environment != "personal":
            marker_path = self.settings.data_dir / MARKER_NAME
            try:
                marker = json.loads(marker_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise RuntimeError("Refusing cleanup without a valid DocuMind runtime marker") from exc
            if marker.get("runtime_environment") != self.settings.runtime_environment:
                raise RuntimeError("Refusing cleanup for a different runtime environment")
        for item in self.root.rglob("*"):
            if item.is_file() and not item.is_symlink():
                key = item.relative_to(self.root).as_posix()
                if STORAGE_KEY.fullmatch(key) and key not in referenced:
                    item.unlink(missing_ok=True)
