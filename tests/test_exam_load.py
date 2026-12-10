"""Many candidates at once on a hub whose disk is slow to commit."""

import functools
import sqlite3
import time
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostpaper.bank import make_bank
from ghostpaper.exam_paper import encode_paper
from ghostpaper.hub.app import app as hub_app
from ghostpaper.hub.exam import ExamSession
from ghostpaper.hub.serve import serve
from ghostpaper.integrity import merkle_root
from ghostpaper.integrity.close_record import sheet_leaf, verify_record
from ghostpaper.terminal.client import post
from ghostpaper.terminal.exam import sign_sheet

CANDIDATES = [f"C042-{number:03d}" for number in range(1, 201)]
COMMIT_SECONDS = 0.2


class SlowDisk(sqlite3.Connection):
    """Make every commit take as long as it does on a busy disk."""

    def execute(self, sql, *args):
        if sql == "COMMIT":
            time.sleep(COMMIT_SECONDS)
        return super().execute(sql, *args)


@pytest.fixture
def slow_hub(tmp_path, monkeypatch):
    monkeypatch.setattr(sqlite3, "connect", functools.partial(sqlite3.connect, factory=SlowDisk))
    bank = make_bank(0)
    terminal_key, hub_key = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    session = ExamSession(
        tmp_path / "answers.sqlite",
        exam="VTX14",
        slot=1,
        centre=42,
        paper=encode_paper(bank, "P0042", 1, [question.qid for question in bank.by_topic(0)[:9]]),
        terminals=dict.fromkeys(CANDIDATES, terminal_key.public_key()),
        hub_key=hub_key,
    )
    hub_app.state.exam = session
    with serve(hub_app) as address:
        yield session, address, terminal_key, hub_key
    hub_app.state.exam = None


def test_200_concurrent_submissions_are_all_stored(slow_hub):
    session, address, terminal_key, hub_key = slow_hub

    def sit_exam(candidate):
        paper = session.paper_for(candidate)
        answers = {question["qid"]: question["options"][0]["choice"] for question in paper["questions"]}
        submission = sign_sheet(paper, answers, terminal_key)
        return submission, *post(address, "/exam/submit", submission)

    with ThreadPoolExecutor(len(CANDIDATES)) as pool:
        results = list(pool.map(sit_exam, CANDIDATES))
    assert [reply for _, status, reply in results if status != 200] == []

    record = verify_record(session.close(), hub_key.public_key())
    stored = {entry["candidate_id"]: entry["sheet"] for entry in session.export_upload()["sheets"]}
    assert stored == {submission["candidate_id"]: submission["sheet"] for submission, _, _ in results}
    leaves = [sheet_leaf("VTX14", 1, 42, name, b64decode(stored[name])) for name in CANDIDATES]
    assert (record.count, record.root) == (len(CANDIDATES), merkle_root(leaves))


def test_failed_commit_is_reported_and_can_be_retried(slow_hub, monkeypatch):
    session, _, terminal_key, _ = slow_hub
    assert session._db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    assert session._db.execute("PRAGMA synchronous").fetchone() == (2,)  # FULL
    submission = sign_sheet(session.paper_for(CANDIDATES[0]), {}, terminal_key)
    arguments = CANDIDATES[0], b64decode(submission["sheet"]), b64decode(submission["signature"])

    def disk_full(self, sql, *args):
        if sql == "COMMIT":
            raise sqlite3.OperationalError("database or disk is full")
        return sqlite3.Connection.execute(self, sql, *args)

    with monkeypatch.context() as patch:
        patch.setattr(SlowDisk, "execute", disk_full)
        with pytest.raises(sqlite3.OperationalError, match="disk is full"):
            session.submit(*arguments)
    session.submit(*arguments)
    session.close()
    assert len(session.export_upload()["sheets"]) == 1
