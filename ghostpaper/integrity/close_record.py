"""The 108-byte signed record that fixes a centre's final answers at close."""

from dataclasses import dataclass
from hashlib import sha256
from struct import Struct

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from ghostpaper.release.shares import exam_tag

# Binds the hub key's signature to this message type and format version.
CONTEXT = b"ghostpaper/close-record/v1\x00"

# Exam tag, slot, centre, number of sheets, Merkle root, Unix time; then the signature.
BODY = Struct(">3sBHH32sI")
SIGNATURE_SIZE = 64
RECORD_SIZE = BODY.size + SIGNATURE_SIZE


@dataclass(frozen=True)
class CloseRecord:
    exam_tag: bytes
    slot: int
    centre: int
    count: int
    root: bytes
    closed_at: int


def sheet_leaf(exam: str, slot: int, centre: int, candidate_id: str, sheet: bytes) -> bytes:
    """Return the Merkle leaf data for one final sheet. The tree adds its own leaf prefix."""
    context = exam_tag(exam) + slot.to_bytes(1, "big") + centre.to_bytes(2, "big")
    return context + sha256(sheet).digest() + candidate_id.encode()


def sign_record(record: CloseRecord, hub_key: Ed25519PrivateKey) -> bytes:
    body = BODY.pack(record.exam_tag, record.slot, record.centre, record.count, record.root, record.closed_at)
    return body + hub_key.sign(CONTEXT + body)


def parse_record(data: bytes) -> CloseRecord:
    """Read the record's fields without checking the signature."""
    if len(data) != RECORD_SIZE:
        raise ValueError(f"close record must be {RECORD_SIZE} bytes")
    return CloseRecord(*BODY.unpack(data[: BODY.size]))


def verify_record(data: bytes, hub_pub: Ed25519PublicKey) -> CloseRecord:
    """Check the hub's signature and return the record's fields."""
    record = parse_record(data)
    try:
        hub_pub.verify(data[BODY.size :], CONTEXT + data[: BODY.size])
    except InvalidSignature as exc:
        raise ValueError("invalid close record signature") from exc
    return record
