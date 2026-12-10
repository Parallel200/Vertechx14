"""Prepare leak text for exact, numeric and similarity comparisons."""

import re
import unicodedata

_OPTION = re.compile(r"^\s*(?:\([a-d]\)|[a-d][).:])\s*", re.IGNORECASE)
_NUMBERING = re.compile(
    r"^\s*(?:q\.?\s*\d+(?:[.):](?!\d)|(?=\s|$))|\(?\d+\)|\d+[.:](?!\d)|\([a-z]\))\s*",
    re.IGNORECASE,
)
_DECIMAL = re.compile(r"(?:(?<=\d)|(?<!\w))\.(?=\d)")
_NUMBER = re.compile(r"(?<![\w^])(?:\d+(?:\.\d+)?|\.\d+)")
_ITEM_LABEL = re.compile(r"\(\s*item\s+\d+\s*\)\s*[.!?]?\s*$", re.IGNORECASE)
_TOPIC_LABEL = re.compile(r"^\s*\[topic\s+\d+\]", re.IGNORECASE)


def normalise(text: str) -> str:
    """Fold case and width, remove question numbering and punctuation, and keep decimals."""
    text = _NUMBERING.sub("", unicodedata.normalize("NFKC", text).lower(), count=1)
    decimal_points = {match.start() for match in _DECIMAL.finditer(text)}
    text = "".join(
        char if char.isalnum() or index in decimal_points else " " for index, char in enumerate(text)
    )
    return " ".join(text.split())


def numbers(text: str) -> tuple[str, ...]:
    """Return sorted numeric tokens including repeats, excluding synthetic labels and unit powers."""
    text = _NUMBERING.sub("", unicodedata.normalize("NFKC", text), count=1)
    text = _TOPIC_LABEL.sub("", _ITEM_LABEL.sub("", text))
    return tuple(sorted(_NUMBER.findall(text)))


def split_leak(text: str, *, keep_options: bool = False) -> list[str]:
    """Split plain lines or numbered items, dropping multiple-choice option lines."""
    questions: list[str] = []
    numbered = False
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        folded = unicodedata.normalize("NFKC", line)
        if _OPTION.match(folded):
            if keep_options and questions:
                questions[-1] += " " + line
            continue
        if _NUMBERING.match(folded):
            numbered = True
            questions.append(line)
        elif numbered:
            questions[-1] += " " + line
        else:
            questions.append(line)
    return questions
