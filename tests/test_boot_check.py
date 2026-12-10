import json
from hashlib import sha256
from pathlib import Path
from struct import pack

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import load_der_public_key
from fastapi.testclient import TestClient

from ghostpaper.hub.app import app
from ghostpaper.hub.quotes import ATTEST_QUOTE, MAGIC, PCR_SELECTION, SHA256, verify_quote
from ghostpaper.hub.terminals import BootGate
from ghostpaper.sealing.keys import generate_board_key
from ghostpaper.sealing.terminals import approve_boot

BOARD_KEY, TPM_KEY = generate_board_key(), ec.generate_private_key(ec.SECP256R1())
APPROVED, MODIFIED = sha256(b"approved boot").digest(), sha256(b"modified boot").digest()
NONCE = bytes(range(32))


def sized(data):
    return pack(">H", len(data)) + data


def make_quote(nonce=NONCE, digest=APPROVED, *, magic=MAGIC, kind=ATTEST_QUOTE, selection=PCR_SELECTION):
    pcrs = pack(">IHB", 1, SHA256, len(selection)) + selection
    return (
        pack(">IH", magic, kind)
        + sized(b"\x00\x0b" + bytes(32))
        + sized(nonce)
        + bytes(25)
        + pcrs
        + sized(digest)
    )


def sign(quote, key=TPM_KEY):
    return key.sign(quote, ec.ECDSA(hashes.SHA256()))


def verify(quote, key=TPM_KEY):
    return verify_quote(TPM_KEY.public_key(), NONCE, quote, sign(quote, key))


@pytest.fixture
def hub():
    approval = approve_boot(APPROVED, BOARD_KEY)
    app.state.terminal_gate = BootGate(BOARD_KEY.public_key(), approval, {"seat-01": TPM_KEY.public_key()})
    app.state.paper = "the paper"
    yield TestClient(app)
    app.state.terminal_gate = app.state.paper = None


def answer(hub, digest=APPROVED, key=TPM_KEY):
    nonce = hub.post("/terminal/challenge", json={"terminal_id": "seat-01"}).json()["nonce"]
    quote = make_quote(bytes.fromhex(nonce), digest)
    body = {"terminal_id": "seat-01", "nonce": nonce, "measurement": quote.hex()}
    return body | {"signature": sign(quote, key).hex()}


def test_approved_boot_gets_the_paper(hub):
    response = hub.post("/terminal/paper", json=answer(hub))
    assert response.status_code == 200
    assert response.json() == {"paper": "the paper"}


def test_modified_boot_is_refused(hub):
    response = hub.post("/terminal/paper", json=answer(hub, MODIFIED))
    assert response.status_code == 403
    assert response.json() == {"detail": "terminal did not boot the approved image"}


def test_replayed_quote_is_refused(hub):
    recorded = answer(hub)
    assert hub.post("/terminal/paper", json=recorded).status_code == 200
    assert hub.post("/terminal/paper", json=recorded).status_code == 403
    fresh = answer(hub)
    old_quote = recorded | {"nonce": fresh["nonce"]}
    response = hub.post("/terminal/paper", json=old_quote)
    assert response.status_code == 403
    assert response.json() == {"detail": "quote does not answer this challenge"}


def test_other_tpm_is_refused(hub):
    other = ec.generate_private_key(ec.SECP256R1())
    response = hub.post("/terminal/paper", json=answer(hub, key=other))
    assert response.status_code == 403
    assert response.json() == {"detail": "invalid terminal signature"}


@pytest.mark.parametrize(
    ("quote", "reason"),
    [
        (make_quote(magic=0), "not a TPM quote"),
        (make_quote(kind=0x8017), "not a TPM quote"),
        (make_quote(selection=b"\x00\x08\x00"), "wrong boot measurements"),
        (make_quote(selection=b""), "wrong boot measurements"),
        (make_quote(digest=b"short"), "malformed"),
        (make_quote() + b"\x00", "malformed"),
    ],
)
def test_other_signed_structures_are_refused(quote, reason):
    with pytest.raises(ValueError, match=reason):
        verify(quote)


def test_every_truncated_quote_is_refused():
    quote = make_quote()
    assert verify(quote) == APPROVED
    for length in range(len(quote)):
        with pytest.raises(ValueError):
            verify(quote[:length])


def test_boot_approval_needs_the_board_signature():
    approval = approve_boot(APPROVED, BOARD_KEY) | {"pcr_digest": MODIFIED.hex()}
    with pytest.raises(ValueError, match="board signature"):
        BootGate(BOARD_KEY.public_key(), approval, {})


def test_quote_from_a_software_tpm():
    """Captured with ghostpaper.terminal.tpm against swtpm before any boot, so every PCR is zero."""
    recorded = json.loads((Path(__file__).parent / "fixtures" / "tpm_quote.json").read_text())
    key, nonce, quote, signature = (
        bytes.fromhex(recorded[field]) for field in ("public_key", "nonce", "quote", "signature")
    )
    assert verify_quote(load_der_public_key(key), nonce, quote, signature) == sha256(bytes(5 * 32)).digest()
