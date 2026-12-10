import shutil
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from ghostpaper import terminal
from ghostpaper.hub.app import app
from ghostpaper.hub.terminals import CHALLENGE_SECONDS, TerminalGate
from ghostpaper.sealing.keys import generate_board_key
from ghostpaper.sealing.terminals import approve_terminal
from ghostpaper.terminal.client import answer

BOARD_KEY, TERMINAL_KEY = generate_board_key(), Ed25519PrivateKey.generate()
TERMINALS = {"seat-01": TERMINAL_KEY.public_key()}


@pytest.fixture
def files(tmp_path):
    copy = tmp_path / "terminal"
    shutil.copytree(Path(terminal.__file__).parent, copy, ignore=shutil.ignore_patterns("__pycache__"))
    return copy


@pytest.fixture
def hub(files):
    manifest = approve_terminal(files, BOARD_KEY)
    app.state.terminal_gate = TerminalGate(BOARD_KEY.public_key(), manifest, TERMINALS)
    app.state.paper = "the paper"
    yield TestClient(app)
    app.state.terminal_gate = app.state.paper = None


def signed_answer(hub, files, key=TERMINAL_KEY):
    challenge = hub.post("/terminal/challenge", json={"terminal_id": "seat-01"})
    assert challenge.status_code == 200
    return answer("seat-01", key, bytes.fromhex(challenge.json()["nonce"]), files)


def assert_refused(response, reason):
    assert response.status_code == 403
    assert reason in response.json()["detail"]
    assert "paper" not in response.json()


def test_unmodified_terminal_gets_the_paper(hub, files):
    response = hub.post("/terminal/paper", json=signed_answer(hub, files))
    assert response.status_code == 200
    assert response.json() == {"paper": "the paper"}


def test_one_changed_byte_is_refused(hub, files):
    client = files / "client.py"
    content = bytearray(client.read_bytes())
    content[10] ^= 1
    client.write_bytes(content)
    assert_refused(hub.post("/terminal/paper", json=signed_answer(hub, files)), "approved manifest")


def test_added_file_is_refused(hub, files):
    (files / "remote_access.py").write_text("")
    assert_refused(hub.post("/terminal/paper", json=signed_answer(hub, files)), "approved manifest")


def test_replayed_answer_is_refused(hub, files):
    recorded = signed_answer(hub, files)
    assert hub.post("/terminal/paper", json=recorded).status_code == 200
    assert_refused(hub.post("/terminal/paper", json=recorded), "unknown, used or expired")
    signed_answer(hub, files)  # a new challenge is outstanding, but the old answer still fails
    assert_refused(hub.post("/terminal/paper", json=recorded), "unknown, used or expired")


def test_unknown_key_is_refused(hub, files):
    forged = signed_answer(hub, files, Ed25519PrivateKey.generate())
    assert_refused(hub.post("/terminal/paper", json=forged), "invalid terminal signature")


def test_unregistered_terminal_is_refused(hub, files):
    assert_refused(hub.post("/terminal/challenge", json={"terminal_id": "seat-99"}), "not registered")
    body = signed_answer(hub, files) | {"terminal_id": "seat-99"}
    assert_refused(hub.post("/terminal/paper", json=body), "not registered")


def test_malformed_answer_is_rejected(hub, files):
    body = signed_answer(hub, files) | {"signature": "zz"}
    assert hub.post("/terminal/paper", json=body).status_code == 422


def test_no_paper_before_setup_or_release(hub, files):
    app.state.paper = None
    assert hub.post("/terminal/paper", json=signed_answer(hub, files)).status_code == 503
    app.state.terminal_gate = None
    assert hub.post("/terminal/challenge", json={"terminal_id": "seat-01"}).status_code == 503


def test_expired_challenge_is_refused(files):
    now = [0.0]
    manifest = approve_terminal(files, BOARD_KEY)
    gate = TerminalGate(BOARD_KEY.public_key(), manifest, TERMINALS, clock=lambda: now[0])
    body = answer("seat-01", TERMINAL_KEY, gate.challenge("seat-01"), files)
    now[0] = CHALLENGE_SECONDS
    with pytest.raises(ValueError, match="expired"):
        gate.check("seat-01", *(bytes.fromhex(body[k]) for k in ("nonce", "measurement", "signature")))


def test_manifest_needs_the_board_signature(files):
    manifest = approve_terminal(files, BOARD_KEY)
    manifest["files"]["client.py"] = "00" * 32
    with pytest.raises(ValueError, match="board signature"):
        TerminalGate(BOARD_KEY.public_key(), manifest, TERMINALS)
