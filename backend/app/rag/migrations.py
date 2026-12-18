"""Transactional, forward-only versioned migrations with a paired down SQL."""

from pathlib import Path

import psycopg

MIGRATION_DIR = Path(__file__).with_name("migrations")


async def run_migrations(connection_string: str) -> None:
    async with await psycopg.AsyncConnection.connect(connection_string, connect_timeout=5, autocommit=True) as conn:
        for migration in sorted(MIGRATION_DIR.glob("*.up.sql")):
            version = int(migration.name.split("_", 1)[0])
            async with conn.transaction():
                # V1 creates the tracking table as its first statement.
                exists = await conn.execute("SELECT to_regclass('public.schema_migrations')")
                if (await exists.fetchone())[0] is not None:
                    row = await (await conn.execute("SELECT 1 FROM schema_migrations WHERE version=%s", (version,))).fetchone()
                    if row:
                        continue
                statements = [part.strip() for part in migration.read_text(encoding="utf-8").split(";") if part.strip()]
                for statement in statements:
                    await conn.execute(statement, prepare=False)


async def rollback_latest(connection_string: str) -> int | None:
    """Rollback one version; callers must take and verify a backup first."""
    async with await psycopg.AsyncConnection.connect(connection_string, connect_timeout=5, autocommit=True) as conn:
        cursor = await conn.execute("SELECT to_regclass('public.schema_migrations')")
        if (await cursor.fetchone())[0] is None:
            return None
        cursor = await conn.execute("SELECT max(version) FROM schema_migrations")
        version = (await cursor.fetchone())[0]
        if version is None:
            return None
        candidates = list(MIGRATION_DIR.glob(f"{int(version):03d}_*.down.sql"))
        if len(candidates) != 1:
            raise RuntimeError(f"No unique down migration exists for version {version}")
        down = candidates[0]
        async with conn.transaction():
            for statement in (part.strip() for part in down.read_text(encoding="utf-8").split(";") if part.strip()):
                await conn.execute(statement, prepare=False)
        return int(version)
