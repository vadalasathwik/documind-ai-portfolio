"""Create empty synthetic records in the isolated prescription browser-test SQLite file."""

from __future__ import annotations

import os
import sqlite3
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path


def main() -> None:
    owner_id = sys.argv[1]
    data_dir = Path(os.environ["DOCUMIND_PRESCRIPTION_DATA_DIR"]).resolve(strict=True)
    marker = data_dir / ".documind-runtime.json"
    if not marker.is_file():
        raise RuntimeError("Synthetic runtime ownership marker is missing")
    database = data_dir / "documents.sqlite3"
    if not database.is_file():
        raise RuntimeError("Synthetic runtime medical database is missing")
    created_at = datetime.now(UTC).isoformat()
    record_ids = [uuid.uuid4().hex, uuid.uuid4().hex]
    with sqlite3.connect(database) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        for record_id in record_ids:
            connection.execute(
                "INSERT INTO medical_records(owner_id,record_id,created_at,updated_at) VALUES(?,?,?,?)",
                (owner_id, record_id, created_at, created_at),
            )
    print("\t".join(record_ids))


if __name__ == "__main__":
    main()
