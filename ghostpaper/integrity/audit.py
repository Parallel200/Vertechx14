"""Append-only JSON Lines audit events."""

import json
import os
from datetime import UTC, datetime
from pathlib import Path

from ghostpaper.integrity.canonical import canonical_json


class AuditLog:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def append(self, event: str, **fields: object) -> None:
        entry = {**fields, "event": event, "time": datetime.now(UTC).isoformat()}
        line = canonical_json(entry) + b"\n"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("ab", buffering=0) as log:
            log.write(line)
            os.fsync(log.fileno())


def read_events(path: str | Path) -> list[dict]:
    with Path(path).open(encoding="utf-8") as log:
        return [json.loads(line) for line in log]
