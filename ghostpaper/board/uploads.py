"""Verify answer uploads against the registered hub's signed close record."""

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from ghostpaper.integrity.audit import AuditLog
from ghostpaper.integrity.close_record import (
    CloseRecord,
    centre_label,
    parse_close_record,
    verify_close_record,
)
from ghostpaper.integrity.sheets import sheet_root, validate_sheet
from ghostpaper.release.shares import exam_tag


@dataclass(frozen=True)
class UploadResult:
    accepted: bool
    reason: str
    centre_id: str | None = None
    count: int | None = None
    root: str | None = None


def audit_upload(audit: AuditLog | None, result: UploadResult, record: bytes | None) -> None:
    if audit is not None:
        digest = sha256(record).hexdigest() if isinstance(record, bytes) else None
        audit.append("upload_check", **asdict(result), record_sha256=digest)


def _check_upload(
    data: bytes,
    record: CloseRecord,
    sheets: list[dict],
    hub_keys: Mapping[str, Ed25519PublicKey],
    exam: str,
    slot: int,
) -> None:
    centre_id = centre_label(record.centre)
    hub_key = hub_keys.get(centre_id)
    if hub_key is None:
        raise ValueError(f"unregistered centre {centre_id}")
    verify_close_record(data, hub_key)
    if not isinstance(exam, str) or record.exam_tag != exam_tag(exam):
        raise ValueError("close record exam does not match")
    if type(slot) is not int or record.slot != slot:
        raise ValueError("close record slot does not match")
    if not isinstance(sheets, list):
        raise ValueError("sheets must be a list")
    for sheet in sheets:
        validate_sheet(sheet)
    if len({sheet["candidate_id"] for sheet in sheets}) != len(sheets):
        raise ValueError("duplicate candidate_id in uploaded sheets")
    if any(sheet["centre_id"] != centre_id for sheet in sheets):
        raise ValueError("uploaded sheet centre_id does not match the close record")
    if len(sheets) != record.count:
        raise ValueError("uploaded sheet count does not match the close record")
    try:
        uploaded_root = sheet_root(sheets)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("uploaded sheets must be encodable as canonical JSON") from exc
    if uploaded_root != record.root:
        raise ValueError("Merkle root mismatch: uploaded answers differ from the hub's signed close record")


def verify_upload(
    record: bytes,
    sheets: list[dict],
    hub_keys: Mapping[str, Ed25519PublicKey],
    *,
    exam: str,
    slot: int,
    audit: AuditLog | None,
) -> UploadResult:
    parsed = None
    try:
        parsed = parse_close_record(record)
        _check_upload(record, parsed, sheets, hub_keys, exam, slot)
    except ValueError as exc:
        accepted, reason = False, str(exc)
    else:
        accepted, reason = True, "upload matches the hub's signed close record"

    if parsed is None:
        result = UploadResult(accepted, reason)
    else:
        result = UploadResult(accepted, reason, centre_label(parsed.centre), parsed.count, parsed.root.hex())
    audit_upload(audit, result, record)
    return result
