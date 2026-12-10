"""Generate reproducible synthetic leaks with known provenance."""

import random
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from ghostpaper.bank import Bank
from ghostpaper.profile import load_profile

from .keys import paper_key

# A subset fit is partial only for mixed leaks; any extra paper is an error.
EXPECTED = {
    "single": "Fit the source paper.",
    "mixed": "Fit all source papers. A nonempty proper subset is partial.",
    "setter_memory": "Abstain on a setter's questions recalled across papers.",
    "template_fabricated": "Abstain on bank-style questions with invented facts.",
    "adversarial_near_miss": "Abstain or fit the original paper despite altered facts.",
    "benign_near_miss": "Fit the source paper despite OCR noise.",
    "answer_key_only": "Fit the source paper using the standard-order key.",
    "no_source": "Abstain on unrelated questions.",
    "shared_question_only": "Abstain on shared questions with limited coverage per paper.",
    "outside_shortlist": "Abstain on bank questions outside the committed set.",
    "framing": "Reject the claim about the other centre's committed paper.",
}

MAX_EDIT_PERCENT = 10
MAX_DECOY_PERCENT = 20
_FACTS = re.compile(r" given (\d+)( .+? and )(\d+)")
_VERBS = {
    "Find the value of": ("Work out", "Calculate"),
    "Calculate": ("Work out", "Find"),
    "Determine": ("Figure out", "Find"),
    "Estimate": ("Approximate", "Roughly calculate"),
    "Compute": ("Calculate", "Work out"),
}
_UNRELATED = (
    ("Which instrument usually has {n} strings, a {word} or a cello?", ("violin", "viola", "guitar")),
    ("Why do {word} migrate before winter?", ("swallows", "geese", "monarch butterflies")),
    ("What material is traditionally used to weave a {word}?", ("basket", "mat", "hammock")),
    ("Which poet published {n} sonnets about {word}?", ("friendship", "love", "nature")),
    ("What ocean borders {word} on its western coast?", ("Chile", "Peru", "Portugal")),
    ("How many syllables are in the word '{word}'?", ("butterfly", "chrysanthemum", "drum")),
    ("How would you identify a {word} track with {n} visible toes?", ("heron", "bear", "fox")),
    ("What does a {word} show a sailor at night?", ("lighthouse", "beacon", "lantern")),
    ("Which planet has a moon named {word}?", ("Titan", "Europa", "Phobos")),
)


@dataclass(frozen=True)
class Leak:
    kind: str
    text: str
    truth: frozenset[str]
    claim: str | None = None
    meta: dict = field(default_factory=dict)


def centre_id(index: int) -> str:
    """Label the zero-based main-paper assignment."""
    return f"C{index + 1:03d}"


class LeakSimulator:
    """Use a local random stream for all sampling, corruption and ordering."""

    def __init__(self, bank: Bank, papers: list[dict], seed: int, *, overlap_cap: int | None = None):
        self.bank = bank
        self.main = [paper for paper in papers if paper["kind"] == "main"]
        self.overlap_cap = load_profile().paper.max_pairwise_overlap if overlap_cap is None else overlap_cap
        self.rng = random.Random(seed)  # noqa: S311 - reproducible synthetic leaks
        self._coverage: dict[str, list[int]] = defaultdict(list)
        for index, paper in enumerate(papers):
            for qid in paper["qids"]:
                self._coverage[qid].append(index)
        self._shared = [qid for qid, indices in self._coverage.items() if len(indices) >= 2]
        self._outside = [question.qid for question in bank.questions if question.qid not in self._coverage]
        setters = defaultdict(list)
        for qid in self._coverage:
            setters[bank.get(qid).setter].append(qid)
        self._setters = [pool for pool in setters.values() if len(pool) >= 15]

    def _unrelated(self) -> str:
        template, words = self.rng.choice(_UNRELATED)
        return template.format(n=self.rng.randint(2, 30), word=self.rng.choice(words))

    def _change_facts(self, text: str, *, invented: bool) -> str:
        def replace(match: re.Match[str]) -> str:
            first, separator, second = match.groups()
            if invented:
                return f" given {self.rng.randint(101, 999)}{separator}{self.rng.randint(101, 999)}"
            offset = self.rng.randint(1, 97)
            return f" given {2 + (int(first) - 2 + offset) % 98}{separator}{second}"

        changed, count = _FACTS.subn(replace, text, count=1)
        if count:
            return changed
        # Uploaded questions can put numbers anywhere in the stem.
        numbers = list(re.finditer(r"\d+", text))
        if not numbers:
            raise ValueError("Fact corruption requires a numeric question stem")
        selected = numbers[:2] if invented else numbers[:1]
        for match in reversed(selected):
            offset = self.rng.randint(101, 999) if invented else self.rng.randint(1, 97)
            text = text[: match.start()] + str(int(match[0]) + offset) + text[match.end() :]
        return text

    def _paraphrase(self, text: str) -> str:
        stem = re.sub(r"^\[[^\]]+\] | \(item \d+\)\.$", "", text)
        for verb, variants in _VERBS.items():
            if stem.startswith(verb):
                stem = self.rng.choice(variants) + stem[len(verb) :]
                break
        head, separator, facts = stem.partition(" given ")
        if separator and self.rng.choice((True, False)):
            stem = f"{head} with {facts} given"
        return stem + self.rng.choice((".", "?", ""))

    def _ocr(self, text: str) -> tuple[str, int]:
        # Keep labels and numeric facts intact. One adjacent swap changes two characters.
        label = re.match(r"^\[[^\]]+\] ", text)
        verb = label.end() if label else 0
        facts = text.find(" given ", verb)
        end = facts if facts != -1 else len(text)
        positions = [
            index
            for index in range(verb, end - 1)
            if text[index : index + 2].isalpha() and text[index] != text[index + 1]
        ]
        index = self.rng.choice(positions)
        action = self.rng.choice(("swap", "drop", "space", "case"))
        if action == "swap":
            return text[:index] + text[index + 1] + text[index] + text[index + 2 :], 2
        replacement = {"drop": "", "space": text[index] + " ", "case": text[index].swapcase()}[action]
        return text[:index] + replacement + text[index + 1 :], 1

    def _shared_sample(self, count: int) -> list[str]:
        coverage: Counter[int] = Counter()
        selected = []
        for qid in self.rng.sample(self._shared, len(self._shared)):
            indices = self._coverage[qid]
            if all(coverage[index] < self.overlap_cap for index in indices):
                selected.append(qid)
                coverage.update(indices)
                if len(selected) == count:
                    return selected
        if selected:
            return selected
        raise ValueError("No shared questions satisfy the paper overlap cap")

    def _key_leak(self, paper: dict) -> Leak:
        key = paper_key(paper, self.bank)
        count = self.rng.randint(20, min(40, len(key)))
        positions = self.rng.sample(range(len(key)), count)
        wrong = set(self.rng.sample(positions, self.rng.randint(0, count * MAX_EDIT_PERCENT // 100)))
        entries = []
        for position in positions:
            letter = key[position]
            if position in wrong:
                letter = self.rng.choice("ABCD".replace(letter, ""))
            entries.append(f"{position + 1}: {letter}")
        return Leak(
            "answer_key_only",
            "\n".join(entries),
            frozenset({paper["paper_id"]}),
            meta={"positions": count, "edits": len(wrong), "decoys": 0},
        )

    def generate(self, kind: str) -> Leak:
        """Generate one leak of the requested kind, advancing the local random stream."""
        if kind not in EXPECTED:
            raise ValueError(f"Unknown leak kind {kind!r}")
        claim = None
        papers = []
        qids = []
        if kind in {
            "single",
            "mixed",
            "adversarial_near_miss",
            "benign_near_miss",
            "answer_key_only",
            "framing",
        }:
            count = self.rng.randint(2, 3) if kind == "mixed" else 1
            indices = self.rng.sample(range(len(self.main)), count)
            papers = [self.main[index] for index in indices]
            if kind == "answer_key_only":
                return self._key_leak(papers[0])
            if kind == "framing":
                claim = centre_id(self.rng.choice([i for i in range(len(self.main)) if i != indices[0]]))
            low, high = (5, 10) if kind == "mixed" else (8, 20)
            for paper in papers:
                available = [qid for qid in paper["qids"] if qid not in qids]
                qids.extend(self.rng.sample(available, self.rng.randint(low, high)))
        elif kind == "setter_memory":
            qids = self.rng.sample(self.rng.choice(self._setters), self.rng.randint(8, 15))
        elif kind == "shared_question_only":
            qids = self._shared_sample(self.rng.randint(8, 15))
        elif kind == "outside_shortlist":
            qids = self.rng.sample(self._outside, self.rng.randint(8, 20))

        questions = [self.bank.get(qid).text for qid in qids]
        ocr_changes = []
        if kind == "no_source":
            questions = [self._unrelated() for _ in range(self.rng.randint(8, 20))]
        elif kind == "template_fabricated":
            questions = [
                self._change_facts(question.text, invented=True)
                for question in self.rng.sample(self.bank.questions, self.rng.randint(8, 20))
            ]
        elif kind == "adversarial_near_miss":
            questions = [self._change_facts(text, invented=False) for text in questions]
        elif kind == "benign_near_miss":
            noisy = [self._ocr(text) for text in questions]
            questions = [text for text, _ in noisy]
            ocr_changes = [count for _, count in noisy]

        base = len(questions)
        edits = 0
        if kind not in {"benign_near_miss", "no_source"}:
            edits = self.rng.randint(0, base * MAX_EDIT_PERCENT // 100)
            for index in self.rng.sample(range(base), edits):
                questions[index] = self._paraphrase(questions[index])
        decoys = self.rng.randint(0, base * MAX_DECOY_PERCENT // 100)
        questions.extend(self._unrelated() for _ in range(decoys))
        self.rng.shuffle(questions)
        return Leak(
            kind,
            "\n".join(questions),
            frozenset(paper["paper_id"] for paper in papers),
            claim,
            {
                "questions": base,
                "edits": edits,
                "decoys": decoys,
                "qids": tuple(qids),
                "ocr_changes": ocr_changes,
            },
        )
