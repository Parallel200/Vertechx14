"""Match leaked answer letters to standard and exported shuffled keys."""

import json
import re
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass
from math import comb
from pathlib import Path

from ghostpaper.bank import Bank

KEY_ALPHA = 1e-6  # Maximum family-wise chance probability for a fit (exclusive).
KEY_MARGIN = 2  # Minimum lead in matching positions over the next key.
_LETTERS = "ABCD"
_KEY_ENTRY = re.compile(r"(?<![\w.-])Q?([1-9]\d*)(?:\s*[-:)]\s*|\s+)([A-D])(?!\w)", re.IGNORECASE)


@dataclass(frozen=True)
class KeyMatch:
    kind: str
    paper_id: str
    candidate_id: str | None = None


@dataclass(frozen=True)
class KeyLeakResult:
    status: str
    best: KeyMatch | None
    matches: int
    n: int
    next_best_k: int
    p_value: float
    wording: str


def parse_key_leak(text: str) -> dict[int, str]:
    """Read numbered answer letters, rejecting conflicting answers at one position."""
    answers: dict[int, str] = {}
    for match in _KEY_ENTRY.finditer(text):
        position, letter = int(match[1]), match[2].upper()
        if answers.setdefault(position, letter) != letter:
            raise ValueError(f"Conflicting answers for position {position}")
    return answers


def paper_key(paper: dict, bank: Bank) -> list[str]:
    """Return original answer letters in the paper's standard question order."""
    return [_LETTERS[bank.get(qid).answer] for qid in paper["qids"]]


def candidate_keys_from_hub_db(
    db_path: str | Path, bank: Bank, paper_id: str, version: int
) -> Iterator[dict]:
    """Export displayed keys from the persisted shuffle rows in a read-only connection."""
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        for candidate_id, qids_json, permutations_json in db.execute(
            "SELECT candidate_id, qids, option_permutations FROM shuffle ORDER BY candidate_id"
        ):
            qids = json.loads(qids_json)
            permutations = json.loads(permutations_json)
            answers = []
            for qid, permutation in zip(qids, permutations, strict=True):
                if sorted(permutation) != [0, 1, 2, 3]:
                    raise ValueError(f"Invalid option permutation for {qid}")
                answers.append(_LETTERS[permutation.index(bank.get(qid).answer)])
            yield {
                "candidate_id": candidate_id,
                "paper_id": paper_id,
                "version": version,
                "qids": qids,
                "option_permutations": permutations,
                "answers": answers,
            }


def match_key_leak(
    leak: str | dict[int, str], bank: Bank, papers: Iterable[dict], candidate_keys: Iterable[dict] = ()
) -> KeyLeakResult:
    """Compare every supplied key, correcting the exact chance tail for multiple trials."""
    entries = parse_key_leak(leak) if isinstance(leak, str) else leak
    n = len(entries)
    if not n:
        return KeyLeakResult("no reliable match", None, 0, 0, 0, 1.0, "no reliable match")

    def score(answers: list[str]) -> int:
        return sum(1 <= pos <= len(answers) and answers[pos - 1] == letter for pos, letter in entries.items())

    scores = [(score(paper_key(paper, bank)), KeyMatch("paper", paper["paper_id"])) for paper in papers]
    scores.extend(
        (score(key["answers"]), KeyMatch("candidate copy", key["paper_id"], key["candidate_id"]))
        for key in candidate_keys
    )
    if not scores:
        return KeyLeakResult("no reliable match", None, 0, n, 0, 1.0, "no reliable match")

    scores.sort(key=lambda row: -row[0])
    k, best = scores[0]
    next_best_k = scores[1][0] if len(scores) > 1 else 0
    # Under chance, each term is C(n, i) * 3**(n-i) / 4**n.
    numerator = sum(comb(n, i) * 3 ** (n - i) for i in range(k, n + 1))
    p_value = min(1.0, len(scores) * numerator / 4**n)
    if p_value >= KEY_ALPHA or k - next_best_k < KEY_MARGIN:
        return KeyLeakResult("no reliable match", best, k, n, next_best_k, p_value, "no reliable match")

    if best.kind == "paper":
        target = f"committed paper {best.paper_id}'s answer key"
    else:
        target = (
            f"the shuffled copy of committed paper {best.paper_id} "
            f"shown to one candidate ({best.candidate_id})"
        )
    return KeyLeakResult("fits", best, k, n, next_best_k, p_value, f"fits {target}: {k} of {n}")
