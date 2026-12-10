"""Build TPM quotes in software for tests of the hub and board."""

from hashlib import sha256
from struct import pack

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from ghostpaper.hub.quotes import ATTEST_QUOTE, MAGIC, PCR_SELECTION, SHA256

TPM_KEY = ec.generate_private_key(ec.SECP256R1())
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
