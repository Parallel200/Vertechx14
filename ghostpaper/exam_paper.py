"""The paper content sealed for a centre: question text and options, never answers."""

import json
from collections.abc import Iterable
from typing import TypedDict

from ghostpaper.bank.bank import Bank

CHOICES = "ABCD"


class PaperQuestion(TypedDict):
    qid: str
    text: str
    options: list[str]


class ExamPaper(TypedDict):
    paper_id: str
    version: int
    questions: list[PaperQuestion]


def encode_paper(bank: Bank, paper_id: str, version: int, qids: Iterable[str]) -> bytes:
    """Build the bytes that the board seals for a centre."""
    questions = []
    for qid in qids:
        question = bank.get(qid)
        questions.append({"qid": qid, "text": question.text, "options": list(question.options)})
    paper = {"paper_id": paper_id, "version": version, "questions": questions}
    return json.dumps(paper, sort_keys=True, separators=(",", ":")).encode()


def decode_paper(data: bytes) -> ExamPaper:
    """Read an unlocked paper, rejecting anything that is not a complete one."""
    try:
        paper = json.loads(data)
        questions = paper["questions"]
        qids = {question["qid"] for question in questions}
        valid = (
            isinstance(paper["paper_id"], str)
            and type(paper["version"]) is int
            and 0 < len(questions) == len(qids)
            and all(isinstance(q["text"], str) and len(q["options"]) == len(CHOICES) for q in questions)
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("invalid exam paper") from exc
    if not valid:
        raise ValueError("invalid exam paper")
    return paper
