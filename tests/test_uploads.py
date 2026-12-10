import asyncio
import json
import subprocess
import sys
from base64 import b64decode, b64encode
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
from threading import Barrier

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from starlette.datastructures import State

from ghostpaper.bank import make_bank
from ghostpaper.board.accepted import AcceptedRecords
from ghostpaper.board.app import MAX_UPLOAD_BYTES, app
from ghostpaper.board.uploads import verify_upload
from ghostpaper.exam_paper import encode_paper
from ghostpaper.hub.exam import ExamSession
from ghostpaper.integrity import merkle_root
from ghostpaper.integrity.audit import AuditLog, read_events
from ghostpaper.integrity.close_record import (
    BODY,
    CloseRecord,
    parse_record,
    sheet_leaf,
    sign_record,
    verify_record,
)
from ghostpaper.integrity.translog import TransparencyLog
from ghostpaper.release.shares import exam_tag
from ghostpaper.terminal.exam import sign_sheet

EXAM = "VTX14"
SLOT = 1
CENTRE = "C001"
CLOSE_TIME = 1796904000
MISMATCH = "Merkle root mismatch: uploaded answers differ from the hub's signed close record"
CONFLICT = "a different close record was already accepted for this centre and slot"


TERMINAL = Ed25519PrivateKey.generate()
TERMINALS = dict.fromkeys([*(f"C001-{i:03d}" for i in range(30)), "extra", "C002-000"], TERMINAL.public_key())


def entry(**changes):
    sheet = {
        "exam": EXAM,
        "slot": SLOT,
        "centre": 1,
        "candidate_id": "C001-000",
        "paper_id": "P0001",
        "version": 1,
        "answers": {"T00-Q0000": "A", "T00-Q0001": "D", "T00-Q0002": None},
    } | changes
    data = json.dumps(sheet).encode()
    return {
        "candidate_id": sheet["candidate_id"],
        "sheet": b64encode(data).decode(),
        "signature": b64encode(TERMINAL.sign(data)).decode(),
    }


def edit(item, **changes):
    """Return the entry with some sheet fields changed after signing."""
    return entry(**(json.loads(b64decode(item["sheet"])) | changes))


def sign(key, sheets, *, slot=SLOT, centre=1):
    leaves = [
        sheet_leaf(EXAM, slot, centre, item["candidate_id"], b64decode(item["sheet"])) for item in sheets
    ]
    return sign_record(
        CloseRecord(exam_tag(EXAM), slot, centre, len(sheets), merkle_root(leaves), CLOSE_TIME), key
    )


@pytest.fixture
def upload():
    key = Ed25519PrivateKey.generate()
    sheets = [entry(candidate_id=f"C001-{i:03d}") for i in range(30)]
    return key, sign(key, sheets), sheets


def test_close_record_round_trip(upload):
    key, data, _ = upload
    assert len(data) == 108
    record = parse_record(data)
    assert record == verify_record(data, key.public_key())
    assert (record.slot, record.centre, record.count, record.closed_at) == (SLOT, 1, 30, CLOSE_TIME)


def test_body_only_signature_is_rejected(upload):
    key, data, sheets = upload
    body = data[: BODY.size]
    data = body + key.sign(body)
    with pytest.raises(ValueError, match="invalid close record signature"):
        verify_record(data, key.public_key())
    result = verify_upload(
        data, sheets, {CENTRE: key.public_key()}, exam=EXAM, slots={SLOT}, audit=None, terminal_keys=TERMINALS
    )
    assert not result.accepted
    assert result.reason == "invalid close record signature"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("reorder", None),
        ("edit", MISMATCH),
        ("drop", "count"),
        ("add", "count"),
        ("forged", "signature"),
        ("wrong_registered_key", "signature"),
        ("unregistered", "unregistered centre"),
        ("wrong_exam", "exam"),
        ("wrong_slot", "slot"),
        ("truncated", "108 bytes"),
        ("different_context", "signature"),
        ("zero_centre", "centre number"),
        ("wrong_centre", "centre does not match"),
        ("duplicate", "duplicate candidate_id"),
        ("invalid_answer", "must be A, B, C, D, or null"),
        ("missing_field", "missing version"),
        ("bad_json", "valid JSON"),
        ("bad_base64", "valid base64"),
        ("relabelled", "does not match its upload entry"),
    ],
)
def test_verify_upload(upload, tmp_path, change, reason):
    key, data, sheets = upload
    keys = {CENTRE: key.public_key()}
    exam, slots = EXAM, {SLOT}
    match change:
        case "reorder":
            sheets.reverse()
        case "edit":
            sheets[0] = edit(sheets[0], answers={"T00-Q0000": "B", "T00-Q0001": "D", "T00-Q0002": None})
        case "drop":
            sheets.pop()
        case "add":
            sheets.append(entry(candidate_id="extra"))
        case "forged":
            data = sign(Ed25519PrivateKey.generate(), sheets)
        case "wrong_registered_key":
            keys = {CENTRE: Ed25519PrivateKey.generate().public_key(), "C002": key.public_key()}
        case "unregistered":
            keys.clear()
        case "wrong_exam":
            exam = "OTHER"
        case "wrong_slot":
            slots = {SLOT + 1}
        case "truncated":
            data = data[:-1]
        case "different_context":
            body = data[: BODY.size]
            data = body + key.sign(b"another message type" + body)
        case "zero_centre":
            data = data[:4] + b"\x00\x00" + data[6:]
        case "wrong_centre":
            sheets[0] = edit(sheets[0], centre=2)
        case "duplicate":
            sheets[1] = sheets[0]
        case "invalid_answer":
            sheets[0] = edit(sheets[0], answers={"T00-Q0000": "E"})
        case "missing_field":
            fields = json.loads(b64decode(sheets[0]["sheet"]))
            del fields["version"]
            sheets[0]["sheet"] = b64encode(json.dumps(fields).encode()).decode()
        case "bad_json":
            sheets[0]["sheet"] = b64encode(b"{").decode()
        case "bad_base64":
            sheets[0]["sheet"] = "%%%"
        case "relabelled":
            sheets[0]["candidate_id"] = "C001-999"
    path = tmp_path / "audit.jsonl"
    result = verify_upload(
        data, sheets, keys, exam=exam, slots=slots, audit=AuditLog(path), terminal_keys=TERMINALS
    )
    assert result.accepted is (reason is None)
    if reason is not None:
        assert reason in result.reason
    if change == "edit":
        assert result.reason == MISMATCH
    (event,) = read_events(path)
    assert event == {
        "event": "upload_check",
        "time": event["time"],
        "accepted": result.accepted,
        "reason": result.reason,
        "centre_id": result.centre_id,
        "count": result.count,
        "root": result.root,
        "record_sha256": sha256(data).hexdigest(),
    }
    assert event["time"].endswith("+00:00")


def test_first_accepted_record_survives_restart(upload, tmp_path):
    key, data, sheets = upload
    other = sign_record(replace(parse_record(data), closed_at=CLOSE_TIME + 1), key)
    path = tmp_path / "data" / "accepted.sqlite"
    store = AcceptedRecords(path)
    keys = {CENTRE: key.public_key()}
    assert not path.parent.exists()

    def verify(record, entries, accepted):
        return verify_upload(
            record,
            entries,
            keys,
            exam=EXAM,
            slots={SLOT},
            audit=None,
            terminal_keys=TERMINALS,
            accepted=accepted,
        )

    rejected = verify(other, sheets[:-1], store)
    assert not rejected.accepted
    assert "sheet count" in rejected.reason
    assert not path.exists()
    assert verify(data, sheets, store).accepted
    assert verify(data, sheets, store).accepted

    reopened = AcceptedRecords(path)
    rejected = verify(other, sheets, reopened)
    assert (rejected.accepted, rejected.reason) == (False, CONFLICT)
    assert verify(data, sheets, reopened).accepted


@pytest.mark.parametrize("terminal_keys", [None, {}])
def test_missing_terminal_keys_reject_the_upload(upload, terminal_keys):
    key, data, sheets = upload
    keys = {CENTRE: key.public_key()}
    result = verify_upload(
        data, sheets, keys, exam=EXAM, slots={SLOT}, audit=None, terminal_keys=terminal_keys
    )
    assert (result.accepted, "no terminal keys are registered" in result.reason) == (False, True)


@pytest.mark.parametrize(("slot", "centre"), [(SLOT + 1, 1), (SLOT, 2)])
def test_accepted_records_are_independent(upload, tmp_path, slot, centre):
    key, data, sheets = upload
    store = AcceptedRecords(tmp_path / "accepted.sqlite")
    keys = {CENTRE: key.public_key(), f"C{centre:03d}": key.public_key()}
    options = {
        "exam": EXAM,
        "slots": {SLOT, slot},
        "audit": None,
        "terminal_keys": TERMINALS,
        "accepted": store,
    }
    assert verify_upload(data, sheets, keys, **options).accepted

    other_sheets = [entry(candidate_id=f"C{centre:03d}-000", slot=slot, centre=centre)]
    other = sign(key, other_sheets, slot=slot, centre=centre)
    assert verify_upload(other, other_sheets, keys, **options).accepted


def test_only_one_concurrent_record_is_accepted(upload, tmp_path):
    key, data, sheets = upload
    store = AcceptedRecords(tmp_path / "accepted.sqlite")
    records = [sign_record(replace(parse_record(data), closed_at=CLOSE_TIME + i), key) for i in range(20)]
    ready = Barrier(len(records))
    keys = {CENTRE: key.public_key()}

    def verify(record):
        ready.wait(timeout=10)
        return verify_upload(
            record, sheets, keys, exam=EXAM, slots={SLOT}, audit=None, terminal_keys=TERMINALS, accepted=store
        )

    with ThreadPoolExecutor(max_workers=len(records)) as pool:
        results = list(pool.map(verify, records))
    assert sum(result.accepted for result in results) == 1
    assert all(result.reason == CONFLICT for result in results if not result.accepted)


def test_shared_modules_do_not_load_board_code():
    code = """
import sys
import ghostpaper.hub.exam, ghostpaper.integrity.close_record, ghostpaper.integrity.sheets
assert not any(name.startswith("ghostpaper.board") for name in sys.modules)
"""
    subprocess.run([sys.executable, "-c", code], check=True)  # noqa: S603


@pytest.fixture
def board(tmp_path, monkeypatch):
    """Return a board client and its audit log path. Hub keys are registered per test."""
    audit_path = tmp_path / "data" / "audit.jsonl"
    state = State(
        {
            "hub_keys": {},
            "terminal_keys": TERMINALS,
            "audit": AuditLog(audit_path),
            "slots": {SLOT},
            "accepted": AcceptedRecords(audit_path.with_name("accepted.sqlite")),
        }
    )
    monkeypatch.setattr(app, "state", state)
    return TestClient(app), audit_path


def test_upload_endpoint(upload, board):
    key, record, sheets = upload
    client, audit_path = board
    app.state.hub_keys = {CENTRE: key.public_key()}
    body = {"close_record": b64encode(record).decode(), "sheets": sheets}
    accepted = client.post("/uploads", json=body)
    assert accepted.status_code == 200
    assert accepted.json()["accepted"] is True

    other = sign_record(replace(parse_record(record), closed_at=CLOSE_TIME + 1), key)
    conflict = client.post("/uploads", json={**body, "close_record": b64encode(other).decode()})
    assert (conflict.status_code, conflict.json()) == (
        422,
        accepted.json() | {"accepted": False, "reason": CONFLICT},
    )

    bad_shape = client.post("/uploads", json={**body, "sheets": {}})
    assert bad_shape.status_code == 422
    assert "sheets list" in bad_shape.json()["reason"]
    bad_base64 = client.post("/uploads", json={**body, "close_record": "%%%"})
    assert bad_base64.status_code == 422
    assert "valid base64" in bad_base64.json()["reason"]
    events = read_events(audit_path)
    assert [event["accepted"] for event in events] == [True, False, False, False]
    assert events[1]["reason"] == CONFLICT
    assert [event["record_sha256"] for event in events] == [
        sha256(record).hexdigest(),
        sha256(other).hexdigest(),
        sha256(record).hexdigest(),
        None,
    ]


@pytest.mark.parametrize("content_length", [True, False], ids=["content-length", "chunked"])
def test_oversized_upload(board, content_length):
    _, audit_path = board
    sent_overflow = False

    async def chunks():
        nonlocal sent_overflow
        assert not content_length, "body was read despite oversized Content-Length"
        chunk = b" " * (1024 * 1024)
        for _ in range(8):
            yield chunk
        sent_overflow = True
        yield b" "
        pytest.fail("body was read past the first chunk over the limit")

    async def post():
        headers = {"content-length": str(MAX_UPLOAD_BYTES + 1)} if content_length else {}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://board"
        ) as client:
            return await client.post("/uploads", content=chunks(), headers=headers)

    response = asyncio.run(post())
    assert response.status_code == 413
    assert sent_overflow is (not content_length)
    assert response.json() == {
        "accepted": False,
        "reason": "upload is larger than 8 MiB",
        "centre_id": None,
        "count": None,
        "root": None,
    }
    (event,) = read_events(audit_path)
    assert event == {**response.json(), "event": "upload_check", "time": event["time"], "record_sha256": None}


def test_upload_of_1000_full_sheets_fits(board):
    client, _ = board
    terminal_key, hub_key = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    candidates = [f"C001-{i:03d}" for i in range(1000)]
    answers = {f"T00-Q{i:04d}": "A" for i in range(90)}
    paper = {
        "exam": EXAM,
        "slot": SLOT,
        "centre": 1,
        "paper_id": "P0001",
        "version": 1,
        "questions": [{"qid": qid} for qid in answers],
    }
    sheets = [
        sign_sheet({**paper, "candidate_id": candidate}, answers, terminal_key) for candidate in candidates
    ]
    app.state.hub_keys = {CENTRE: hub_key.public_key()}
    app.state.terminal_keys = dict.fromkeys(candidates, terminal_key.public_key())
    body = {"close_record": b64encode(sign(hub_key, sheets)).decode(), "sheets": sheets}
    request = client.build_request("POST", "/uploads", json=body)
    assert len(request.content) < MAX_UPLOAD_BYTES
    response = client.send(request)
    assert (response.status_code, response.json()["count"]) == (200, 1000)


@pytest.mark.parametrize("change", ["edit", "re_sign", "unknown", "bad_signature_base64"])
def test_real_hub_export_is_accepted_until_changed(board, tmp_path, change):
    client, audit_path = board
    bank = make_bank(0)
    qids = [question.qid for question in bank.by_topic(0)[:9]]
    terminal_key, hub_key = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    candidates = ["C042-001", "C042-002"]
    session = ExamSession(
        tmp_path / "answers.sqlite",
        exam=EXAM,
        slot=SLOT,
        centre=42,
        paper=encode_paper(bank, "P0042", 1, qids),
        terminals=dict.fromkeys(candidates, terminal_key.public_key()),
        hub_key=hub_key,
    )
    for candidate in candidates:
        signed = sign_sheet(session.paper_for(candidate), dict.fromkeys(qids, "A"), terminal_key)
        session.submit(candidate, b64decode(signed["sheet"]), b64decode(signed["signature"]))
    session.close()
    export = session.export_upload()
    app.state.hub_keys = {"C042": hub_key.public_key()}
    app.state.terminal_keys = dict.fromkeys(candidates, terminal_key.public_key())

    app.state.translog = TransparencyLog(tmp_path / "translog.jsonl")
    accepted = client.post("/uploads", json=export)
    assert (accepted.status_code, accepted.json()["accepted"]) == (200, True)
    assert (accepted.json()["centre_id"], accepted.json()["count"]) == ("C042", 2)

    item = export["sheets"][0]
    candidate_id = item["candidate_id"]
    reason = MISMATCH
    if change == "unknown":
        del app.state.terminal_keys[candidate_id]
        reason = f"unknown candidate {candidate_id}"
    elif change == "bad_signature_base64":
        item["signature"] += "\n"
        reason = f"invalid terminal signature for {candidate_id}"
    else:
        sheet = json.loads(b64decode(item["sheet"]))
        sheet["answers"][qids[0]] = "B"
        edited = json.dumps(sheet, sort_keys=True, separators=(",", ":")).encode()
        item["sheet"] = b64encode(edited).decode()
        if change == "re_sign":
            item["signature"] = b64encode(terminal_key.sign(edited)).decode()
        else:
            reason = f"invalid terminal signature for {candidate_id}"
    rejected = client.post("/uploads", json=export)
    assert (rejected.status_code, rejected.json()["reason"]) == (422, reason)
    events = read_events(audit_path)
    assert [event["accepted"] for event in events] == [True, False]
    # The private audit log names the candidate; the public log never does.
    assert events[1]["reason"] == reason
    public = app.state.translog.path.read_text()
    assert json.loads(public.splitlines()[1])["data"]["reason"] == reason.split(" for ")[0].removesuffix(
        f" {candidate_id}"
    )
    assert candidate_id not in public
