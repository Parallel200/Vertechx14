"""Commit to exam paper assignments and prove individual entries."""

import json
import os
import secrets
from collections.abc import Sequence
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from .canonical import canonical_json
from .merkle import inclusion_proof, leaf_hash, merkle_root, verify_inclusion

if TYPE_CHECKING:
    from .translog import TransparencyLog


def paper_hash(paper: dict) -> bytes:
    return sha256(canonical_json(paper)).digest()


def assignment_entry(centre_id: str, paper_hash: bytes, version: int, salt: bytes) -> bytes:
    label = centre_id.encode("utf-8")
    if len(label) > 0xFFFF:
        raise ValueError("centre_id must fit in 65535 UTF-8 bytes")
    if not isinstance(paper_hash, bytes) or len(paper_hash) != 32:
        raise ValueError("paper hash must be 32 bytes")
    if type(version) is not int or not 0 <= version <= 0xFFFFFFFF:
        raise ValueError("version must be an unsigned 32-bit integer")
    if not isinstance(salt, bytes) or len(salt) != 32:
        raise ValueError("salt must be 32 bytes")
    return len(label).to_bytes(2, "big") + label + paper_hash + version.to_bytes(4, "big") + salt


@dataclass(frozen=True)
class Commitment:
    """An assignment tree head and its private leaf data, in tree order."""

    root: bytes
    size: int
    labels: tuple[str, ...]
    leaves: tuple[tuple[str, bytes, int, bytes], ...] = field(repr=False)

    def _entries(self) -> list[bytes]:
        return [
            assignment_entry(label, digest, version, salt)
            for label, (_, digest, version, salt) in zip(self.labels, self.leaves, strict=True)
        ]


def commit(
    assignments: Sequence[dict],
    papers: Sequence[dict],
    salts: Sequence[bytes] | None = None,
    *,
    translog: "TransparencyLog | None" = None,
) -> Commitment:
    """Build a commitment with optional salts supplied in leaf order."""
    papers_by_id = {paper["paper_id"]: paper for paper in papers}
    if len(papers_by_id) != len(papers):
        raise ValueError("duplicate paper_id")
    hashes = {paper_id: paper_hash(paper) for paper_id, paper in papers_by_id.items()}

    rows = []
    labels = set()
    for assignment in sorted(assignments, key=lambda row: row["centre_id"]):
        label = assignment["centre_id"]
        paper_id = assignment["paper_id"]
        if label in labels:
            raise ValueError(f"duplicate centre_id: {label!r}")
        if paper_id not in papers_by_id:
            raise ValueError(f"unknown paper_id: {paper_id!r}")
        labels.add(label)
        rows.append((label, paper_id, assignment["version"]))

    for paper_id, paper in sorted(papers_by_id.items()):
        if paper["kind"] == "contingency":
            label = f"contingency-{paper_id}"
            if label in labels:
                raise ValueError(f"centre_id conflicts with contingency label: {label!r}")
            rows.append((label, paper_id, 1))

    if salts is None:
        salts = [secrets.token_bytes(32) for _ in rows]
    if len(salts) != len(rows):
        raise ValueError("expected one salt per leaf")

    entries = []
    leaves = []
    for (label, paper_id, version), salt in zip(rows, salts, strict=True):
        digest = hashes[paper_id]
        entries.append(assignment_entry(label, digest, version, salt))
        leaves.append((paper_id, digest, version, salt))
    commitment = Commitment(merkle_root(entries), len(rows), tuple(row[0] for row in rows), tuple(leaves))
    if translog is not None:
        translog.append("assignment_root", to_public(commitment))
    return commitment


def prove(commitment: Commitment, label: str) -> tuple[int, list[bytes]]:
    index = commitment.labels.index(label)
    return index, inclusion_proof(commitment._entries(), index)


def verify_assignment(
    root: bytes,
    tree_size: int,
    label: str,
    paper: dict,
    version: int,
    salt: bytes,
    index: int,
    proof: Sequence[bytes],
) -> bool:
    try:
        entry = assignment_entry(label, paper_hash(paper), version, salt)
    except (AttributeError, TypeError, ValueError):
        return False
    return verify_inclusion(leaf_hash(entry), index, tree_size, proof, root)


def to_public(commitment: Commitment) -> dict[str, str | int]:
    return {"root": commitment.root.hex(), "size": commitment.size}


def save_commitment(commitment: Commitment, path: str | Path) -> None:
    """Write PRIVATE JSON. Secret salts prevent brute-forcing assignments from the public root."""
    data = to_public(commitment) | {
        "labels": commitment.labels,
        "leaves": [
            {"paper_id": paper_id, "paper_hash": digest.hex(), "version": version, "salt": salt.hex()}
            for paper_id, digest, version, salt in commitment.leaves
        ],
    }
    payload = canonical_json(data) + b"\n"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as private_file:
        private_file.write(payload)


def load_commitment(path: str | Path) -> Commitment:
    """Load the PRIVATE JSON containing the salts required to prove assignments."""
    data = json.loads(Path(path).read_bytes())
    commitment = Commitment(
        bytes.fromhex(data["root"]),
        data["size"],
        tuple(data["labels"]),
        tuple(
            (
                leaf["paper_id"],
                bytes.fromhex(leaf["paper_hash"]),
                leaf["version"],
                bytes.fromhex(leaf["salt"]),
            )
            for leaf in data["leaves"]
        ),
    )
    if (
        commitment.size != len(commitment.labels)
        or len(set(commitment.labels)) != commitment.size
        or commitment.root != merkle_root(commitment._entries())
    ):
        raise ValueError("private commitment data does not match the tree head")
    return commitment
