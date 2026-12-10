"""Check numeric and multiple-choice details after matching a question."""

import re
import unicodedata
from dataclasses import dataclass

from ghostpaper.bank import Question

from .normalise import _ITEM_LABEL, _NUMBERING, _TOPIC_LABEL, normalise

# A vocabulary prevents prose immediately after a number from becoming a unit.
_UNITS = (
    "kg km mm cm m nm µm g mg µg s ms h min mol mmol L mL Pa kPa MPa bar atm A mA V mV W kW"
    " J kJ N Hz kHz MHz K °C °F C Ω rpm Rs USD eV T F Bq Gy Sv %"
).split()
_UNIT = "|".join(map(re.escape, _UNITS))
_CANONICAL_UNITS = {unit.casefold(): unit for unit in _UNITS}
_COMPARATORS = {
    "<": "<",
    ">": ">",
    "<=": "<=",
    ">=": ">=",
    "≤": "<=",
    "≥": ">=",
    "more than": ">",
    "greater than": ">",
    "greater": ">",
    "less than": "<",
    "fewer than": "<",
    "fewer": "<",
    "at least": ">=",
    "at most": "<=",
}
_COMPARATOR = re.compile(
    r"<=|>=|[<>≤≥]|\b(?:" + "|".join(key for key in _COMPARATORS if key.isalpha() or " " in key) + r")\b",
    re.IGNORECASE,
)
# Convert superscripts before NFKC can merge them into the unit or value.
_SUPERSCRIPTS = str.maketrans({"²": "^2", "³": "^3", "−": "-", "μ": "µ"})
_NUMBER_WITH_UNIT = re.compile(
    rf"(?<![\w^.])(?:(?P<sign>[+-]|\bminus\b|\bplus\b)\s*)?"
    rf"(?P<value>\d+(?:\.\d+)?|\.\d+)"
    rf"(?:\s*(?P<unit>(?:{_UNIT})(?:\^[23])?(?:\s*/\s*(?:{_UNIT})(?:\^[23])?)?))?(?!\w|\.\d)",
    re.IGNORECASE,
)
_OPTION_MARKER = re.compile(r"(?<!\S)(?:\([a-d]\)|[a-d][).:])\s*", re.IGNORECASE)


@dataclass(frozen=True)
class Fact:
    sign: int
    value: float
    unit: str | None


@dataclass(frozen=True)
class FactCheck:
    contradictions: list[str]
    agreements: int


def _clean(text: str) -> str:
    return unicodedata.normalize("NFKC", text.translate(_SUPERSCRIPTS)).replace("μ", "µ")


def _unit_name(unit: str) -> str:
    parts = []
    for part in unit.split("/"):
        symbol, power, exponent = part.strip().partition("^")
        parts.append(f"{_CANONICAL_UNITS.get(symbol.casefold(), symbol)}{power}{exponent}")
    return "/".join(parts)


def _fact(match: re.Match[str]) -> Fact:
    sign = (match["sign"] or "").lower()
    unit = match["unit"]
    return Fact(
        -1 if sign in {"-", "minus"} else 1,
        float(match["value"]),
        _unit_name(unit) if unit else None,
    )


def parse_facts(text: str) -> list[Fact]:
    """Extract numeric facts in text order, including any option values."""
    return [_fact(match) for match in _NUMBER_WITH_UNIT.finditer(_clean(text))]


def _is_unit(marker: re.Match[str], previous: str) -> bool:
    """Tell "8 A." (amperes) and "8 C." (coulombs) from option markers such as "B) 13 C) 14"."""
    letter = marker[0][0].upper()
    follows_number = re.search(r"\d\s*$", marker.string[: marker.start()])
    return letter in "AC" and bool(follows_number) and not (letter == "C" and previous == "B")


def _split_options(text: str) -> tuple[str, list[str]]:
    markers: list[re.Match[str]] = []
    for marker in _OPTION_MARKER.finditer(text):
        if not _is_unit(marker, markers[-1][0].strip("( ")[0].upper() if markers else ""):
            markers.append(marker)
    # A leading (a) may number the question itself.
    if markers and markers[0].start() == 0:
        markers = markers[1:]
    if not markers:
        return text, []
    options = [
        text[marker.end() : markers[i + 1].start() if i + 1 < len(markers) else len(text)]
        for i, marker in enumerate(markers)
    ]
    return text[: markers[0].start()].rstrip(), options


def _stem(text: str) -> str:
    text = _NUMBERING.sub("", _clean(text), count=1)
    return _TOPIC_LABEL.sub("", _ITEM_LABEL.sub("", text))


def _option_value(text: str) -> tuple[Fact, ...] | str:
    facts = tuple(parse_facts(text))
    return facts or normalise(text)


def compare_facts(leaked_text: str, question: Question) -> FactCheck:
    """Report inconsistent signs, units, comparators and option values."""
    stem, options = _split_options(leaked_text)
    leaked = _stem(stem)
    expected = _stem(question.text)
    bank_facts = set(parse_facts(expected))
    bank_facts.update(fact for text in question.facts for fact in parse_facts(text))
    contradictions = []
    agreements = 0
    for fact in dict.fromkeys(parse_facts(leaked)):
        same_value = {other for other in bank_facts if other.value == fact.value}
        if fact in same_value:
            agreements += 1
        elif same_value:
            if all(other.sign != fact.sign for other in same_value):
                contradictions.append(f"Flipped sign for {fact.value:g}")
            expected_units = {other.unit for other in same_value if other.unit}
            if fact.unit and expected_units and fact.unit not in expected_units:
                contradictions.append(f"Different unit for {fact.value:g}: {fact.unit}")

    def comparisons(text: str) -> set[tuple[str, Fact | None]]:
        found = set()
        for match in _COMPARATOR.finditer(text):
            following = _NUMBER_WITH_UNIT.match(text[match.end() :].lstrip())
            found.add((_COMPARATORS[match[0].lower()], _fact(following) if following else None))
        return found

    bank_comparisons = comparisons(expected)
    for comparator, fact in sorted(comparisons(leaked), key=repr):
        if any(
            comparator == expected_comparator
            and (fact.value if fact else None) == (expected_fact.value if expected_fact else None)
            for expected_comparator, expected_fact in bank_comparisons
        ):
            agreements += 1
        else:
            contradictions.append(f"Unexpected comparator {comparator}")

    if options:
        if {_option_value(option) for option in options} == {
            _option_value(option) for option in question.options
        }:
            agreements += 1
        else:
            contradictions.append("Option values differ from the bank")
    return FactCheck(contradictions, agreements)
