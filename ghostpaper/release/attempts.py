"""Slow down PIN guessing at a hub without ever locking the centre out."""

import math
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from ghostpaper.integrity.audit import AuditLog

DELAY_FROM = 3  # this many wrong attempts in a row start the delay
FIRST_DELAY = 5
MAX_DELAY = 60  # the longest a centre ever waits on exam day


def delay_after(failures: int) -> int:
    """Return the seconds to wait after this many wrong attempts in a row: 0, 0, 5, 10, 20, 40, 60, 60..."""
    if failures < DELAY_FROM:
        return 0
    return min(MAX_DELAY, FIRST_DELAY * 2 ** min(failures - DELAY_FROM, 10))


class PinAttempts:
    """Count wrong PIN attempts in a file, so restarting the hub does not reset the delay."""

    def __init__(self, path: str | Path, log: AuditLog, clock: Callable[[], float] = time.time) -> None:
        self._log = log
        self._clock = clock
        self._db_path = Path(path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS attempts "
                "(id INTEGER PRIMARY KEY CHECK (id = 1), failures INTEGER NOT NULL, last REAL NOT NULL)"
            )
            db.execute("INSERT OR IGNORE INTO attempts VALUES (1, 0, 0)")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self._db_path, timeout=30)
        db.execute("PRAGMA synchronous = FULL")
        return db

    def begin(self, centre: int) -> int:
        """Count an attempt as wrong before its PINs are checked, or raise while the hub must wait.

        Counting first means that parallel attempts and a power cut during the check gain no free guesses.
        An attempt made during the wait is refused unchecked and does not make the wait longer.
        """
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            failures, last = db.execute("SELECT failures, last FROM attempts").fetchone()
            now, delay = self._clock(), delay_after(failures)
            if now < last:  # the clock was set back: wait once from now, not until it catches up
                last = now
                db.execute("UPDATE attempts SET last = ?", (now,))
            wait = math.ceil(last + delay - now)
            if wait <= 0:
                failures += 1
                db.execute("UPDATE attempts SET failures = ?, last = ?", (failures, now))
        if wait > 0:
            self._log.append("pin_attempt", centre=centre, result="refused", retry_after_seconds=wait)
            raise ValueError(f"too many wrong PIN attempts, try again in {wait} s")
        return failures

    def failed(self, centre: int, failures: int) -> None:
        self._log.append(
            "pin_attempt",
            centre=centre,
            result="wrong",
            failures=failures,
            retry_after_seconds=delay_after(failures),
        )

    def succeeded(self, centre: int) -> None:
        with closing(self._connect()) as db, db:
            db.execute("UPDATE attempts SET failures = 0")
        self._log.append("pin_attempt", centre=centre, result="accepted")
