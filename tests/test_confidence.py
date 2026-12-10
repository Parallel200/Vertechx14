import json
import random
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest

from ghostpaper.attribution import (
    Fact,
    LeakMatcher,
    attribute,
    attribute_leak,
    candidate_keys_from_hub_db,
    check_claim,
    compare_facts,
    make_claim_bundle,
    match_key_leak,
    paper_key,
    parse_facts,
    parse_key_leak,
)
from ghostpaper.attribution.__main__ import main
from ghostpaper.attribution.facts import _split_options
from ghostpaper.bank import make_bank
from ghostpaper.generator import GenConfig, Generator
from ghostpaper.integrity.commitment import commit, to_public


@pytest.fixture(scope="module")
def exam():
    bank = make_bank(0)
    papers = Generator(bank, seed=0, config=GenConfig(n_papers=40)).build()
    return bank, papers, LeakMatcher(bank, papers)


@pytest.fixture
def wording():
    outputs = []
    yield outputs
    assert all("leaked" not in output.lower() for output in outputs)


def _questions(bank, qids):
    return [bank.get(qid).text for qid in qids]


def _key_text(letters):
    return ", ".join(f"{pos}-{letter}" for pos, letter in enumerate(letters, 1))


def test_single_weak_and_unexplained(exam, wording):
    bank, papers, matcher = exam
    paper = papers[0]
    leak = _questions(bank, paper["qids"][:14])
    clean = attribute_leak(matcher, leak)
    assert clean.status == "fits"
    assert clean.papers == (paper["paper_id"],)
    assert clean.confidence >= 0.9
    assert clean.wording.startswith(f"fits committed paper {paper['paper_id']}")
    assert len(clean.alternatives) == 3
    weak = attribute_leak(matcher, leak[:2])
    repeats = attribute_leak(matcher, leak[:2] * 8)
    unexplained = attribute_leak(
        matcher, leak + ["Who wrote Hamlet?", "Estimate the speed using 1009 m^2 and 1019 m^2."] * 10
    )
    assert weak.status == repeats.status == unexplained.status == "no reliable match"
    assert "weak" in weak.reasons and "weak" in repeats.reasons
    assert "unexplained" in unexplained.reasons
    wording.extend(result.wording for result in (clean, weak, repeats, unexplained))


def test_mix_and_overlap(exam, wording):
    bank, papers, matcher = exam
    first, second = papers[:2]
    first_only = [qid for qid in first["qids"] if qid not in second["qids"]][:7]
    second_only = [qid for qid in second["qids"] if qid not in first["qids"]][:7]
    mix = attribute_leak(matcher, _questions(bank, first_only + second_only))
    assert mix.status == "fits"
    assert set(mix.papers) == {first["paper_id"], second["paper_id"]}
    assert mix.wording.startswith("fits a mix of committed papers")

    shared = [qid for qid in first["qids"] if qid in second["qids"]]
    assert shared
    close = attribute_leak(matcher, _questions(bank, shared))
    assert close.status == "no reliable match"
    assert "close" in close.reasons
    wording.extend((mix.wording, close.wording))


def test_three_paper_mix(exam, wording):
    bank, papers, matcher = exam
    chosen = papers[:3]
    qids = []
    for paper in chosen:
        others = {qid for other in chosen if other is not paper for qid in other["qids"]}
        qids.extend([qid for qid in paper["qids"] if qid not in others][:7])
    result = attribute_leak(matcher, _questions(bank, qids))
    assert result.status == "fits"
    assert set(result.papers) == {paper["paper_id"] for paper in chosen}
    wording.append(result.wording)


def test_fact_checks_lower_confidence(exam, wording):
    bank, papers, matcher = exam
    paper_qids = papers[0]["qids"]
    qid, fact = next(
        (qid, fact) for qid in paper_qids for fact in bank.get(qid).facts if fact.endswith(" kg")
    )
    qids = [qid, *[other for other in paper_qids if other != qid][:13]]
    leak = _questions(bank, qids)
    clean = attribute_leak(matcher, leak)
    wording.append(clean.wording)
    for changed, message in ((fact.replace("kg", "g"), "Different unit"), ("-" + fact, "Flipped sign")):
        altered = leak.copy()
        altered[0] = altered[0].replace(fact, changed, 1)
        report = matcher.match_leak(altered)
        assert report.verdicts[0].verdict in {"confirmed", "rephrased"}
        assert any(message in detail for detail in report.verdicts[0].contradictions)
        result = attribute(report)
        assert result.confidence < clean.confidence
        wording.append(result.wording)


def test_fact_parser_comparators_and_options(exam):
    bank, papers, matcher = exam
    assert parse_facts("A) minus 2.5kg (b) +.5 m/s, 12%, 18 Pa, 2 mol/L, 3 m², 4 m^3, 5 A, 6 Rs") == [
        Fact(-1, 2.5, "kg"),
        Fact(1, 0.5, "m/s"),
        Fact(1, 12, "%"),
        Fact(1, 18, "Pa"),
        Fact(1, 2, "mol/L"),
        Fact(1, 3, "m^2"),
        Fact(1, 4, "m^3"),
        Fact(1, 5, "A"),
        Fact(1, 6, "Rs"),
    ]
    question = bank.get(papers[0]["qids"][0])
    options = "\n".join(
        f"({label}) {option}" for label, option in zip("abcd", question.options[::-1], strict=True)
    )
    exact = f"1. {question.text}\n{options}"
    assert matcher.match_leak(exact).verdicts[0].contradictions == []
    altered = exact.replace(question.options[-1], "1234 kg", 1)
    assert matcher.match_leak(altered).verdicts[0].contradictions == ["Option values differ from the bank"]
    threshold = replace(question, text="Is it >= 5 kg?", facts=("5 kg",))
    assert compare_facts("Is it at least 5 kg?", threshold).agreements == 2
    assert compare_facts("Is it fewer than 5 kg?", threshold).contradictions == ["Unexpected comparator <"]
    assert compare_facts(exact.replace("given", "given at most"), question).contradictions == [
        "Unexpected comparator <="
    ]


@pytest.mark.parametrize(
    ("ending", "options"),
    [
        ("17 A and 8 A.", []),
        ("17 C and 8 C.", []),
        ("17 A and 8  A. A) 12 A B) 25 A C) 9 A D) 34 A", ["12 A", "25 A", "9 A", "34 A"]),
        ("17 A and 8 A. (a) 12 A (b) 25 A", ["12 A", "25 A"]),
        ("17 A and 8 A. A. 12 C B. 25 C C. 9 C D. 34 C", ["12 C", "25 C", "9 C", "34 C"]),
        ("17 and 8. A) 12 B) 25 C) 9 D) 34", ["12", "25", "9", "34"]),
    ],
)
def test_units_are_not_option_markers(ending, options):
    stem, found = _split_options(f"What is the mass of a field given {ending}")
    assert [option.strip() for option in found] == options
    assert stem.startswith("What is the mass of a field given 17")


def test_ampere_at_the_end_of_a_sentence_keeps_full_weight(exam):
    bank = exam[0]
    question = next(q for q in bank.questions if all(fact.endswith(" A") for fact in q.facts))
    leak = f"1. What is the mass of a field given {question.facts[0]} and {question.facts[1]}."
    assert compare_facts(leak, question).contradictions == []


def test_confidence_is_never_shown_as_certain(exam):
    bank, papers, matcher = exam[:3]
    result = attribute(matcher.match_leak([bank.get(qid).text for qid in papers[0]["qids"][:14]]))
    assert result.confidence > 0.995
    assert "(confidence > 0.99; 14 of 14 questions)" in result.wording


def test_commitment_claim(exam, wording):
    bank, papers, matcher = exam
    by_id = {paper["paper_id"]: paper for paper in papers}
    assignments = [
        {"centre_id": centre, "paper_id": paper["paper_id"], "version": 1}
        for centre, paper in zip(("C001", "C002"), papers[:2], strict=True)
    ]
    commitment = commit(assignments, papers)
    head = to_public(commitment)
    first = make_claim_bundle(commitment, "C001", by_id)
    second = make_claim_bundle(commitment, "C002", by_id)
    leak = _questions(bank, papers[0]["qids"][:14])
    report = matcher.match_leak(leak)
    result = attribute(report)
    fits = check_claim(report, "C001", head, first)
    wrong = check_claim(result, "C002", head, second)
    abstained = check_claim(attribute_leak(matcher, leak[:2]), "C001", head, first)
    assert fits.status == "fits" and "assigns to C001" in fits.wording
    assert wrong.status == abstained.status == "no reliable match"
    assert "does not fit" in wrong.wording and "does not fit" in abstained.wording
    wording.extend(output.wording for output in (result, fits, wrong, abstained))

    for bundle in (first | {"salt": "00" * 32}, first | {"proof": ["00" * 32]}, second):
        invalid = check_claim(result, "C001", head, bundle)
        assert invalid.status == "no reliable match"
        assert "does not verify" in invalid.wording
        wording.append(invalid.wording)

    # A verified assignment with a reused ID must agree with the fitted paper's contents.
    changed = papers[1] | {"paper_id": papers[0]["paper_id"]}
    other_tree = commit(assignments[:1], [changed])
    changed_bundle = make_claim_bundle(other_tree, "C001", {changed["paper_id"]: changed})
    same_id = check_claim(result, "C001", to_public(other_tree), changed_bundle)
    assert same_id.status == "no reliable match"
    wording.append(same_id.wording)


def test_standard_key(exam, wording):
    bank, papers, _ = exam
    paper = papers[0]
    letters = paper_key(paper, bank)[:30]
    letters[:2] = ["ABCD"[("ABCD".index(letter) + 1) % 4] for letter in letters[:2]]
    result = match_key_leak(_key_text(letters), bank, papers)
    assert result.status == "fits"
    assert result.best.kind == "paper"
    assert result.best.paper_id == paper["paper_id"]
    assert (result.matches, result.n) == (28, 30)
    assert result.p_value < 1e-6
    assert result.wording == f"fits committed paper {paper['paper_id']}'s answer key: 28 of 30"

    rng = random.Random(19)  # noqa: S311 - reproducible chance comparison
    random_key = match_key_leak(_key_text(rng.choices("ABCD", k=30)), bank, papers)
    assert random_key.status == "no reliable match"
    tied = match_key_leak(_key_text(letters), bank, [paper, paper | {"paper_id": "P-TIE"}])
    assert tied.matches == tied.next_best_k == 28
    assert tied.status == "no reliable match"
    wording.extend(output.wording for output in (result, random_key, tied))


def test_candidate_key_and_cli(exam, tmp_path, capsys, wording):
    bank, papers, _ = exam
    paper = papers[0]
    paper_id = paper["paper_id"]
    db_path = tmp_path / "hub with spaces.sqlite"
    rng = random.Random(0)  # noqa: S311 - reproducible hub fixture
    expected = {}
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("CREATE TABLE shuffle(candidate_id TEXT PRIMARY KEY, qids TEXT, option_permutations TEXT)")
        for candidate in ("C001-001", "C001-002"):
            qids = rng.sample(paper["qids"], k=len(paper["qids"]))
            permutations = [rng.sample(range(4), k=4) for _ in qids]
            answers = [
                "ABCD"[permutation.index(bank.get(qid).answer)]
                for qid, permutation in zip(qids, permutations, strict=True)
            ]
            db.execute(
                "INSERT INTO shuffle VALUES (?, ?, ?)",
                (candidate, json.dumps(qids), json.dumps(permutations)),
            )
            expected[candidate] = dict(
                candidate_id=candidate,
                paper_id=paper_id,
                version=1,
                qids=qids,
                option_permutations=permutations,
                answers=answers,
            )

    before = db_path.read_bytes(), db_path.stat().st_mtime_ns
    candidate_keys = list(candidate_keys_from_hub_db(db_path, bank, paper_id, 1))
    assert candidate_keys == list(expected.values())
    missing = tmp_path / "missing.sqlite"
    with pytest.raises(sqlite3.OperationalError):
        list(candidate_keys_from_hub_db(missing, bank, paper_id, 1))
    assert not missing.exists()
    leak = _key_text(expected["C001-002"]["answers"][:30])
    standard = match_key_leak(leak, bank, papers)
    assert standard.status == "no reliable match"
    shuffled = match_key_leak(leak, bank, papers, candidate_keys)
    assert shuffled.status == "fits"
    assert (shuffled.best.kind, shuffled.best.paper_id, shuffled.best.candidate_id) == (
        "candidate copy",
        paper_id,
        "C001-002",
    )
    assert shuffled.matches == shuffled.n == 30

    leak_path = tmp_path / "answers.txt"
    papers_path = tmp_path / "papers.json"
    leak_path.write_text(leak, encoding="utf-8")
    papers_path.write_text(json.dumps(papers), encoding="utf-8")
    assert (
        main(["--key", str(leak_path), "--papers", str(papers_path), "--hub-db", f"{db_path}:{paper_id}:1"])
        == 0
    )
    output = capsys.readouterr().out.splitlines()
    assert output[0] == shuffled.wording
    assert (db_path.read_bytes(), db_path.stat().st_mtime_ns) == before
    wording.extend([standard.wording, shuffled.wording, *output])


def test_parse_key_leak_formats():
    assert parse_key_leak("12-C, 13 B Q14: c\n15) A\n12 C") == {12: "C", 13: "B", 14: "C", 15: "A"}
    assert parse_key_leak("0-C, 16-X") == {}
    with pytest.raises(ValueError, match="Conflicting answers"):
        parse_key_leak("12-C 12-D")
