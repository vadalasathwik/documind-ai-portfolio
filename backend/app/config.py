"""Explicit, fail-closed runtime configuration."""

import os
import re
import stat
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs, unquote, urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PROTECTED_PERSONAL_DATA_DIR = PROJECT_ROOT / "data"
DATABASE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


def canonical_non_symlink_path(value: Path, name: str) -> Path:
    if not value.is_absolute():
        raise ValueError(f"{name} must be an absolute path")
    if ".." in value.parts:
        raise ValueError(f"{name} must not contain parent-directory components")
    current = Path(value.anchor)
    for part in value.parts[1:]:
        current = current / part
        try:
            mode = current.lstat().st_mode
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(mode):
            raise ValueError(f"{name} must not contain symbolic links")
    resolved = value.resolve(strict=False)
    if resolved != value:
        raise ValueError(f"{name} must use its canonical absolute path")
    if resolved == Path(resolved.anchor):
        raise ValueError(f"{name} must not be a filesystem root")
    return resolved


def paths_overlap(left: Path, right: Path) -> bool:
    return left == right or left in right.parents or right in left.parents


def database_name_from_url(value: str) -> str:
    parsed = urlsplit(value)
    path_name = unquote(parsed.path.lstrip("/"))
    query_name = parse_qs(parsed.query).get("dbname", [""])[0]
    name = path_name or query_name
    if not DATABASE_NAME.fullmatch(name):
        raise ValueError("Database URL must identify one explicit database name")
    return name


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, env_file_encoding="utf-8", extra="ignore", validate_by_name=True)

    app_name: str = "DocuMind AI"
    app_version: str = "0.1.0"
    app_host: str = "127.0.0.1"
    app_port: int = Field(default=8000, ge=1024, le=65535)
    runtime_environment: Literal["personal", "development", "testing"] = Field(validation_alias="APP_RUNTIME_ENV")
    data_dir: Path = Field(validation_alias="DATA_DIR")
    personal_data_dir: Path | None = Field(default=None, validation_alias="PERSONAL_DATA_DIR")
    personal_database_name: str | None = Field(default=None, validation_alias="PERSONAL_DATABASE_NAME")
    rag_enabled: bool = Field(validation_alias="RAG_ENABLED")
    frontend_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    auth_cookie_secure: bool = False
    auth_session_idle_seconds: int = Field(default=1800, ge=60, le=86400)
    auth_session_absolute_seconds: int = Field(default=43200, ge=300, le=604800)
    system_prompt: str = Field(
        default=(
            "You are DocuMind, a helpful assistant running locally. Answer clearly and honestly. "
            "You do not have access to documents or tools unless they are explicitly provided."
        ),
        max_length=4000,
    )

    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen3.5:9b"
    ollama_embedding_model: str = "nomic-embed-text:latest"
    ollama_context_length: int = Field(default=4096, ge=512, le=32768)
    ollama_max_output_tokens: int = Field(default=1024, ge=16, le=8192)
    ollama_temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    ollama_thinking: bool = False
    ollama_timeout_seconds: float = Field(default=180, gt=0, le=600)
    ollama_max_concurrent_requests: int = Field(default=1, ge=1, le=1)
    resource_context_safety_margin_percent: int = Field(default=8, ge=0, le=25)
    resource_max_cumulative_input_tokens: int = Field(default=16_384, ge=512, le=131_072)
    resource_max_cumulative_output_tokens: int = Field(default=4_096, ge=16, le=32_768)
    resource_max_model_calls: int = Field(default=16, ge=1, le=64)
    resource_max_tool_calls: int = Field(default=8, ge=0, le=64)
    resource_max_graph_steps: int = Field(default=16, ge=1, le=64)
    resource_max_retrieval_rounds: int = Field(default=8, ge=1, le=32)
    resource_max_reformulations: int = Field(default=2, ge=0, le=16)
    resource_global_queue_capacity: int = Field(default=8, ge=0, le=128)
    resource_per_user_active_workflows: int = Field(default=1, ge=1, le=8)
    resource_per_user_queued_requests: int = Field(default=2, ge=0, le=32)
    resource_daily_request_quota: int = Field(default=100, ge=1, le=100_000)
    resource_daily_token_quota: int = Field(default=50_000, ge=1024, le=10_000_000)
    max_request_bytes: int = Field(default=110 * 1024 * 1024, ge=1024, le=120 * 1024 * 1024)
    max_message_chars: int = Field(default=12_000, ge=100, le=50_000)
    max_conversation_messages: int = Field(default=40, ge=2, le=100)
    concurrency_wait_seconds: float = Field(default=30, gt=0, le=180)

    max_document_size_bytes: int = Field(default=20 * 1024 * 1024, ge=1024, le=100 * 1024 * 1024)
    max_document_batch_files: int = Field(default=5, ge=1, le=20)
    max_document_pages: int = Field(default=500, ge=1, le=5000)
    max_extracted_chars: int = Field(default=2_000_000, ge=10_000, le=20_000_000)
    document_queue_size: int = Field(default=20, ge=1, le=200)
    document_worker_concurrency: int = Field(default=1, ge=1, le=2)
    document_chunk_target_tokens: int = Field(default=512, ge=64, le=1024)
    document_chunk_overlap_tokens: int = Field(default=64, ge=0, le=256)
    max_summary_chunks: int = Field(default=200, ge=1, le=1000)
    medical_ingestion_enabled: bool = Field(default=False, validation_alias="MEDICAL_INGESTION_ENABLED")
    database_url: str | None = None
    database_migration_url: str | None = None
    embedding_batch_size: int = Field(default=8, ge=1, le=32)
    embedding_max_concurrency: int = Field(default=1, ge=1, le=2)
    embedding_retry_count: int = Field(default=2, ge=0, le=4)
    embedding_context_tokens: int = Field(default=2048, ge=128, le=8192)
    semantic_candidates: int = Field(default=10, ge=1, le=50)
    keyword_candidates: int = Field(default=10, ge=1, le=50)
    retrieval_top_k: int = Field(default=4, ge=1, le=10)
    retrieval_rrf_k: int = Field(default=60, ge=1, le=200)
    semantic_min_similarity: float = Field(default=0.15, ge=-1.0, le=1.0)
    rag_context_budget: int = Field(default=2300, ge=128, le=3072)

    @field_validator("data_dir")
    @classmethod
    def validate_data_dir(cls, value: Path) -> Path:
        return canonical_non_symlink_path(value, "DATA_DIR")

    @field_validator("personal_data_dir")
    @classmethod
    def validate_personal_data_dir(cls, value: Path | None) -> Path | None:
        return canonical_non_symlink_path(value, "PERSONAL_DATA_DIR") if value is not None else None

    @field_validator("ollama_base_url")
    @classmethod
    def only_local_ollama(cls, value: str) -> str:
        parsed = urlsplit(value.rstrip("/"))
        if (
            parsed.scheme != "http"
            or parsed.hostname not in {"127.0.0.1", "localhost"}
            or parsed.port != 11434
            or parsed.username
            or parsed.password
            or parsed.path
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Ollama must use the local HTTP service on port 11434")
        return f"http://{parsed.hostname}:11434"

    @field_validator("ollama_model")
    @classmethod
    def model_name_is_simple(cls, value: str) -> str:
        if not value or len(value) > 128 or any(c.isspace() for c in value):
            raise ValueError("Model name is invalid")
        return value

    @field_validator("database_url")
    @classmethod
    def database_is_loopback(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parsed = urlsplit(value)
        if parsed.scheme not in {"postgres", "postgresql"} or parsed.hostname not in {"127.0.0.1", "localhost"} or parsed.password is None:
            raise ValueError("DATABASE_URL must use a credentialed PostgreSQL endpoint on loopback")
        database_name_from_url(value)
        return value

    @model_validator(mode="after")
    def validate_runtime_isolation(self) -> "Settings":
        if self.app_host not in {"127.0.0.1", "localhost"}:
            raise ValueError("The backend must bind to loopback")
        if self.ollama_max_output_tokens >= self.ollama_context_length:
            raise ValueError("Maximum output tokens must be smaller than context length")
        if self.resource_max_cumulative_input_tokens < self.ollama_context_length - self.ollama_max_output_tokens:
            raise ValueError("Cumulative input budget must accommodate one configured model call")
        if self.resource_max_cumulative_output_tokens < self.ollama_max_output_tokens:
            raise ValueError("Cumulative output budget must accommodate one configured model call")
        if self.resource_global_queue_capacity < self.resource_per_user_queued_requests:
            raise ValueError("Global queue capacity must accommodate the per-user queue limit")
        if self.document_chunk_overlap_tokens >= self.document_chunk_target_tokens:
            raise ValueError("Document chunk overlap must be smaller than the target")
        if self.medical_ingestion_enabled and self.runtime_environment not in {"development", "testing"}:
            raise ValueError("Medical ingestion can be enabled only in isolated development or testing runtimes")

        protected = self.personal_data_dir
        if self.runtime_environment == "personal":
            if protected is not None and self.data_dir != protected:
                raise ValueError("Personal runtime DATA_DIR must equal PERSONAL_DATA_DIR")
        else:
            if protected is None:
                raise ValueError("PERSONAL_DATA_DIR is required for development and testing runtimes")
            if paths_overlap(self.data_dir, protected):
                raise ValueError("Development and testing DATA_DIR must be separate from protected personal storage")
            if not self.personal_database_name or not DATABASE_NAME.fullmatch(self.personal_database_name):
                raise ValueError("PERSONAL_DATABASE_NAME is required for development and testing runtimes")

        if self.rag_enabled:
            if not self.database_url or not self.database_migration_url:
                raise ValueError("RAG_ENABLED=true requires DATABASE_URL and DATABASE_MIGRATION_URL")
            app_database = database_name_from_url(self.database_url)
            migration_database = database_name_from_url(self.database_migration_url)
            if app_database != migration_database:
                raise ValueError("DATABASE_URL and DATABASE_MIGRATION_URL must target the same database")
            if urlsplit(self.database_url).username == urlsplit(self.database_migration_url).username:
                raise ValueError("DATABASE_URL and DATABASE_MIGRATION_URL must use separate least-privilege roles")
            if self.runtime_environment == "personal" and not self.personal_database_name:
                raise ValueError("PERSONAL_DATABASE_NAME is required for personal RAG runtime")
            if self.runtime_environment == "personal" and self.personal_database_name and app_database != self.personal_database_name:
                raise ValueError("Personal runtime database does not match PERSONAL_DATABASE_NAME")
            if self.runtime_environment == "development":
                if not app_database.startswith("documind_dev_"):
                    raise ValueError("Development RAG must use a database named documind_dev_<name>")
            elif self.runtime_environment == "testing":
                if not app_database.startswith("documind_test_"):
                    raise ValueError("Testing RAG must use a database named documind_test_<name>")
            if self.runtime_environment != "personal" and app_database == self.personal_database_name:
                raise ValueError("Non-personal runtime cannot target PERSONAL_DATABASE_NAME")
            self._validate_migration_endpoint(self.database_migration_url)
        elif self.database_url or self.database_migration_url:
            raise ValueError("Database URLs must be unset when RAG_ENABLED=false")

        origins = [origin.strip() for origin in self.frontend_origins.split(",") if origin.strip()]
        if not origins:
            raise ValueError("At least one frontend origin is required")
        for origin in origins:
            parsed = urlsplit(origin)
            if parsed.scheme != "http" or parsed.hostname not in {"localhost", "127.0.0.1"} or parsed.path or parsed.query or parsed.fragment or parsed.username:
                raise ValueError("Frontend origins must be local HTTP origins without paths or credentials")
        if self.auth_session_idle_seconds > self.auth_session_absolute_seconds:
            raise ValueError("Session idle expiry cannot exceed absolute expiry")
        return self

    def _validate_migration_endpoint(self, value: str) -> None:
        parsed = urlsplit(value)
        if parsed.hostname in {"127.0.0.1", "localhost"}:
            return
        if parsed.hostname is not None:
            raise ValueError("Migration database connections must use loopback or a private runtime socket")
        socket = parse_qs(parsed.query).get("host", [""])[0]
        socket_path = Path(unquote(socket))
        if not socket_path.is_absolute():
            socket_path = PROJECT_ROOT / socket_path
        socket_path = canonical_non_symlink_path(socket_path, "DATABASE_MIGRATION_URL socket")
        expected = canonical_non_symlink_path(self.data_dir / "phase3-postgres" / "socket", "private runtime socket")
        if socket_path != expected:
            raise ValueError("Migration database socket must live under this runtime DATA_DIR")

    @property
    def allowed_origins(self) -> list[str]:
        return [origin.strip() for origin in self.frontend_origins.split(",")]


def get_settings() -> Settings:
    config_path = os.environ.get("DOCUMIND_CONFIG_FILE")
    if not config_path:
        return Settings()
    path = Path(config_path)
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ValueError("DOCUMIND_CONFIG_FILE must name an existing absolute non-symlink config file")
    return Settings(_env_file=path)


get_settings = lru_cache(maxsize=1)(get_settings)
