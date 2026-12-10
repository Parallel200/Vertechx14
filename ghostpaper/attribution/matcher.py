"""Match leaked questions to the bank and score committed-paper coverage."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from heapq import nsmallest

from sklearn.feature_extraction.text import TfidfVectorizer

from ghostpaper.bank import Bank
from ghostpaper.integrity.commitment import paper_hash

from .facts import _split_options, compare_facts
from .normalise import normalise, numbers, split_leak

# Cosine similarity floors for matching facts, changed facts, uncertainty and style.
REPHRASED_SIM = 0.55
NEAR_SIM = 0.75
DOUBTFUL_SIM = 0.35
STYLE_SIM = 0.30
AMBIGUOUS_MARGIN = 0.02
MIXED_SHARE = 0.80
MIXED_MIN_EXTRA = 2

_MATCHES = {"confirmed", "rephrased"}


@dataclass
class QuestionVerdict:
    position: int
    text: str
    verdict: str
    qid: str | None
    similarity: float
    number_overlap: float
    candidates: list[tuple[str, float]]
    in_papers: bool
    reason: str
    contradictions: list[str] = field(default_factory=list)


@dataclass
class LeakReport:
    verdicts: list[QuestionVerdict]
    ranking: list[tuple[str, int]]
    total: int
    best: str | None
    best_count: int
    next_best_count: int
    mixed: bool
    summary: str
    bank_size: int = field(default=0, repr=False)
    paper_qids: dict[str, frozenset[str]] = field(default_factory=dict, repr=False)
    paper_hashes: dict[str, bytes] = field(default_factory=dict, repr=False)


class LeakMatcher:
    def __init__(self, bank: Bank, papers: list[dict]) -> None:
        self._bank = bank
        self._paper_qids = {paper["paper_id"]: frozenset(paper["qids"]) for paper in papers}
        self._paper_hashes = {paper["paper_id"]: paper_hash(paper) for paper in papers}
        self._qids = [question.qid for question in bank.questions]
        self._exact: dict[str, list[str]] = defaultdict(list)
        self._fact_rows: dict[tuple[str, ...], list[int]] = defaultdict(list)
        self._facts: dict[str, Counter[str]] = {}
        corpus = []
        for row, question in enumerate(bank.questions):
            text = normalise(question.text)
            corpus.append(text)
            self._exact[text].append(question.qid)
            facts = tuple(sorted(token for fact in question.facts for token in numbers(fact)))
            self._fact_rows[facts].append(row)
            self._facts[question.qid] = Counter(facts)

        self._vectorizer = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True)
        self._matrix = self._vectorizer.fit_transform(corpus) if any(corpus) else None

        self._paper_ids = {paper["paper_id"] for paper in papers}
        self._qid_papers: dict[str, set[str]] = defaultdict(set)
        for paper in papers:
            for qid in paper["qids"]:
                self._qid_papers[qid].add(paper["paper_id"])

    def match_question(self, text: str, position: int = 1) -> QuestionVerdict:
        """Classify a question, using fact equality to choose between similar templates."""
        stem, _ = _split_options(text)
        cleaned = normalise(stem)
        leaked_numbers = numbers(stem)
        leaked_facts = Counter(leaked_numbers)

        def overlap(qid: str) -> float:
            facts = self._facts[qid]
            total = (facts | leaked_facts).total()
            return (facts & leaked_facts).total() / total if total else 1.0

        def result(
            verdict: str,
            qid: str | None,
            reason: str,
            candidates: list[tuple[str, float]],
            reference: tuple[str, float] | None = None,
        ) -> QuestionVerdict:
            reference = reference or (candidates[0] if candidates else None)
            return QuestionVerdict(
                position,
                text,
                verdict,
                qid,
                reference[1] if reference else 0.0,
                overlap(reference[0]) if reference else 0.0,
                candidates,
                bool(qid and self._qid_papers.get(qid)),
                reason,
                compare_facts(text, self._bank.get(qid)).contradictions
                if qid and verdict in _MATCHES
                else [],
            )

        if not cleaned or self._matrix is None:
            return result("unmatched", None, "No bank wording to compare", [])

        query = self._vectorizer.transform([cleaned])
        scores = (self._matrix @ query.T).toarray().ravel().clip(0, 1)

        def ranked(rows: list[int] | range) -> list[tuple[str, float]]:
            top = nsmallest(3, rows, key=lambda row: (-scores[row], self._qids[row]))
            return [(self._qids[row], float(scores[row])) for row in top]

        exact = self._exact.get(cleaned, [])
        candidates = ranked(range(len(self._qids)))
        if exact:
            exact_qids = set(exact)
            exact_scores = [(qid, 1.0) for qid in sorted(exact)[:3]]
            others = [candidate for candidate in candidates if candidate[0] not in exact_qids]
            candidates = (exact_scores + others)[:3]
            if len(exact) == 1:
                return result("confirmed", exact[0], "Unique normalised exact match", candidates)
            return result("ambiguous", None, "Several bank questions have the same text", candidates)

        best_qid, best_sim = candidates[0]
        if best_sim < STYLE_SIM:
            return result("unmatched", None, "Wording does not resemble the bank", candidates)

        fact_candidates = ranked(self._fact_rows.get(leaked_numbers, []))
        if fact_candidates and fact_candidates[0][1] >= REPHRASED_SIM:
            qid, similarity = fact_candidates[0]
            if len(fact_candidates) > 1:
                second = fact_candidates[1][1]
                if second >= REPHRASED_SIM and similarity - second <= AMBIGUOUS_MARGIN:
                    return result(
                        "ambiguous",
                        None,
                        "Several close candidates share the facts",
                        candidates,
                        fact_candidates[0],
                    )
            return result(
                "rephrased", qid, "Similar wording and identical fact numbers", candidates, fact_candidates[0]
            )

        if best_sim >= NEAR_SIM and self._facts[best_qid] != leaked_facts:
            return result("near-miss", best_qid, "Very similar wording with changed fact numbers", candidates)
        shared_facts = (self._facts[best_qid] & leaked_facts).total()
        if best_sim >= DOUBTFUL_SIM and (shared_facts or fact_candidates):
            return result("doubtful", None, "Wording or fact overlap is inconclusive", candidates)
        if not fact_candidates:
            return result("fabricated", None, "Bank-like wording with no matching set of facts", candidates)
        return result("doubtful", None, "Bank-like wording with weak evidence for a match", candidates)

    def _coverage(self, verdicts: list[QuestionVerdict]) -> tuple[set[str], dict[str, set[str]]]:
        matched = {v.qid for v in verdicts if v.verdict in _MATCHES and v.qid is not None}
        coverage: dict[str, set[str]] = {paper_id: set() for paper_id in self._paper_ids}
        for qid in matched:
            for paper_id in self._qid_papers.get(qid, ()):
                coverage[paper_id].add(qid)
        return matched, coverage

    def match_leak(self, leak: str | list[str]) -> LeakReport:
        """Score each committed paper by the distinct matching bank questions it contains."""
        questions = (
            split_leak(leak, keep_options=True)
            if isinstance(leak, str)
            else [text.strip() for text in leak if text.strip()]
        )
        verdicts = [self.match_question(text, position) for position, text in enumerate(questions, start=1)]
        matched, coverage = self._coverage(verdicts)
        ranking = sorted(
            ((paper_id, len(qids)) for paper_id, qids in coverage.items()),
            key=lambda entry: (-entry[1], entry[0]),
        )
        best, best_count = ranking[0] if ranking else (None, 0)
        runner_up, next_best_count = ranking[1] if len(ranking) > 1 else (None, 0)
        mixed = (
            best is not None
            and runner_up is not None
            and best_count < MIXED_SHARE * len(matched)
            and len(coverage[runner_up] - coverage[best]) >= MIXED_MIN_EXTRA
        )
        total = len(questions)
        summary = (
            f"fits {best}: {best_count} of {total} questions; next best {next_best_count}"
            if best_count
            else "no committed paper matches"
        )
        return LeakReport(
            verdicts,
            ranking,
            total,
            best if best_count else None,
            best_count,
            next_best_count,
            mixed,
            summary,
            len(self._qids),
            self._paper_qids.copy(),
            self._paper_hashes.copy(),
        )

    def explain_top_papers(self, report: LeakReport) -> dict[str, list[QuestionVerdict]]:
        """Return the matched leak positions explained by each of the three highest-ranked papers."""
        return {
            paper_id: [
                verdict
                for verdict in report.verdicts
                if verdict.verdict in _MATCHES and paper_id in self._qid_papers.get(verdict.qid, ())
            ]
            for paper_id, _ in report.ranking[:3]
        }
