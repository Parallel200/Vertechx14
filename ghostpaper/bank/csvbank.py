"""Load board-supplied question files."""

import csv
import math
from collections import Counter
from pathlib import Path

from ghostpaper.profile import DEFAULT_PROFILE, Profile, load_profile

from .bank import Bank, BankFileError, Question, load_bank

SAMPLE_PROFILE = DEFAULT_PROFILE.with_name("sample.toml")
SAMPLE_QUESTIONS = DEFAULT_PROFILE.parent.parent / "samples" / "questions.csv"
OPTIONS = ("option_a", "option_b", "option_c", "option_d")
HEADER = ("topic", "setter", "difficulty", "question", *OPTIONS, "answer", "facts", "reserve")


def _csv_bank(path: Path, profile: Profile) -> Bank:
    questions = []
    counts = Counter()
    errors = []
    line = 1
    try:
        with path.open(encoding="utf-8-sig", newline="") as file:
            reader = csv.reader(file, strict=True)
            if tuple(next(reader, ())) != HEADER:
                raise BankFileError(f"line 1, column header: expected {','.join(HEADER)}")
            while len(errors) < 10:
                line = reader.line_num + 1
                row = next(reader, None)
                if row is None:
                    break
                if len(row) != len(HEADER):
                    errors.append(f"line {line}, column row: expected {len(HEADER)} fields")
                    continue
                values = dict(zip(HEADER, map(str.strip, row), strict=True))
                before = len(errors)

                def error(column: str, reason: str, line: int = line) -> None:
                    errors.append(f"line {line}, column {column}: {reason}")

                indices = {}
                for column, limit in (("topic", profile.bank.topics), ("setter", profile.bank.setters)):
                    try:
                        index = int(values[column])
                        if not 0 <= index < limit:
                            raise ValueError
                        indices[column] = index
                    except ValueError:
                        error(column, f"expected an integer from 0 to {limit - 1}")
                try:
                    difficulty = float(values["difficulty"])
                    if not math.isfinite(difficulty):
                        raise ValueError
                except ValueError:
                    error("difficulty", "expected a finite number")
                options = tuple(values[column] for column in OPTIONS)
                if not values["question"]:
                    error("question", "must not be empty")
                for i, (column, option) in enumerate(zip(OPTIONS, options, strict=True)):
                    if not option:
                        error(column, "must not be empty")
                    elif option in options[:i]:
                        error(column, "options must be distinct")
                answer = values["answer"].upper()
                if answer not in ("A", "B", "C", "D"):
                    error("answer", "expected A, B, C or D")
                reserve = values["reserve"].lower()
                if reserve not in ("", "no", "false", "0", "yes", "true", "1"):
                    error("reserve", "expected yes, no, true, false, 1, 0 or empty")
                if len(errors) != before:
                    continue
                topic = indices["topic"]
                qid = f"T{topic:02d}-Q{counts[topic]:04d}"
                counts[topic] += 1
                questions.append(
                    Question(
                        qid,
                        topic,
                        indices["setter"],
                        difficulty,
                        values["question"],
                        options,
                        "ABCD".index(answer),
                        tuple(fact.strip() for fact in values["facts"].split(";") if fact.strip()),
                        reserve in ("yes", "true", "1"),
                    )
                )
    except (csv.Error, UnicodeError) as exc:
        errors.append(f"line {line}, column row: {exc}")
    if errors:
        raise BankFileError("\n".join(errors[:10]))
    return Bank(questions)


def load_questions(path: str | Path, profile: Profile | None = None) -> Bank:
    """Read CSV or the existing JSONL format using the supplied exam profile."""
    path = Path(path)
    profile = profile if profile is not None else load_profile()
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return _csv_bank(path, profile)
    if suffix != ".jsonl":
        raise BankFileError("question file extension must be .csv or .jsonl")
    try:
        bank = load_bank(path)
    except UnicodeError as exc:
        raise BankFileError(f"column file: expected UTF-8 ({exc})") from exc
    seen = set()
    errors = []
    for line, q in enumerate(bank.questions, 1):
        checks = (
            ("qid", bool(q.qid.strip()) and q.qid not in seen, "must be non-empty and unique"),
            ("topic", 0 <= q.topic < profile.bank.topics, "outside the profile's topic range"),
            ("setter", 0 <= q.setter < profile.bank.setters, "outside the profile's setter range"),
            ("text", bool(q.text.strip()), "must not be empty"),
            (
                "options",
                all(o.strip() for o in q.options) and len({o.strip() for o in q.options}) == 4,
                "expected four non-empty distinct options",
            ),
        )
        errors.extend(f"line {line}, column {col}: {reason}" for col, ok, reason in checks if not ok)
        seen.add(q.qid)
        if len(errors) >= 10:
            break
    if errors:
        raise BankFileError("\n".join(errors[:10]))
    return bank


def validate_pools(bank: Bank, profile: Profile, papers: int) -> None:
    """Check necessary topic and setter capacities before generating papers."""
    per_topic = profile.paper.per_topic
    overlap = profile.paper.max_pairwise_overlap
    setter_cap = profile.paper.max_per_setter
    # A pair must use at least 2 * per_topic - overlap distinct questions in each topic.
    # With zero overlap every paper needs its own disjoint selection.
    main_min = per_topic if papers == 1 else max(per_topic, 2 * per_topic - overlap)
    if overlap == 0:
        main_min = per_topic * papers
    errors = []
    for reserve, minimum in ((False, main_min), (True, profile.bank.reserve_per_topic)):
        label = "reserve" if reserve else "main"
        pool = bank.reserve_pool() if reserve else bank.main_pool()
        topics = Counter(q.topic for q in pool)
        for topic in range(profile.bank.topics):
            if topics[topic] < minimum:
                errors.append(
                    f"topic {topic} has {topics[topic]} {label} questions; this exam needs at least {minimum}"
                )
        if not reserve and not errors and overlap:
            # Pairwise overlap is smallest when each question is reused equally often.
            # Sum that lower bound across topics and compare it with the global pair budget.
            min_shared = 0
            for topic in range(profile.bank.topics):
                available = topics[topic]
                uses, extra = divmod(per_topic * papers, available)
                min_shared += available * math.comb(uses, 2) + extra * uses
            if min_shared > overlap * math.comb(papers, 2):
                errors.append(f"main pool is too small for {papers} papers with overlap cap {overlap}")
        setters = Counter(q.setter for q in pool)
        count = minimum // per_topic if reserve else 1
        if count and sum(min(n, count * setter_cap) for n in setters.values()) < (
            count * profile.paper.questions
        ):
            errors.append(f"{label} pool cannot fill the required papers within the setter cap")
    if errors:
        raise BankFileError("\n".join(errors[:10]))
