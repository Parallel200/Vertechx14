"""Hub close records shared with the board.

The 108-byte record contains a 44-byte body and a 64-byte Ed25519 signature.
Ed25519 signs the body prefixed with the context, which identifies the message
type and format version.
"""

import re
from dataclasses import dataclass
from struct import Struct

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from ghostpaper.release.shares import exam_tag

_BODY = Struct(">3sBHHI32s")
_CONTEXT = b"ghostpaper/close-record/v1\x00"
_SIGNATURE_SIZE = 64


class CloseRecordError(ValueError):
    """A close record could not be parsed or authenticated."""


def centre_number(centre_id: str) -> int:
    if not isinstance(centre_id, str) or not re.fullmatch(r"C[0-9]+", centre_id):
        raise ValueError("centre ID must be C followed by digits")
    digits = centre_id[1:].lstrip("0")
    if not digits or len(digits) > 5 or int(digits) > 65535:
        raise ValueError("centre number must be in 1..65535")
    return int(digits)


def centre_label(n: int) -> str:
    if type(n) is not int or not 1 <= n <= 65535:
        raise ValueError("centre number must be in 1..65535")
    return f"C{n:03d}"


@dataclass(frozen=True)
class CloseRecord:
    exam_tag: bytes
    slot: int
    centre: int
    count: int
    close_time: int
    root: bytes
    signature: bytes

    @property
    def body(self) -> bytes:
        return _BODY.pack(self.exam_tag, self.slot, self.centre, self.count, self.close_time, self.root)


def sign_close_record(
    hub_key: Ed25519PrivateKey,
    *,
    exam: str,
    slot: int,
    centre_id: str,
    count: int,
    close_time: int,
    root: bytes,
) -> bytes:
    for name, value, maximum in (
        ("slot", slot, 255),
        ("candidate count", count, 65535),
        ("close time", close_time, 4294967295),
    ):
        if type(value) is not int or not 0 <= value <= maximum:
            raise ValueError(f"{name} must be an integer in 0..{maximum}")
    if not isinstance(root, bytes) or len(root) != 32:
        raise ValueError("Merkle root must be 32 bytes")
    body = _BODY.pack(exam_tag(exam), slot, centre_number(centre_id), count, close_time, root)
    return body + hub_key.sign(_CONTEXT + body)


def parse_close_record(data: bytes) -> CloseRecord:
    if not isinstance(data, bytes) or len(data) != _BODY.size + _SIGNATURE_SIZE:
        raise CloseRecordError(f"close record must be exactly {_BODY.size + _SIGNATURE_SIZE} bytes")
    record = CloseRecord(*_BODY.unpack_from(data), data[_BODY.size :])
    if record.centre == 0:
        raise CloseRecordError("close record centre number must be in 1..65535")
    return record


def verify_close_record(data: bytes, hub_pub: Ed25519PublicKey) -> CloseRecord:
    record = parse_close_record(data)
    try:
        hub_pub.verify(record.signature, _CONTEXT + record.body)
    except InvalidSignature as exc:
        raise CloseRecordError("invalid close record signature") from exc
    return record
