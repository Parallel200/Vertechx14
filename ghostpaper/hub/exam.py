"""Serve an unlocked paper, store signed submissions and close the exam."""

import json
import sqlite3
import time
from base64 import b64encode
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from random import SystemRandom
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from ghostpaper.exam_paper import CHOICES, decode_paper
from ghostpaper.integrity.close_record import CloseRecord, sheet_leaf, sign_record
from ghostpaper.integrity.merkle import merkle_root
from ghostpaper.release.shares import exam_tag

SCHEMA = """
CREATE TABLE IF NOT EXISTS session (
    id INTEGER PRIMARY KEY CHECK (id = 1), context TEXT NOT NULL, close_record BLOB
);
CREATE TABLE IF NOT EXISTS shuffle (
    candidate_id TEXT PRIMARY KEY, qids TEXT NOT NULL, option_permutations TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS submission (
    candidate_id TEXT PRIMARY KEY, sheet BLOB NOT NULL, signature BLOB NOT NULL
);
"""


class ExamSession:
    """One slot at one centre. `terminals` maps each candidate to their terminal's public key."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        exam: str,
        slot: int,
        centre: int,
        paper: bytes,
        terminals: Mapping[str, Ed25519PublicKey],
        hub_key: Ed25519PrivateKey,
    ) -> None:
        self.db_path = str(db_path)
        self.exam, self.slot, self.centre = exam, slot, centre
        self.paper = decode_paper(paper)
        self.terminals = dict(terminals)
        self._questions = {question["qid"]: question for question in self.paper["questions"]}
        self._hub_key = hub_key
        context = json.dumps([exam, slot, centre, sha256(paper).hexdigest()])
        with self._transaction(create=True) as db:
            db.execute("INSERT OR IGNORE INTO session (id, context) VALUES (1, ?)", (context,))
            if db.execute("SELECT context FROM session").fetchone()[0] != context:
                raise ValueError("answer database belongs to a different exam session")

    @contextmanager
    def _transaction(self, *, create: bool = False) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.db_path, isolation_level=None)
        try:
            db.execute("PRAGMA synchronous = FULL")
            if create:
                db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")
        finally:
            db.close()

    def register_terminal(self, candidate_id: str, public_key: Ed25519PublicKey) -> None:
        """Accept sheets signed by the key of the candidate's verified terminal, replacing any earlier key."""
        self.terminals[candidate_id] = public_key

    def _terminal(self, candidate_id: str) -> Ed25519PublicKey:
        try:
            return self.terminals[candidate_id]
        except KeyError:
            raise ValueError("unknown candidate") from None

    def paper_for(self, candidate_id: str) -> dict[str, Any]:
        """Return the candidate's shuffled paper, with the same order on every request."""
        self._terminal(candidate_id)
        with self._transaction() as db:
            row = db.execute(
                "SELECT qids, option_permutations FROM shuffle WHERE candidate_id = ?", (candidate_id,)
            ).fetchone()
            if row:
                qids, permutations = map(json.loads, row)
            else:
                rng = SystemRandom()
                qids = rng.sample(list(self._questions), len(self._questions))
                permutations = [rng.sample(range(len(CHOICES)), len(CHOICES)) for _ in qids]
                db.execute(
                    "INSERT INTO shuffle VALUES (?, ?, ?)",
                    (candidate_id, json.dumps(qids), json.dumps(permutations)),
                )
        questions = []
        for qid, permutation in zip(qids, permutations, strict=True):
            question = self._questions[qid]
            # `choice` is the original letter, so signed sheets do not depend on the shuffle.
            options = [{"choice": CHOICES[i], "text": question["options"][i]} for i in permutation]
            questions.append({"qid": qid, "text": question["text"], "options": options})
        return {**self._sheet_context(candidate_id), "questions": questions}

    def _sheet_context(self, candidate_id: str) -> dict[str, Any]:
        return {
            "exam": self.exam,
            "slot": self.slot,
            "centre": self.centre,
            "candidate_id": candidate_id,
            "paper_id": self.paper["paper_id"],
            "version": self.paper["version"],
        }

    def submit(self, candidate_id: str, sheet: bytes, signature: bytes) -> None:
        """Store a candidate's only submission after checking the terminal's signature."""
        try:
            self._terminal(candidate_id).verify(signature, sheet)
        except InvalidSignature as exc:
            raise ValueError("invalid terminal signature") from exc
        try:
            fields = json.loads(sheet)
            answers = fields.pop("answers")
            valid = (
                fields == self._sheet_context(candidate_id)
                and answers.keys() == self._questions.keys()
                and all(answer is None or answer in tuple(CHOICES) for answer in answers.values())
            )
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise ValueError("invalid answer sheet") from exc
        if not valid:
            raise ValueError("answer sheet does not match this exam paper")
        with self._transaction() as db:
            if db.execute("SELECT close_record FROM session").fetchone()[0] is not None:
                raise ValueError("exam is closed")
            try:
                db.execute("INSERT INTO submission VALUES (?, ?, ?)", (candidate_id, sheet, signature))
            except sqlite3.IntegrityError:
                raise ValueError("candidate has already submitted") from None

    def close(self, closed_at: int | None = None) -> bytes:
        """Stop submissions and return the signed record. Closing again returns the same record."""
        with self._transaction() as db:
            record = db.execute("SELECT close_record FROM session").fetchone()[0]
            if record is None:
                rows = db.execute("SELECT candidate_id, sheet FROM submission ORDER BY candidate_id")
                leaves = [sheet_leaf(self.exam, self.slot, self.centre, *row) for row in rows]
                record = sign_record(
                    CloseRecord(
                        exam_tag=exam_tag(self.exam),
                        slot=self.slot,
                        centre=self.centre,
                        count=len(leaves),
                        root=merkle_root(leaves),
                        closed_at=int(time.time()) if closed_at is None else closed_at,
                    ),
                    self._hub_key,
                )
                db.execute("UPDATE session SET close_record = ?", (record,))
        return record

    def export_upload(self) -> dict[str, Any]:
        """Return the close record and every signed sheet, in Merkle leaf order."""
        with self._transaction() as db:
            record = db.execute("SELECT close_record FROM session").fetchone()[0]
            if record is None:
                raise ValueError("exam is still open")
            rows = db.execute("SELECT * FROM submission ORDER BY candidate_id").fetchall()
        sheets = [
            {"candidate_id": candidate_id, "sheet": _encode(sheet), "signature": _encode(signature)}
            for candidate_id, sheet, signature in rows
        ]
        return {"close_record": _encode(record), "sheets": sheets}


def _encode(data: bytes) -> str:
    return b64encode(data).decode()
