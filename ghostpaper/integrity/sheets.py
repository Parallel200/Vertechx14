"""Validation of uploaded final answer sheets."""

import json
from base64 import b64decode

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

FIELDS = {
    "exam": str,
    "slot": int,
    "centre": int,
    "candidate_id": str,
    "paper_id": str,
    "version": int,
    "answers": dict,
}


class CandidateError(ValueError):
    """A refusal that names a candidate. `public` is the reason without the candidate's ID."""

    def __init__(self, public: str, detail: str) -> None:
        super().__init__(detail)
        self.public = public


def decode_sheet(entry: object) -> tuple[bytes, dict]:
    """Return one upload entry's signed bytes and their validated fields."""
    if not isinstance(entry, dict):
        raise ValueError("sheet must be an object")
    for name in ("candidate_id", "sheet", "signature"):
        if not isinstance(entry.get(name), str):
            raise ValueError(f"sheet entry {name} must be a string")
    try:
        data = b64decode(entry["sheet"], validate=True)
    except ValueError as exc:
        raise ValueError("sheet must be valid base64") from exc
    try:
        sheet = json.loads(data)
    except (ValueError, RecursionError) as exc:
        raise ValueError("sheet must be valid JSON") from exc
    if not isinstance(sheet, dict):
        raise ValueError("sheet must be an object")
    for name, expected_type in FIELDS.items():
        if name not in sheet:
            raise ValueError(f"sheet is missing {name}")
        if type(sheet[name]) is not expected_type:
            raise ValueError(f"sheet {name} must be a {expected_type.__name__}")
    if sheet["candidate_id"] != entry["candidate_id"]:
        raise ValueError("sheet candidate_id does not match its upload entry")
    if any(answer is not None and answer not in ("A", "B", "C", "D") for answer in sheet["answers"].values()):
        raise ValueError("sheet answers must be A, B, C, D, or null")
    return data, sheet


def verify_sheet_signature(
    candidate_id: str, sheet: bytes, signature: str, terminal_key: Ed25519PublicKey
) -> None:
    try:
        terminal_key.verify(b64decode(signature, validate=True), sheet)
    except (ValueError, InvalidSignature) as exc:
        raise CandidateError(
            "invalid terminal signature", f"invalid terminal signature for {candidate_id}"
        ) from exc
