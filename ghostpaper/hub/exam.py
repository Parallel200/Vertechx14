"""Serve an unlocked paper, store signed submissions and close the exam."""

import json
import sqlite3
import time
from base64 import b64encode
from collections import deque
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from hashlib import sha256
from pathlib import Path
from random import SystemRandom
from threading import Lock
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from ghostpaper.exam_paper import CHOICES, decode_paper
from ghostpaper.integrity.close_record import CloseRecord, sheet_leaf, sign_record
from ghostpaper.integrity.merkle import merkle_root
from ghostpaper.integrity.translog import TransparencyLog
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
CREATE TABLE IF NOT EXISTS boot_evidence (
    candidate_id TEXT PRIMARY KEY, current_proof TEXT NOT NULL, submitted_proof TEXT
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
        translog: TransparencyLog | None = None,
    ) -> None:
        self.exam, self.slot, self.centre = exam, slot, centre
        self.paper = decode_paper(paper)
        self.terminals = dict(terminals)
        self._questions = {question["qid"]: question for question in self.paper["questions"]}
        self._hub_key = hub_key
        self._translog = translog
        context = json.dumps([exam, slot, centre, sha256(paper).hexdigest()])
        self._waiting: deque[tuple[Callable[[sqlite3.Connection], Any], Future[Any]]] = deque()
        self._lock = Lock()
        self._db = sqlite3.connect(db_path, isolation_level=None, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.execute("PRAGMA synchronous = FULL")  # every commit reaches the disk before we reply
        self._db.executescript(SCHEMA)

        def start(db: sqlite3.Connection) -> None:
            db.execute("INSERT OR IGNORE INTO session (id, context) VALUES (1, ?)", (context,))
            if db.execute("SELECT context FROM session").fetchone()[0] != context:
                raise ValueError("answer database belongs to a different exam session")

        self._run(start)

    def _run[T](self, action: Callable[[sqlite3.Connection], T]) -> T:
        """Run `action` in a transaction and return its result once the commit is on disk.

        Requests that arrive during a slow commit wait for it, then share the next one.
        """
        result: Future[T] = Future()
        self._waiting.append((action, result))
        with self._lock:
            if not result.done():
                self._commit_waiting()
        return result.result()

    def _commit_waiting(self) -> None:
        batch = [self._waiting.popleft() for _ in range(len(self._waiting))]
        outcomes: list[tuple[Callable[[Any], None], Any]] = []
        try:
            self._db.execute("BEGIN IMMEDIATE")
            for action, result in batch:
                try:
                    outcomes.append((result.set_result, action(self._db)))
                except ValueError as exc:  # refused before writing anything; the others go on
                    outcomes.append((result.set_exception, exc))
            self._db.execute("COMMIT")
        except BaseException as exc:
            if self._db.in_transaction:
                self._db.execute("ROLLBACK")
            outcomes = [(result.set_exception, exc) for _, result in batch]
        for settle, outcome in outcomes:
            settle(outcome)

    def register_boot(self, candidate_id: str, proof: dict[str, str]) -> None:
        """Remember the current verified boot while preserving any submitted sheet's proof."""
        self._run(
            lambda db: db.execute(
                """INSERT INTO boot_evidence (candidate_id, current_proof) VALUES (?, ?)
                ON CONFLICT(candidate_id) DO UPDATE SET current_proof = excluded.current_proof""",
                (candidate_id, json.dumps(proof)),
            )
        )

    def _terminal(self, db: sqlite3.Connection, candidate_id: str) -> tuple[Ed25519PublicKey, str | None]:
        if key := self.terminals.get(candidate_id):
            return key, None
        row = db.execute(
            "SELECT current_proof FROM boot_evidence WHERE candidate_id = ?", (candidate_id,)
        ).fetchone()
        if row is None:
            raise ValueError("unknown candidate")
        proof = row[0]
        return Ed25519PublicKey.from_public_bytes(bytes.fromhex(json.loads(proof)["signing_key"])), proof

    def paper_for(self, candidate_id: str) -> dict[str, Any]:
        """Return the candidate's shuffled paper, with the same order on every request."""

        def shuffle(db: sqlite3.Connection) -> tuple[str, str]:
            self._terminal(db, candidate_id)
            query = "SELECT qids, option_permutations FROM shuffle WHERE candidate_id = ?"
            if row := db.execute(query, (candidate_id,)).fetchone():
                return row
            rng = SystemRandom()
            qids = rng.sample(list(self._questions), len(self._questions))
            permutations = [rng.sample(range(len(CHOICES)), len(CHOICES)) for _ in qids]
            row = json.dumps(qids), json.dumps(permutations)
            db.execute("INSERT INTO shuffle VALUES (?, ?, ?)", (candidate_id, *row))
            return row

        qids, permutations = map(json.loads, self._run(shuffle))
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
        """Store a candidate's only submission after checking the terminal's signature.

        Sending the stored sheet again succeeds, so a terminal can safely retry after a timeout.
        """

        def store(db: sqlite3.Connection) -> None:
            query = "SELECT sheet, signature FROM submission WHERE candidate_id = ?"
            stored = db.execute(query, (candidate_id,)).fetchone()
            if stored == (sheet, signature):
                return
            key, proof = self._terminal(db, candidate_id)
            try:
                key.verify(signature, sheet)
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
            if stored is not None:
                if stored[0] != sheet:
                    raise ValueError("candidate has already submitted")
                return
            if db.execute("SELECT close_record FROM session").fetchone()[0] is not None:
                raise ValueError("exam is closed")
            db.execute("INSERT INTO submission VALUES (?, ?, ?)", (candidate_id, sheet, signature))
            if proof is not None:
                db.execute(
                    "UPDATE boot_evidence SET submitted_proof = ? WHERE candidate_id = ?",
                    (proof, candidate_id),
                )

        self._run(store)

    def submitted(self) -> int:
        """Count the final sheets stored so far."""
        return self._run(lambda db: db.execute("SELECT COUNT(*) FROM submission").fetchone()[0])

    def close(self, closed_at: int | None = None) -> bytes:
        """Stop submissions and return the signed record. Closing again returns the same record."""

        def sign(db: sqlite3.Connection) -> tuple[bytes, CloseRecord | None]:
            record = db.execute("SELECT close_record FROM session").fetchone()[0]
            if record is not None:
                return record, None
            rows = db.execute("SELECT candidate_id, sheet FROM submission ORDER BY candidate_id")
            leaves = [sheet_leaf(self.exam, self.slot, self.centre, *row) for row in rows]
            fields = CloseRecord(
                exam_tag=exam_tag(self.exam),
                slot=self.slot,
                centre=self.centre,
                count=len(leaves),
                root=merkle_root(leaves),
                closed_at=int(time.time()) if closed_at is None else closed_at,
            )
            record = sign_record(fields, self._hub_key)
            db.execute("UPDATE session SET close_record = ?", (record,))
            return record, fields

        record, fields = self._run(sign)
        if fields is not None and self._translog is not None:
            self._translog.append(
                "answers_committed",
                {
                    "exam": self.exam,
                    "slot": self.slot,
                    "centre": self.centre,
                    "count": fields.count,
                    "root": fields.root.hex(),
                    "record_sha256": sha256(record).hexdigest(),
                },
            )
        return record

    def export_upload(self) -> dict[str, Any]:
        """Return the close record and every signed sheet, in Merkle leaf order."""

        def read(db: sqlite3.Connection) -> tuple[bytes, list[tuple[str, bytes, bytes, str | None]]]:
            record = db.execute("SELECT close_record FROM session").fetchone()[0]
            if record is None:
                raise ValueError("exam is still open")
            rows = db.execute(
                """SELECT submission.candidate_id, sheet, signature, submitted_proof
                FROM submission LEFT JOIN boot_evidence USING (candidate_id)
                ORDER BY submission.candidate_id"""
            )
            return record, rows.fetchall()

        record, rows = self._run(read)
        sheets = []
        for candidate_id, sheet, signature, proof in rows:
            entry = {"candidate_id": candidate_id, "sheet": _encode(sheet), "signature": _encode(signature)}
            if proof is not None:
                entry["boot"] = json.loads(proof)
            sheets.append(entry)
        return {"close_record": _encode(record), "sheets": sheets}


def _encode(data: bytes) -> str:
    return b64encode(data).decode()
