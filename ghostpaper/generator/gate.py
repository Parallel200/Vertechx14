"""Validate paper structure, candidate shuffles, overlap, and score spread."""

from __future__ import annotations

from collections import Counter, defaultdict
from itertools import combinations

from ghostpaper.bank import Bank
from ghostpaper.profile import Profile, load_profile

from .generator import ABILITIES, p_correct, shuffle_for_candidate


def _shuffle_matches(paper: dict, bank: Bank, seed: int) -> bool:
    candidate_id = f"check-{seed}"
    copy, key = shuffle_for_candidate(paper, bank, candidate_id, 1, seed)
    for record in (copy, key):
        if (record["candidate_id"], record["paper_id"], record["version"]) != (
            candidate_id,
            paper["paper_id"],
            1,
        ):
            return False
    items, qids, permutations, answers = (
        copy["items"],
        key["qids"],
        key["option_permutations"],
        key["answers"],
    )
    if (
        sorted(qids) != sorted(paper["qids"])
        or [item["qid"] for item in items] != qids
        or len(permutations) != len(qids)
        or len(answers) != len(qids)
    ):
        return False
    for item, permutation, answer in zip(items, permutations, answers, strict=True):
        q = bank.get(item["qid"])
        if (
            sorted(permutation) != list(range(len(q.options)))
            or item["options"] != [q.options[i] for i in permutation]
            or item["text"] != q.text
            or answer not in tuple("ABCD")
            or permutation["ABCD".index(answer)] != q.answer
        ):
            return False
    return True


def check(papers, bank: Bank, profile: Profile | None = None, b_true: dict[str, float] | None = None) -> dict:
    """Run the fairness gate and return its measurements and failure messages."""
    profile = profile if profile is not None else load_profile()
    rules = profile.paper
    questions = {q.qid: q for q in bank.questions}
    difficulties = b_true if b_true is not None else {}
    scores_by_qid = {
        qid: tuple(rules.marks_each * p_correct(a, difficulties.get(qid, q.b)) for a in ABILITIES)
        for qid, q in questions.items()
    }
    failures = []
    main_index = defaultdict(list)
    contingency_seen = set()
    n_main = n_contingency = 0
    scores = []
    expected_topics = {t: rules.per_topic for t in range(profile.bank.topics)}
    for i, paper in enumerate(papers):
        paper_id, kind, qids = paper["paper_id"], paper["kind"], paper["qids"]
        unique = set(qids)
        unknown = sorted(unique - questions.keys())
        if unknown:
            failures.append(f"{paper_id}: unknown qids {unknown}")
        known = [questions[qid] for qid in qids if qid in questions]
        if len(qids) != rules.questions or len(unique) != rules.questions:
            failures.append(f"{paper_id}: expected {rules.questions} distinct questions")
        topics = Counter(q.topic for q in known)
        if topics != expected_topics:
            failures.append(f"{paper_id}: wrong topic counts {dict(topics)}")
        if max(Counter(q.setter for q in known).values(), default=0) > rules.max_per_setter:
            failures.append(f"{paper_id}: setter cap exceeded (cap {rules.max_per_setter})")
        if kind == "main":
            n_main += 1
            if any(q.reserve for q in known):
                failures.append(f"{paper_id}: main paper uses reserve-pool questions")
            for qid in unique:
                main_index[qid].append(i)
        elif kind == "contingency":
            n_contingency += 1
            if any(not q.reserve for q in known):
                failures.append(f"{paper_id}: contingency paper uses main-pool questions")
            if contingency_seen & unique:
                failures.append(f"{paper_id}: contingency papers are not disjoint")
            contingency_seen.update(unique)
        else:
            failures.append(f"{paper_id}: unknown paper kind {kind!r}")
        if not unknown:
            if not _shuffle_matches(paper, bank, i):
                failures.append(f"{paper_id}: shuffled copy disagrees with its answer key")
            scores.append(tuple(sum(scores_by_qid[qid][k] for qid in qids) for k in range(len(ABILITIES))))

    spread = {}
    for ability, column in zip(
        ABILITIES, zip(*scores, strict=True) if scores else [()] * len(ABILITIES), strict=True
    ):
        difference = max(column, default=0) - min(column, default=0)
        label = f"{ability:+.0f}" if ability else "0"
        spread[f"ability_{label}"] = round(difference, 4)
        if difference > rules.max_score_spread:
            failures.append(
                f"score spread {difference:.4f} marks at ability {label} exceeds {rules.max_score_spread}"
            )

    overlaps = Counter(pair for indices in main_index.values() for pair in combinations(indices, 2))
    overlap_max = max(overlaps.values(), default=0)
    pairs = n_main * (n_main - 1) // 2
    if overlap_max > rules.max_pairwise_overlap:
        failures.append(
            f"main paper overlap exceeds cap: two papers share {overlap_max} "
            f"questions (cap {rules.max_pairwise_overlap})"
        )
    return {
        "passed": not failures,
        "n_main": n_main,
        "n_contingency": n_contingency,
        "spread_marks": spread,
        "spread_limit": rules.max_score_spread,
        "overlap_mean": round(sum(overlaps.values()) / pairs, 2) if pairs else 0,
        "overlap_max": overlap_max,
        "overlap_cap": rules.max_pairwise_overlap,
        "failures": failures[:20],
        "n_failures": len(failures),
    }
