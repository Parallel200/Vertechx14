"""Run one centre's boot-checked exam with software quotes and the board upload route."""

import json
import os
import sys
from base64 import b64decode, b64encode
from copy import deepcopy
from datetime import UTC, datetime
from shutil import copytree

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi.testclient import TestClient
from starlette.datastructures import State
from test_centre_hub import release
from tpm_quotes import APPROVED, MODIFIED, TPM_KEY, make_quote, sign

from ghostpaper.board.__main__ import use_exam
from ghostpaper.board.app import app as board_app
from ghostpaper.board.limits import UploadLimiter
from ghostpaper.exam_folder import load_board, load_centre
from ghostpaper.hub.app import app as hub_app
from ghostpaper.hub.centre import Centre
from ghostpaper.setup import main, setup, setup_boot
from ghostpaper.terminal.exam import create_app
from ghostpaper.terminal.tpm import quoted_data, terminal_id

SEAT, OTHER_SEAT, OTHER_CENTRE = "C001-001", "C001-002", "C002-001"


def der(key):
    return key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    folder = tmp_path_factory.mktemp("boot-exam") / "exam"
    pins = setup(folder, centres=2, candidates=2, starts_at=datetime(2026, 1, 1, tzinfo=UTC))
    return folder, pins["C001"]


@pytest.fixture
def exam(prepared, tmp_path):
    folder, pins = prepared
    keys = tmp_path / "tpm"
    keys.mkdir()
    (keys / f"{SEAT}.der").write_bytes(der(TPM_KEY))
    return copytree(folder, tmp_path / "exam"), pins, keys


@pytest.fixture(autouse=True)
def isolate_apps(monkeypatch):
    for app in (hub_app, board_app):
        monkeypatch.setattr(app, "state", State(dict(app.state._state)))
    board_app.state.upload_limiter = UploadLimiter()


def test_setup_boot_command_distributes_only_each_centres_keys(exam, monkeypatch):
    folder, _, keys = exam
    (keys / f"{OTHER_CENTRE}.der").write_bytes(der(ec.generate_private_key(ec.SECP256R1())))
    assert load_board(folder).boot is None
    centre = folder / "centres" / "C001"
    assert load_centre(centre).boot is None
    with pytest.raises(ValueError, match="no boot data"):
        Centre(centre, hub_app, check="boot")
    monkeypatch.setattr(
        sys, "argv", ["setup", "boot", str(folder), "--pcr-digest", APPROVED.hex(), "--tpm-keys", str(keys)]
    )
    old_umask = os.umask(0o077)
    try:
        assert main() == 0
    finally:
        os.umask(old_umask)
    board = load_board(folder).boot
    assert board.digest == APPROVED
    assert board.terminals.keys() == {SEAT, OTHER_CENTRE}
    for label, seat in (("C001", SEAT), ("C002", OTHER_CENTRE)):
        path = folder / "centres" / label
        assert load_centre(path).boot.terminals.keys() == {seat}
        assert (path / "boot" / "approval.json").read_bytes() == (
            folder / "board" / "boot" / "approval.json"
        ).read_bytes()
        assert (path / "boot" / "tpm" / f"{seat}.der").read_bytes() == (keys / f"{seat}.der").read_bytes()


@pytest.mark.parametrize(
    ("digest", "name", "data", "reason"),
    [
        ("1f" * 31, OTHER_SEAT, b"", "64 hex digits"),
        ("z" * 64, OTHER_SEAT, b"", "64 hex digits"),
        (APPROVED.hex(), OTHER_SEAT, b"bad key", "DER P-256"),
        (APPROVED.hex(), OTHER_SEAT, der(ec.generate_private_key(ec.SECP384R1())), "DER P-256"),
        (APPROVED.hex(), "C001-999", der(ec.generate_private_key(ec.SECP256R1())), "unknown candidate"),
        (APPROVED.hex(), OTHER_CENTRE, der(TPM_KEY), "duplicate TPM key"),
    ],
)
def test_boot_setup_rejects_invalid_enrollment(exam, digest, name, data, reason):
    folder, _, keys = exam
    (keys / f"{name}.der").write_bytes(data)
    with pytest.raises(ValueError, match=reason):
        setup_boot(folder, digest, keys)
    assert not list(folder.glob("**/boot"))


def test_boot_centre_submits_and_board_rechecks_each_quote(exam):
    folder, pins, keys = exam
    other_tpm = ec.generate_private_key(ec.SECP256R1())  # a real TPM, but not the one registered for SEAT
    setup_boot(folder, APPROVED.hex(), keys)
    use_exam(load_board(folder))
    path = folder / "centres" / "C001"
    message, _ = release(folder)
    hub, board = TestClient(hub_app), TestClient(board_app)
    identity = terminal_id(der(TPM_KEY))

    def send(_, path, body):
        reply = hub.post(path, json=body)
        return reply.status_code, reply.json()

    # Submit through the default file gate, then switch this session to the boot gate.
    centre = Centre(path, hub_app)
    centre.unlock(message, pins)
    centre.start()
    file_key = Ed25519PrivateKey.from_private_bytes(
        (folder / "terminals" / "C001" / f"{OTHER_SEAT}.key").read_bytes()
    )
    file_terminal = TestClient(create_app(OTHER_SEAT, file_key, "hub", send=send))
    assert file_terminal.post("/submit", json={"answers": {}}).status_code == 200

    centre = Centre(path, hub_app, check="boot")
    centre.unlock(message, pins)
    centre.start()
    assert hub.post("/terminal/challenge", json={"terminal_id": SEAT}).status_code == 403

    def terminal(key, digest=APPROVED):
        def prove(nonce):
            signing_key = key.public_key().public_bytes_raw()
            quote = make_quote(quoted_data(nonce, signing_key), digest)
            return {
                "terminal_id": identity,
                "nonce": nonce.hex(),
                "measurement": quote.hex(),
                "signature": sign(quote).hex(),
                "signing_key": signing_key.hex(),
            }

        return TestClient(create_app(identity, key, "hub", send=send, prove=prove))

    sheet_key = Ed25519PrivateKey.generate()
    changed = terminal(sheet_key, MODIFIED).get("/")
    assert changed.status_code == 403
    assert changed.json()["detail"] == "terminal did not boot the approved image"
    with centre.folder.translog.open() as log:
        assert any(json.loads(line)["data"].get("check") == "boot" for line in log)

    approved = terminal(sheet_key)
    assert approved.get("/").status_code == 200
    assert approved.post("/submit", json={"answers": {}}).status_code == 200

    # A later successful boot must leave the original proof available even after a hub restart.
    later_key = Ed25519PrivateKey.generate()
    assert terminal(later_key).get("/").status_code == 200
    centre = Centre(centre.folder.path, hub_app, check="boot")
    centre.unlock(message, pins)
    centre.start()
    assert approved.post("/submit", json={"answers": {}}).status_code == 200
    centre.close()
    upload = json.loads(centre.upload.read_text())
    entry, file_entry = upload["sheets"]
    assert file_entry["candidate_id"] == OTHER_SEAT
    assert "boot" not in file_entry
    evidence = entry["boot"]
    assert entry["candidate_id"] == SEAT
    assert evidence["terminal_id"] == identity
    assert evidence["signing_key"] == sheet_key.public_key().public_bytes_raw().hex()

    def reject(forged, reason):
        response = board.post("/uploads", json=forged)
        assert response.status_code == 422
        assert reason in response.json()["reason"]

    def with_quote(digest, key):
        forged = deepcopy(upload)
        proof = forged["sheets"][0]["boot"]
        data = quoted_data(bytes.fromhex(proof["nonce"]), bytes.fromhex(proof["signing_key"]))
        quote = make_quote(data, digest)
        proof.update(quote=quote.hex(), signature=sign(quote, key).hex())
        return forged

    reject(with_quote(MODIFIED, TPM_KEY), "terminal did not boot the approved image")
    reject(with_quote(APPROVED, other_tpm), "boot quote does not verify")

    forged = deepcopy(upload)
    forged_entry = forged["sheets"][0]
    forged_entry["signature"] = b64encode(later_key.sign(b64decode(entry["sheet"]))).decode()
    reject(forged, "invalid terminal signature")
    forged_entry["boot"]["signing_key"] = later_key.public_key().public_bytes_raw().hex()
    reject(forged, "boot quote does not verify")
    del forged_entry["boot"]
    reject(forged, "boot evidence missing")

    # Downgrade: a boot seat's sheet signed with its file-check key and no boot evidence.
    seat_file_key = Ed25519PrivateKey.from_private_bytes(
        (folder / "terminals" / "C001" / f"{SEAT}.key").read_bytes()
    )
    downgraded = deepcopy(upload)
    downgraded_entry = downgraded["sheets"][0]
    del downgraded_entry["boot"]
    downgraded_entry["signature"] = b64encode(seat_file_key.sign(b64decode(entry["sheet"]))).decode()
    reject(downgraded, "boot evidence missing")

    response = board.post("/uploads", json=upload)
    assert response.status_code == 200, response.json()
    assert response.json()["accepted"] is True
