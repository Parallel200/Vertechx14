"""Verify a TPM 2.0 quote (TPMS_ATTEST, TPM 2.0 Library Part 2, 10.12.12)."""

from hmac import compare_digest
from struct import error, unpack_from

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from ghostpaper.terminal.tpm import PCRS

# TPM_GENERATED_VALUE: a restricted TPM key refuses to sign outside data that starts with it.
MAGIC = 0xFF544347
ATTEST_QUOTE = 0x8018
SHA256 = 0x000B
CLOCK_AND_FIRMWARE = 17 + 8
PCR_SELECTION = sum(1 << pcr for pcr in PCRS).to_bytes(3, "little")


def _sized(data: bytes, offset: int) -> tuple[bytes, int]:
    """Read a TPM2B field: a 16-bit length followed by that many bytes."""
    start = offset + 2
    end = start + unpack_from(">H", data, offset)[0]
    if end > len(data):
        raise ValueError("malformed TPM quote")
    return data[start:end], end


def verify_quote(key: ec.EllipticCurvePublicKey, nonce: bytes, quote: bytes, signature: bytes) -> bytes:
    """Return the quoted digest over the selected PCRs, or raise ValueError."""
    try:
        key.verify(signature, quote, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature as exc:
        raise ValueError("invalid terminal signature") from exc
    try:
        if unpack_from(">IH", quote) != (MAGIC, ATTEST_QUOTE):
            raise ValueError("signed data is not a TPM quote")
        _signer, offset = _sized(quote, 6)
        extra_data, offset = _sized(quote, offset)
        offset += CLOCK_AND_FIRMWARE
        banks, algorithm, size = unpack_from(">IHB", quote, offset)
        offset += 7
        selection = quote[offset : offset + size]
        digest, end = _sized(quote, offset + size)
    except error as exc:
        raise ValueError("malformed TPM quote") from exc
    if not compare_digest(extra_data, nonce):
        raise ValueError("quote does not answer this challenge")
    if (banks, algorithm, selection) != (1, SHA256, PCR_SELECTION):
        raise ValueError("quote covers the wrong boot measurements")
    if len(digest) != 32 or end != len(quote):
        raise ValueError("malformed TPM quote")
    return digest
