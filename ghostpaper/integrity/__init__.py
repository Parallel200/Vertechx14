"""Merkle trees, assignment commitment, transparency log and upload checks."""

from importlib import import_module

from .canonical import canonical_json
from .commitment import (
    Commitment,
    assignment_entry,
    commit,
    load_commitment,
    paper_hash,
    prove,
    save_commitment,
    to_public,
    verify_assignment,
)
from .merkle import (
    consistency_proof,
    consistency_proof_from_leaf_hashes,
    inclusion_proof,
    inclusion_proof_from_leaf_hashes,
    leaf_hash,
    merkle_root,
    node_hash,
    root_from_leaf_hashes,
    verify_consistency,
    verify_inclusion,
)

_TRANSLOG_EXPORTS = {
    "EVENT_TYPES",
    "Checkpoint",
    "CheckpointPolicy",
    "Readiness",
    "TransparencyLog",
    "TrusteeRoster",
    "Witness",
    "checkpoint_message",
    "readiness",
    "sign_checkpoint",
    "validate_roster",
    "verify_checkpoint",
    "verify_inclusion_in_checkpoint",
    "verify_log_against_checkpoint",
}

__all__ = [
    *sorted(_TRANSLOG_EXPORTS),
    "Commitment",
    "assignment_entry",
    "canonical_json",
    "commit",
    "consistency_proof",
    "consistency_proof_from_leaf_hashes",
    "inclusion_proof",
    "inclusion_proof_from_leaf_hashes",
    "leaf_hash",
    "load_commitment",
    "merkle_root",
    "node_hash",
    "paper_hash",
    "prove",
    "root_from_leaf_hashes",
    "save_commitment",
    "to_public",
    "verify_assignment",
    "verify_consistency",
    "verify_inclusion",
]


def __getattr__(name: str):
    # Keep the module unloaded until requested so python -m can run it directly.
    if name in _TRANSLOG_EXPORTS:
        return getattr(import_module(".translog", __name__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
