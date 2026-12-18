"""Typed document API contracts; local filesystem paths are never serialized."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

DocumentType = Literal["pdf", "docx", "txt"]
ProcessingStatus = Literal["uploaded", "queued", "processing", "preparing", "ready", "failed", "cancelled"]
SubtaskStatus = Literal["not_started", "queued", "processing", "ready", "failed", "cancelled"]
SummaryMode = Literal["overview", "concise", "detailed", "key_points", "structured"]
JobType = Literal["process", "summary"]
JobStatusValue = Literal["queued", "processing", "ready", "failed", "cancelled"]


class DocumentMetadata(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    original_filename: str
    file_type: DocumentType
    file_size: int
    sha256: str
    uploaded_at: datetime
    processing_status: ProcessingStatus
    extraction_status: SubtaskStatus
    summary_status: SubtaskStatus
    page_count: int | None = None
    extracted_char_count: int = 0
    estimated_token_count: int = 0
    chunk_count: int = 0
    processing_duration_ms: int | None = None
    extraction_warnings: list[str] = Field(default_factory=list)
    file_metadata: dict[str, str] = Field(default_factory=dict)
    index_status: Literal["not_indexed", "queued", "indexing", "ready", "failed", "cancelled", "stale"] = "not_indexed"
    index_progress: int = Field(default=0, ge=0, le=100)
    index_error_code: str | None = None


class DocumentSection(BaseModel):
    id: str
    ordinal: int
    kind: Literal["page", "paragraph", "heading", "table", "text"]
    source_label: str
    text: str
    page_number: int | None = None
    heading: str | None = None


class DocumentChunk(BaseModel):
    id: str
    ordinal: int
    text: str
    estimated_tokens: int
    page_number: int | None = None
    heading: str | None = None
    start_char: int
    end_char: int


class DocumentListResponse(BaseModel):
    documents: list[DocumentMetadata]
    total: int
    offset: int
    limit: int


class UploadIssue(BaseModel):
    filename: str
    code: str
    message: str


class UploadResponse(BaseModel):
    documents: list[DocumentMetadata]
    issues: list[UploadIssue]


class SectionListResponse(BaseModel):
    sections: list[DocumentSection]
    total: int
    offset: int
    limit: int


class ChunkListResponse(BaseModel):
    chunks: list[DocumentChunk]
    total: int
    offset: int
    limit: int


class SummaryRequest(BaseModel):
    mode: SummaryMode


class StructuredFact(BaseModel):
    label: str
    value: str
    source: str


class StructuredSummary(BaseModel):
    overview: str
    key_points: list[str]
    facts: list[StructuredFact] = Field(default_factory=list)


class DocumentSummary(BaseModel):
    id: str
    document_id: str
    mode: SummaryMode
    content: str
    source_references: list[str] = Field(default_factory=list)
    ai_generated: Literal[True] = True
    created_at: datetime


class JobStatus(BaseModel):
    id: str
    owner_id: str | None = Field(default=None, exclude=True)
    document_id: str
    kind: JobType
    mode: SummaryMode | None = None
    status: JobStatusValue
    progress: int = Field(ge=0, le=100)
    error_code: str | None = None
    created_at: datetime
    updated_at: datetime
