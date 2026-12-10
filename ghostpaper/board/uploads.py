"""Verify answer uploads against the registered hub's signed close record."""

from collections.abc import Collection, Mapping
from dataclasses import asdict, dataclass
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from ghostpaper.board.accepted import AcceptedRecords
from ghostpaper.integrity.audit import AuditLog
from ghostpaper.integrity.close_record import CloseRecord, parse_record, sheet_leaf, verify_record
from ghostpaper.integrity.merkle import merkle_root
from ghostpaper.integrity.sheets import CandidateError, decode_sheet, verify_sheet_signature
from ghostpaper.integrity.translog import TransparencyLog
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


def log_upload(
    audit: AuditLog | None,
    translog: TransparencyLog | None,
    result: UploadResult,
    record: bytes | None,
    *,
    public_reason: str | None = None,
) -> None:
    """Log a check. `public_reason` replaces a reason that names a candidate in the public log."""
    audit_upload(audit, result, record)
    if translog is not None:
        translog.append(
            "upload_accepted" if result.accepted else "upload_rejected",
            {
                "centre": result.centre_id,
                "count": result.count,
                "root": result.root,
                "record_sha256": sha256(record).hexdigest() if isinstance(record, bytes) else None,
                "reason": public_reason or result.reason,
            },
        )


def centre_label(centre: int) -> str:
    return f"C{centre:03d}"


def _check_upload(
    data: bytes,
    record: CloseRecord,
    entries: list[dict],
    hub_keys: Mapping[str, Ed25519PublicKey],
    exam: str,
    slots: Collection[int],
    *,
    terminal_keys: Mapping[str, Ed25519PublicKey] | None = None,
) -> None:
    if record.centre == 0:
        raise ValueError("close record centre number must be in 1..65535")
    centre_id = centre_label(record.centre)
    hub_key = hub_keys.get(centre_id)
    if hub_key is None:
        raise ValueError(f"unregistered centre {centre_id}")
    verify_record(data, hub_key)
    if record.exam_tag != exam_tag(exam):
        raise ValueError("close record exam does not match")
    if record.slot not in slots:
        raise ValueError("close record slot does not match")
    if not terminal_keys:
        raise ValueError("no terminal keys are registered, so answer signatures cannot be checked")
    if not isinstance(entries, list):
        raise ValueError("sheets must be a list")
    sheets = {}
    for entry in entries:
        sheet_bytes, sheet = decode_sheet(entry)
        candidate_id = sheet["candidate_id"]
        if candidate_id in sheets:
            raise ValueError("duplicate candidate_id in uploaded sheets")
        if sheet["centre"] != record.centre:
            raise ValueError("uploaded sheet centre does not match the close record")
        terminal_key = terminal_keys.get(candidate_id)
        if terminal_key is None:
            raise CandidateError("unknown candidate", f"unknown candidate {candidate_id}")
        verify_sheet_signature(candidate_id, sheet_bytes, entry["signature"], terminal_key)
        sheets[candidate_id] = sheet_bytes
    if len(sheets) != record.count:
        raise ValueError("uploaded sheet count does not match the close record")
    leaves = [sheet_leaf(exam, record.slot, record.centre, *item) for item in sorted(sheets.items())]
    if merkle_root(leaves) != record.root:
        raise ValueError("Merkle root mismatch: uploaded answers differ from the hub's signed close record")


def verify_upload(
    record: bytes,
    sheets: list[dict],
    hub_keys: Mapping[str, Ed25519PublicKey],
    *,
    exam: str,
    slots: Collection[int],
    audit: AuditLog | None,
    terminal_keys: Mapping[str, Ed25519PublicKey] | None = None,
    accepted: AcceptedRecords | None = None,
    translog: TransparencyLog | None = None,
) -> UploadResult:
    parsed = public_reason = None
    try:
        parsed = parse_record(record)
        _check_upload(record, parsed, sheets, hub_keys, exam, slots, terminal_keys=terminal_keys)
        if accepted is not None:
            accepted.keep(parsed, record)
    except ValueError as exc:
        passed, reason = False, str(exc)
        if isinstance(exc, CandidateError):
            public_reason = exc.public
    else:
        passed, reason = True, "upload matches the hub's signed close record"

    if parsed is None:
        result = UploadResult(passed, reason)
    else:
        result = UploadResult(passed, reason, centre_label(parsed.centre), parsed.count, parsed.root.hex())
    log_upload(audit, translog, result, record, public_reason=public_reason)
    return result
