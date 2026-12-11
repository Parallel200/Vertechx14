"""Store the first accepted close record and its answer sheets for each exam, slot and centre."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

from ghostpaper.integrity.close_record import CloseRecord
from ghostpaper.integrity.sheets import decode_sheet


class AcceptedRecords:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def keep(self, record_fields: CloseRecord, data: bytes, sheets: list[dict]) -> None:
        """Keep a close record and the sheets already checked against it, or refuse a different record."""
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
            db.execute("""
                CREATE TABLE IF NOT EXISTS accepted_sheet (
                    exam_tag BLOB, slot INTEGER, centre INTEGER, candidate_id TEXT, entry TEXT,
                    PRIMARY KEY (exam_tag, slot, centre, candidate_id)
                )
            """)
            db.executemany(
                "INSERT INTO accepted_sheet VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                [(*key, entry["candidate_id"], json.dumps(entry)) for entry in sheets],
            )

    def sheets(self) -> Iterator[dict]:
        """Yield each accepted answer sheet by slot, centre and candidate."""
        if not self.path.exists():
            return
        with closing(sqlite3.connect(self.path, timeout=30)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'accepted_sheet'").fetchone():
                return
            for (entry,) in db.execute(
                "SELECT entry FROM accepted_sheet ORDER BY slot, centre, candidate_id"
            ):
                yield decode_sheet(json.loads(entry))[1]
