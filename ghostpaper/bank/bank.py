"""Generate and serialize a synthetic question bank."""

from __future__ import annotations

import json
import math
import random
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from ghostpaper.profile import Profile, load_profile

TOPICS = [
    "Physics",
    "Chemistry",
    "Biology",
    "Mathematics",
    "History",
    "Geography",
    "Polity",
    "Economics",
    "English",
    "Reasoning",
]

_SUBJECTS = [
    "a block",
    "a sample",
    "a circuit",
    "a population",
    "a solution",
    "a train",
    "a field",
    "a reaction",
    "a cell",
    "a market",
]
_ASKS = ["Find the value of", "Calculate", "Determine", "Estimate", "Compute"]
_QUANTS = ["speed", "mass", "current", "rate", "volume", "area", "growth", "pressure", "yield", "cost"]
_UNITS = ["m/s", "kg", "A", "mol/L", "m^3", "m^2", "%", "Pa", "g", "Rs"]


class BankFileError(ValueError):
    """A question file could not be read or used for the exam."""


@dataclass(frozen=True)
class Question:
    qid: str
    topic: int
    setter: int
    b: float  # Rasch/1PL difficulty in logits
    text: str
    options: tuple[str, str, str, str]
    answer: int
    facts: tuple[str, ...]
    reserve: bool = False


@dataclass
class Bank:
    questions: list[Question] = field(default_factory=list)
    _index: dict[str, Question] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self._index = {q.qid: q for q in self.questions}

    def by_topic(self, topic: int, reserve: bool = False) -> list[Question]:
        return [q for q in self.questions if q.topic == topic and q.reserve == reserve]

    def main_pool(self) -> list[Question]:
        return [q for q in self.questions if not q.reserve]

    def reserve_pool(self) -> list[Question]:
        return [q for q in self.questions if q.reserve]

    def get(self, qid: str) -> Question:
        return self._index[qid]


def make_bank(seed: int = 0, profile: Profile | None = None) -> Bank:
    """Build a deterministic bank with setters balanced across topics."""
    config = (profile if profile is not None else load_profile()).bank
    if config.topics <= 0 or config.setters <= 0 or config.items <= 0:
        raise ValueError("bank topics, setters, and items must be positive")
    items_per_topic, remainder = divmod(config.items, config.topics)
    if remainder:
        raise ValueError("bank.items must divide evenly across topics")
    if not 0 <= config.reserve_per_topic < items_per_topic:
        raise ValueError("bank.reserve_per_topic must leave a main pool")

    rng = random.Random(seed)  # noqa: S311 - reproducible synthetic data
    base, extra = divmod(items_per_topic, config.setters)
    totals = [0] * config.setters
    topic_setters = []
    for topic in range(config.topics):
        setters = []
        for setter in range(config.setters):
            count = base + ((setter - topic * extra) % config.setters < extra)
            totals[setter] += count
            setters.extend([setter] * count)
        topic_setters.append(setters)
    if any(total != config.items_per_setter for total in totals):
        raise ValueError(
            f"balanced setter split cannot give every setter {config.items_per_setter} items "
            "(bank.items_per_setter)"
        )

    questions = []
    for topic, setters in enumerate(topic_setters):
        rng.shuffle(setters)
        reserve_slots = set(rng.sample(range(items_per_topic), config.reserve_per_topic))
        name = TOPICS[topic] if config.topics == len(TOPICS) else f"Topic {topic + 1}"
        for k, setter in enumerate(setters):
            n1, n2 = rng.randint(2, 99), rng.randint(2, 99)
            unit = rng.choice(_UNITS)
            text = (
                f"[{name}] {rng.choice(_ASKS)} the {rng.choice(_QUANTS)} of "
                f"{rng.choice(_SUBJECTS)} given {n1} {unit} and {n2} {unit} (item {k})."
            )
            correct = n1 + n2
            opts = [correct, correct + rng.randint(1, 9), max(1, correct - rng.randint(1, 9)), correct * 2]
            if opts[1] == opts[3]:
                opts[1] += 1
            rng.shuffle(opts)
            a, b, c, d = (f"{option} {unit}" for option in opts)
            questions.append(
                Question(
                    qid=f"T{topic:02d}-Q{k:04d}",
                    topic=topic,
                    setter=setter,
                    b=round(rng.gauss(0.0, 1.0), 4),
                    text=text,
                    options=(a, b, c, d),
                    answer=opts.index(correct),
                    facts=(f"{n1} {unit}", f"{n2} {unit}"),
                    reserve=k in reserve_slots,
                )
            )
    return Bank(questions)


def save_bank(bank: Bank, path: str | Path) -> None:
    """Write one question per line in UTF-8 JSON Lines format."""
    with Path(path).open("w", encoding="utf-8") as file:
        for question in bank.questions:
            file.write(json.dumps(asdict(question), ensure_ascii=False, allow_nan=False) + "\n")


def load_bank(path: str | Path) -> Bank:
    """Read a question bank, reporting invalid records with their line number."""
    keys = {item.name for item in fields(Question)}
    questions = []
    errors = []
    with Path(path).open(encoding="utf-8") as file:
        for line_number, line in enumerate(file, 1):
            try:
                record = json.loads(line)
                if not isinstance(record, dict) or record.keys() != keys:
                    raise ValueError("expected exactly the Question fields")
                if not (
                    isinstance(record["qid"], str)
                    and type(record["topic"]) is int
                    and type(record["setter"]) is int
                    and type(record["b"]) in (int, float)
                    and math.isfinite(record["b"])
                    and isinstance(record["text"], str)
                    and type(record["answer"]) is int
                    and 0 <= record["answer"] < 4
                    and type(record["reserve"]) is bool
                ):
                    raise ValueError("invalid question field or answer index")
                options, facts = record["options"], record["facts"]
                if not (
                    isinstance(options, list)
                    and len(options) == 4
                    and all(isinstance(option, str) for option in options)
                    and isinstance(facts, list)
                    and all(isinstance(fact, str) for fact in facts)
                ):
                    raise ValueError("expected four option strings and a list of fact strings")
                record["options"] = tuple(options)
                record["facts"] = tuple(facts)
                questions.append(Question(**record))
            except (ValueError, OverflowError) as error:
                errors.append(f"line {line_number}, column record: {error}")
                if len(errors) == 10:
                    break
    if errors:
        raise BankFileError("\n".join(errors))
    return Bank(questions)
