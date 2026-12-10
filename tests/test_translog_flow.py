import json
from base64 import b64decode, b64encode
from hashlib import sha256
from secrets import token_bytes

import pytest
from argon2 import PasswordHasher
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from starlette.datastructures import State

from ghostpaper.hub.app import app, profile
from ghostpaper.hub.exam import ExamSession
from ghostpaper.hub.terminals import BootGate, TerminalGate
from ghostpaper.integrity import canonical_json, commit, to_public
from ghostpaper.integrity.close_record import verify_record
from ghostpaper.integrity.translog import TransparencyLog
from ghostpaper.release.code import encode_code
from ghostpaper.release.shares import deal, encode_shares, publish_shares
from ghostpaper.release.unlock import HubState, unlock, unlock_with_code
from ghostpaper.sealing.keys import generate_board_key, generate_device_key
from ghostpaper.sealing.package import seal
from ghostpaper.sealing.terminals import approve_boot, approve_terminal
from ghostpaper.terminal.client import answer
from ghostpaper.terminal.exam import sign_sheet

CANDIDATE = "private-candidate-id"
PAPER_ID = "private-paper-id"
QUESTION = "What is the text of this private question?"
PAPER = canonical_json(
    {
        "paper_id": PAPER_ID,
        "version": 1,
        "questions": [{"qid": "Q1", "text": QUESTION, "options": ["one", "two", "three", "four"]}],
    }
)
PINS = ("1379", "8264")
WRONG_PINS = ("1378", PINS[1])


@pytest.mark.parametrize("logging", [True, False])
def test_transparency_flow(tmp_path, monkeypatch, logging):
    path = tmp_path / "translog.jsonl"
    log = TransparencyLog(path) if logging else None
    exam, slot, centre = profile.exam.id, 1, 42
    context = {"exam": exam, "slot": slot, "centre": centre}
    release_context = {"exam": exam, "slot": slot, "profile": profile}
    board_key, device_key = generate_board_key(), generate_device_key()
    R, trustees, time_services, share_hashes = deal(profile, exam, slot)

    package, manifest = seal(
        PAPER,
        R=R,
        device_pub=device_key.public_key(),
        version=1,
        board_key=board_key,
        share_hashes=share_hashes,
        translog=log,
        **context,
    )
    assignments = [{"centre_id": "C042", "paper_id": PAPER_ID, "version": 1}]
    papers = [json.loads(PAPER) | {"kind": "main"}]
    salt = token_bytes(32)
    commitment = commit(assignments, papers, [salt], translog=log)
    assert commitment == commit(assignments, papers, [salt])

    release = profile.release
    quorum = trustees[: release.trustee_threshold] + time_services[: release.time_service_threshold]
    message = publish_shares(quorum, translog=log, **release_context)
    assert message == encode_shares(quorum, **release_context)
    hasher = PasswordHasher()
    hub = HubState(centre, device_key, board_key.public_key(), tuple(map(hasher.hash, PINS)))
    with pytest.raises(ValueError, match="PIN verification failed"):
        unlock_with_code(
            package, manifest, encode_code(R, exam, slot), hub=hub, pins=WRONG_PINS, translog=log
        )
    opened = unlock(package, manifest, [message], profile=profile, hub=hub, pins=PINS, translog=log)
    assert opened == PAPER

    terminal_key, hub_key = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    terminals = {CANDIDATE: terminal_key.public_key()}
    session = ExamSession(
        tmp_path / "answers.sqlite",
        paper=opened,
        terminals=terminals,
        hub_key=hub_key,
        translog=log,
        **context,
    )
    files = tmp_path / "terminal"
    files.mkdir()
    client_file = files / "client.py"
    client_file.write_text("# approved\n")
    gate = TerminalGate(board_key.public_key(), approve_terminal(files, board_key), terminals)
    monkeypatch.setattr(app, "state", State({"terminal_gate": gate, "exam": session, "translog": log}))

    with TestClient(app) as client:

        def get_paper():
            challenge = client.post("/terminal/challenge", json={"terminal_id": CANDIDATE})
            assert challenge.status_code == 200
            nonce = bytes.fromhex(challenge.json()["nonce"])
            return client.post("/terminal/paper", json=answer(CANDIDATE, terminal_key, nonce, files))

        response = get_paper()
        assert response.status_code == 200
        visible_paper = json.loads(response.json()["paper"])
        assert visible_paper == session.paper_for(CANDIDATE)
        client_file.write_text("# changed\n")
        response = get_paper()
        assert response.status_code == 403
        refusal = "terminal files do not match the approved manifest"
        assert response.json() == {"detail": refusal}
        submission = sign_sheet(visible_paper, {"Q1": "B"}, terminal_key)
        assert client.post("/exam/submit", json=submission).status_code == 200

    record = session.close(closed_at=1)
    fields = verify_record(record, hub_key.public_key())
    assert (fields.count, fields.closed_at) == (1, 1)
    assert session.close(closed_at=2) == record
    assert publish_shares(quorum, translog=log, contingency_centre=centre, **release_context) == message

    if not logging:
        assert not path.exists()
        return

    raw = path.read_bytes()
    events = [json.loads(line) for line in raw.splitlines()]
    sealed = context | {"version": 1, "package_hash": manifest["package_hash"]}
    published = {
        "exam": exam,
        "slot": slot,
        "trustees": release.trustee_threshold,
        "time_services": release.time_service_threshold,
        "message_sha256": sha256(message).hexdigest(),
    }
    accepted = context | {"release_hash": sha256(R).hexdigest()}
    assert [(event["type"], event["data"]) for event in events] == [
        ("package_sealed", sealed),
        ("assignment_root", to_public(commitment)),
        ("shares_published", published),
        ("r_accepted", accepted),  # wrong PIN
        ("r_accepted", accepted),
        ("unlock", sealed),
        (
            "attestation_result",
            context | {"check": "files", "accepted": True, "reason": "terminal passed the check"},
        ),
        ("attestation_result", context | {"check": "files", "accepted": False, "reason": refusal}),
        (
            "answers_committed",
            context | {"count": 1, "root": fields.root.hex(), "record_sha256": sha256(record).hexdigest()},
        ),
        ("contingency_release", published | {"centre": centre}),
    ]
    secrets = [R, salt, b64decode(submission["sheet"]), *(share.value for share in trustees + time_services)]
    for secret in secrets:
        assert all(value not in raw for value in (secret, secret.hex().encode(), b64encode(secret)))
    assert all(value.encode() not in raw for value in (QUESTION, CANDIDATE, PAPER_ID))
    assert all(value not in WRONG_PINS + PINS for event in events for value in event["data"].values())


def test_boot_attestation_without_session(tmp_path, monkeypatch):
    log = TransparencyLog(tmp_path / "translog.jsonl")
    board_key = generate_board_key()
    gate = BootGate(board_key.public_key(), approve_boot(bytes(32), board_key), {})
    monkeypatch.setattr(app, "state", State({"terminal_gate": gate, "exam": None, "translog": log}))
    with TestClient(app) as client:
        response = client.post(
            "/terminal/paper",
            json={"terminal_id": CANDIDATE, "nonce": "00" * 32, "measurement": "00", "signature": "00"},
        )
    assert response.status_code == 403
    assert log.size == 1
    event = json.loads(log.entry(0))
    assert (event["type"], event["data"]) == (
        "attestation_result",
        {
            "exam": profile.exam.id,
            "slot": None,
            "centre": None,
            "check": "boot",
            "accepted": False,
            "reason": "terminal is not registered",
        },
    )


def test_close_stays_committed_when_log_append_fails(tmp_path):
    log = TransparencyLog(tmp_path / "blocked" / "translog.jsonl")
    log.path.parent.touch()
    options = dict(
        exam=profile.exam.id, slot=1, centre=42, paper=PAPER, terminals={}, hub_key=generate_board_key()
    )
    db = tmp_path / "answers.sqlite"
    session = ExamSession(db, translog=log, **options)
    with pytest.raises(OSError):
        session.close(closed_at=1)
    reopened = ExamSession(db, translog=log, **options)
    record = reopened.close(closed_at=2)
    assert verify_record(record, options["hub_key"].public_key()).closed_at == 1
