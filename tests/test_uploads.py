import base64
import subprocess
import sys
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from ghostpaper.board.app import app
from ghostpaper.board.uploads import verify_upload
from ghostpaper.integrity.audit import AuditLog, read_events
from ghostpaper.integrity.close_record import parse_close_record, sign_close_record
from ghostpaper.integrity.sheets import sheet_root

EXAM = "VTX14"
SLOT = 1
CENTRE = "C001"
CLOSE_TIME = 1796904000
MISMATCH = "Merkle root mismatch: uploaded answers differ from the hub's signed close record"


@pytest.fixture
def upload():
    key = Ed25519PrivateKey.generate()
    sheets = [
        {
            "candidate_id": f"C001-{i:03d}",
            "centre_id": CENTRE,
            "paper_id": "P0001",
            "version": 1,
            "answers": ["A", "D", None],
            "terminal_signature": "abc123",
        }
        for i in range(30)
    ]
    record = sign_close_record(
        key, exam=EXAM, slot=SLOT, centre_id=CENTRE, count=30, close_time=CLOSE_TIME, root=sheet_root(sheets)
    )
    return key, record, sheets


def test_close_record_round_trip(upload):
    _, data, sheets = upload
    assert len(data) == 108
    record = parse_close_record(data)
    assert record.body + record.signature == data
    assert len(record.body) == 44
    assert (record.slot, record.centre, record.count, record.close_time) == (SLOT, 1, 30, CLOSE_TIME)
    assert record.root == sheet_root(sheets)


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
        ("truncated", "exactly 108 bytes"),
        ("different_context", "signature"),
        ("zero_centre", "centre number"),
        ("wrong_centre", "centre_id"),
        ("duplicate", "duplicate candidate_id"),
        ("invalid_answer", "must be A, B, C, D, or null"),
        ("bad_extra", "encodable as canonical JSON"),
        ("no_context", "signature"),
    ],
)
def test_verify_upload(upload, tmp_path, change, reason):
    key, data, sheets = upload
    keys = {CENTRE: key.public_key()}
    exam, slot = EXAM, SLOT
    match change:
        case "reorder":
            sheets.reverse()
        case "edit":
            sheets[0]["answers"][0] = "B"
        case "drop":
            sheets.pop()
        case "add":
            sheets.append({**sheets[0], "candidate_id": "extra"})
        case "forged":
            data = sign_close_record(
                Ed25519PrivateKey.generate(),
                exam=exam,
                slot=slot,
                centre_id=CENTRE,
                count=len(sheets),
                close_time=CLOSE_TIME,
                root=sheet_root(sheets),
            )
        case "wrong_registered_key":
            keys = {CENTRE: Ed25519PrivateKey.generate().public_key(), "C002": key.public_key()}
        case "unregistered":
            keys.clear()
        case "wrong_exam":
            exam = "OTHER"
        case "wrong_slot":
            slot += 1
        case "truncated":
            data = data[:-1]
        case "different_context":
            body = parse_close_record(data).body
            data = body + key.sign(b"ghostpaper/close-record/v2\x00" + body)
        case "zero_centre":
            data = data[:4] + b"\x00\x00" + data[6:]
        case "wrong_centre":
            sheets[0]["centre_id"] = "C002"
        case "duplicate":
            sheets[1]["candidate_id"] = sheets[0]["candidate_id"]
        case "invalid_answer":
            sheets[0]["answers"][0] = "E"
        case "bad_extra":
            sheets[0]["extra"] = object()
        case "no_context":
            body = parse_close_record(data).body
            data = body + key.sign(body)
    path = tmp_path / "audit.jsonl"
    result = verify_upload(data, sheets, keys, exam=exam, slot=slot, audit=AuditLog(path))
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


def test_shared_module_can_sign_without_board():
    subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-c",
            """
import sys
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from ghostpaper.integrity.close_record import sign_close_record
from ghostpaper.integrity.sheets import sheet_root

assert len(sign_close_record(
    Ed25519PrivateKey.generate(), exam="VTX14", slot=1, centre_id="C001", count=0,
    close_time=0, root=sheet_root([]),
)) == 108
assert not any(name.startswith("ghostpaper.board") for name in sys.modules)
""",
        ],
        check=True,
    )


def test_upload_endpoint(upload, tmp_path, monkeypatch):
    key, record, sheets = upload
    audit_path = tmp_path / "data" / "audit.jsonl"
    monkeypatch.setattr(app.state, "hub_keys", {CENTRE: key.public_key()})
    monkeypatch.setattr(app.state.audit, "path", audit_path)
    client = TestClient(app)
    body = {"close_record": base64.b64encode(record).decode(), "sheets": sheets, "slot": SLOT}
    accepted = client.post("/uploads", json=body)
    assert accepted.status_code == 200
    assert accepted.json()["accepted"] is True

    sheets[0]["answers"][0] = "B"
    edited = client.post("/uploads", json=body)
    assert edited.status_code == 422
    assert edited.json()["accepted"] is False
    assert edited.json()["reason"] == MISMATCH
    assert [(event["event"], event["accepted"]) for event in read_events(audit_path)] == [
        ("upload_check", True),
        ("upload_check", False),
    ]

    bad_shape = client.post("/uploads", json={**body, "slot": True})
    assert bad_shape.status_code == 422
    assert "integer slot" in bad_shape.json()["reason"]
    bad_base64 = client.post("/uploads", json={**body, "close_record": "%%%"})
    assert bad_base64.status_code == 422
    assert "valid base64" in bad_base64.json()["reason"]
    events = read_events(audit_path)
    assert [event["accepted"] for event in events] == [True, False, False, False]
    assert [event["record_sha256"] for event in events] == [sha256(record).hexdigest()] * 3 + [None]
