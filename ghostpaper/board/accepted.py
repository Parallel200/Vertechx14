"""Store the first accepted close record for each exam, slot and centre."""

import sqlite3
from contextlib import closing
from pathlib import Path

from ghostpaper.integrity.close_record import CloseRecord


class AcceptedRecords:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def keep(self, record_fields: CloseRecord, data: bytes) -> None:
        key = (record_fields.exam_tag, record_fields.slot, record_fields.centre)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            db.execute("PRAGMA synchronous = FULL")
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS accepted_record (
                    exam_tag BLOB, slot INTEGER, centre INTEGER, record BLOB,
                    PRIMARY KEY (exam_tag, slot, centre)
                )
            """)
            db.execute("INSERT INTO accepted_record VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING", (*key, data))
            (stored,) = db.execute(
                "SELECT record FROM accepted_record WHERE exam_tag = ? AND slot = ? AND centre = ?", key
            ).fetchone()
            if stored != data:
                raise ValueError("a different close record was already accepted for this centre and slot")
