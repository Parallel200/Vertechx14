"""Check a fitted paper against a publicly committed centre assignment."""

from dataclasses import dataclass

from ghostpaper.integrity.commitment import Commitment, paper_hash, prove, verify_assignment

from .confidence import AttributionResult, attribute
from .matcher import LeakReport


@dataclass(frozen=True)
class ClaimCheck:
    status: str
    wording: str


def make_claim_bundle(commitment: Commitment, centre_id: str, papers_by_id: dict[str, dict]) -> dict:
    """Build a proof bundle from private commitment data for one assignment."""
    index, proof = prove(commitment, centre_id)
    paper_id, _, version, salt = commitment.leaves[index]
    return {
        "label": centre_id,
        "paper": papers_by_id[paper_id],
        "version": version,
        "salt": salt.hex(),
        "index": index,
        "proof": [sibling.hex() for sibling in proof],
    }


def check_claim(
    result_or_report: AttributionResult | LeakReport,
    claimed_centre_id: str,
    commitment_public: dict,
    proof_bundle: dict,
) -> ClaimCheck:
    """Verify a proof against the public tree head before comparing paper identity."""
    try:
        paper = proof_bundle["paper"]
        paper_id = paper["paper_id"]
        siblings = proof_bundle["proof"]
        verified = (
            isinstance(paper_id, str)
            and isinstance(siblings, list)
            and proof_bundle["label"] == claimed_centre_id
            and verify_assignment(
                bytes.fromhex(commitment_public["root"]),
                commitment_public["size"],
                claimed_centre_id,
                paper,
                proof_bundle["version"],
                bytes.fromhex(proof_bundle["salt"]),
                proof_bundle["index"],
                [bytes.fromhex(sibling) for sibling in siblings],
            )
        )
    except (KeyError, TypeError, ValueError):
        verified = False
    if not verified:
        return ClaimCheck(
            "no reliable match",
            "no reliable match: claimed assignment does not verify against the committed root",
        )

    result = attribute(result_or_report) if isinstance(result_or_report, LeakReport) else result_or_report
    if (
        result.status != "fits"
        or result.papers != (paper_id,)
        or (result.paper_hashes and result.paper_hashes.get(paper_id) != paper_hash(paper))
    ):
        return ClaimCheck(
            "no reliable match",
            f"no reliable match: leak does not fit the committed paper of {claimed_centre_id}",
        )
    return ClaimCheck(
        "fits", f"fits committed paper {paper_id}, which the commitment assigns to {claimed_centre_id}"
    )
