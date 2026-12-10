"""Validation and Merkle commitments for final answer sheets."""

from ghostpaper.integrity.canonical import canonical_json
from ghostpaper.integrity.merkle import merkle_root


def validate_sheet(sheet: object) -> None:
    if not isinstance(sheet, dict):
        raise ValueError("sheet must be an object")
    for field, expected_type in (
        ("candidate_id", str),
        ("centre_id", str),
        ("paper_id", str),
        ("version", int),
        ("answers", list),
    ):
        if field not in sheet:
            raise ValueError(f"sheet is missing {field}")
        if type(sheet[field]) is not expected_type:
            raise ValueError(f"sheet {field} must be a {expected_type.__name__}")
    if any(answer is not None and answer not in ("A", "B", "C", "D") for answer in sheet["answers"]):
        raise ValueError("sheet answers must be A, B, C, D, or null")


def sheet_root(sheets: list[dict]) -> bytes:
    return merkle_root([canonical_json(sheet) for sheet in sorted(sheets, key=lambda s: s["candidate_id"])])
