"""Small async PostgreSQL boundary with parameterized query access."""

from collections.abc import AsyncIterator
from contextvars import ContextVar

import psycopg
from psycopg import AsyncConnection

from ..config import Settings, database_name_from_url

current_owner_id: ContextVar[str | None] = ContextVar("documind_owner_id", default=None)


class RagDatabase:
    def __init__(self, settings: Settings) -> None:
        self.url = settings.database_url
        self.migration_url = settings.database_migration_url or settings.database_url
        self.enabled = settings.rag_enabled

    @property
    def configured(self) -> bool:
        return self.enabled and self.url is not None

    async def validate_identity(self) -> str:
        """Read-only target check that must complete before any startup mutation."""
        if not self.url or not self.migration_url:
            raise RuntimeError("RAG is enabled but both PostgreSQL URLs are required")
        expected = database_name_from_url(self.url)
        migration_expected = database_name_from_url(self.migration_url)
        if expected != migration_expected:
            raise RuntimeError("PostgreSQL runtime and migration URLs target different databases")
        for label, url in (("runtime", self.url), ("migration", self.migration_url)):
            try:
                async with await AsyncConnection.connect(
                    url,
                    connect_timeout=3,
                    autocommit=False,
                    options="-c default_transaction_read_only=on",
                ) as conn:
                    await conn.execute("SET TRANSACTION READ ONLY")
                    row = await (await conn.execute("SELECT current_database(), current_schema()")).fetchone()
                    if row != (expected, "public"):
                        raise RuntimeError(f"PostgreSQL {label} identity does not match the configured database")
                    await conn.rollback()
            except RuntimeError:
                raise
            except Exception as exc:
                raise RuntimeError(f"PostgreSQL {label} identity could not be verified; startup is refusing to mutate storage") from exc
        return expected

    async def connect(self) -> AsyncConnection:
        if not self.url:
            raise RuntimeError("RAG database is not configured")
        conn = await psycopg.AsyncConnection.connect(self.url, connect_timeout=5, autocommit=False)
        owner_id = current_owner_id.get() or "__system__"
        await conn.execute("SELECT set_config('documind.owner_id', %s, false)", (owner_id,))
        await conn.commit()
        return conn

    async def migrate(self) -> None:
        if not self.migration_url:
            raise RuntimeError("RAG migration database is not configured")
        from .migrations import run_migrations

        await run_migrations(self.migration_url)
