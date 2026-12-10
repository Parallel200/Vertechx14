"""Estimate paper-combination posteriors and abstain on insufficient evidence."""

from dataclasses import dataclass, field
from itertools import combinations
from math import exp, fsum, log

from .matcher import _MATCHES, LeakMatcher, LeakReport

SHORTLIST = 10  # Papers ranked by distinct question coverage.
MAX_PAPERS = 3  # Maximum size of a proposed combination.
EPS = 0.05  # Chance a matched question came from uniform bank noise.
EXTRA_PAPER_PENALTY = 5.0  # Log-prior cost for each paper after the first.
CONFIRMED_WEIGHT = 1.0
REPHRASED_WEIGHT = 0.8
CONTRADICTION_FACTOR = 0.5
CONFIDENT = 0.9  # Minimum posterior probability.
MIN_MATCHED = 4  # Minimum distinct questions in the best combination.
MAX_UNEXPLAINED = 0.4  # Maximum share of leak positions left unexplained.


@dataclass(frozen=True)
class AttributionResult:
    status: str
    papers: tuple[str, ...]
    confidence: float
    reasons: list[str]
    alternatives: list[tuple[tuple[str, ...], float]]
    wording: str
    paper_hashes: dict[str, bytes] = field(default_factory=dict, repr=False)


def attribute(report: LeakReport) -> AttributionResult:
    """Score the shortlisted paper combinations using the report's evidence."""
    weights: dict[str, float] = {}
    positions = []
    for verdict in report.verdicts:
        if verdict.qid is None or verdict.verdict not in _MATCHES:
            continue
        weight = CONFIRMED_WEIGHT if verdict.verdict == "confirmed" else REPHRASED_WEIGHT
        if verdict.contradictions:
            weight *= CONTRADICTION_FACTOR
        weights[verdict.qid] = max(weight, weights.get(verdict.qid, 0.0))
        positions.append(verdict.qid)

    shortlist = [paper_id for paper_id, _ in report.ranking[:SHORTLIST] if report.paper_qids.get(paper_id)]
    scored = []
    if weights and report.bank_size > 0:
        noise = EPS / report.bank_size
        log_noise = log(noise)
        for size in range(1, MAX_PAPERS + 1):
            for combo in combinations(shortlist, size):
                union = frozenset().union(*(report.paper_qids[paper_id] for paper_id in combo))
                log_copy = log((1 - EPS) / len(union) + noise)
                likelihood = fsum(
                    weight * (log_copy if qid in union else log_noise) for qid, weight in weights.items()
                )
                scored.append((likelihood - EXTRA_PAPER_PENALTY * (size - 1), combo, union))
    if not scored:
        reasons = ["weak"]
        if report.total:
            reasons.append("unexplained")
        return AttributionResult(
            "no reliable match", (), 0.0, reasons, [], f"no reliable match ({', '.join(reasons)})"
        )

    scored.sort(key=lambda row: (-row[0], len(row[1]), row[1]))
    peak, best, union = scored[0]
    shifted = [exp(score - peak) for score, _, _ in scored]
    normalizer = fsum(shifted)
    alternatives = [(row[1], value / normalizer) for row, value in zip(scored[:3], shifted[:3], strict=True)]
    confidence = alternatives[0][1]
    matched = sum(qid in union for qid in positions)
    reasons = []
    if confidence < CONFIDENT:
        reasons.append("close")
    if len(union.intersection(weights)) < MIN_MATCHED:
        reasons.append("weak")
    if report.total and (report.total - matched) / report.total > MAX_UNEXPLAINED:
        reasons.append("unexplained")

    if reasons:
        details = reasons.copy()
        if "close" in reasons:
            rivals = " vs ".join(
                f"{' + '.join(combo)} {probability:.2f}" for combo, probability in alternatives[:2]
            )
            details[0] = f"close: {rivals}"
        return AttributionResult(
            "no reliable match",
            best,
            confidence,
            reasons,
            alternatives,
            f"no reliable match ({', '.join(details)})",
        )

    target = (
        f"committed paper {best[0]}" if len(best) == 1 else f"a mix of committed papers {' + '.join(best)}"
    )
    shown = f"{confidence:.2f}" if confidence < 0.995 else "> 0.99"  # never claim certainty
    wording = f"fits {target} (confidence {shown}; {matched} of {report.total} questions)"
    hashes = {paper_id: report.paper_hashes[paper_id] for paper_id in best if paper_id in report.paper_hashes}
    return AttributionResult("fits", best, confidence, reasons, alternatives, wording, hashes)


def attribute_leak(matcher: LeakMatcher, leak: str | list[str]) -> AttributionResult:
    """Match question text and attribute it in one call."""
    return attribute(matcher.match_leak(leak))
