from collections import Counter
from xml.etree import ElementTree

import pytest

from ghostpaper.attribution.confidence import attribute_leak
from ghostpaper.attribution.evaluate import classify, evaluate, write_charts
from ghostpaper.attribution.keys import paper_key, parse_key_leak
from ghostpaper.attribution.matcher import LeakMatcher
from ghostpaper.attribution.normalise import numbers
from ghostpaper.attribution.simulate import EXPECTED, Leak, LeakSimulator, centre_id
from ghostpaper.bank import make_bank
from ghostpaper.generator import GenConfig, Generator
from ghostpaper.integrity.commitment import commit


@pytest.fixture(scope="module")
def setup():
    bank = make_bank(0)
    papers = Generator(bank, seed=0, config=GenConfig(n_papers=40)).build()
    assignments = [
        {"centre_id": centre_id(index), "paper_id": paper["paper_id"], "version": 1}
        for index, paper in enumerate(papers)
        if paper["kind"] == "main"
    ]
    return bank, papers, LeakMatcher(bank, papers), commit(assignments, papers)


def test_simulation_is_seeded_and_preserves_provenance(setup):
    bank, papers, matcher, _ = setup
    by_id = {paper["paper_id"]: paper for paper in papers}
    coverage = Counter(qid for paper in papers for qid in paper["qids"])
    no_paper_source = {
        "setter_memory",
        "template_fabricated",
        "no_source",
        "shared_question_only",
        "outside_shortlist",
    }
    for seed in (0, 1, 1000):
        first = LeakSimulator(bank, papers, seed)
        second = LeakSimulator(bank, papers, seed)
        for kind in EXPECTED:
            leak = first.generate(kind)
            assert leak == second.generate(kind)
            meta = leak.meta
            if kind == "answer_key_only":
                assert len(leak.truth) == 1
                key = paper_key(by_id[next(iter(leak.truth))], bank)
                answers = parse_key_leak(leak.text)
                assert 20 <= len(answers) == meta["positions"] <= 40
                assert sum(key[pos - 1] != letter for pos, letter in answers.items()) == meta["edits"]
                assert meta["edits"] * 10 <= len(answers)
                assert meta["decoys"] == 0
                continue
            n = meta["questions"]
            assert len(leak.text.splitlines()) == n + meta["decoys"]
            assert meta["edits"] * 10 <= n
            assert meta["decoys"] * 5 <= n
            if kind in no_paper_source:
                assert not leak.truth
            elif kind == "mixed":
                assert len(leak.truth) in (2, 3)
                assert all(coverage[qid] for qid in meta["qids"])
                source_union = set().union(*(by_id[paper_id]["qids"] for paper_id in leak.truth))
                assert set(meta["qids"]) <= source_union
            else:
                assert len(leak.truth) == 1
                assert set(meta["qids"]) <= set(by_id[next(iter(leak.truth))]["qids"])

            if kind == "setter_memory":
                assert 8 <= n <= 15
                assert len({bank.get(qid).setter for qid in meta["qids"]}) == 1
            if kind == "shared_question_only":
                assert all(coverage[qid] >= 2 for qid in meta["qids"])
                assert all(
                    len(set(meta["qids"]) & set(paper["qids"])) <= first.overlap_cap for paper in papers
                )
            if kind == "outside_shortlist":
                assert all(not coverage[qid] for qid in meta["qids"])
            if kind == "framing":
                assert papers[int(leak.claim[1:]) - 1]["paper_id"] not in leak.truth
            if kind == "benign_near_miss":
                originals = [bank.get(qid).text for qid in meta["qids"]]
                assert all(
                    edits * 10 <= len(text)
                    for edits, text in zip(meta["ocr_changes"], originals, strict=True)
                )
                expected_facts = Counter(map(numbers, originals))
                assert expected_facts <= Counter(map(numbers, leak.text.splitlines()))
            if kind in {"single", "benign_near_miss"}:
                result = attribute_leak(matcher, leak.text)
                assert result.status == "fits"
                assert set(result.papers) == leak.truth


@pytest.mark.parametrize(
    ("kind", "truth", "status", "fit", "expected"),
    [
        ("single", {"P1"}, "fits", ["P2"], "false_accusation"),
        ("single", {"P1"}, "no reliable match", ["P2"], "abstained"),
        ("no_source", set(), "no reliable match", ["P2"], "correct"),
        ("no_source", set(), "fits", ["P2"], "false_accusation"),
        ("mixed", {"P1", "P2"}, "fits", ["P2"], "partial"),
        ("mixed", {"P1", "P2"}, "fits", ["P2", "P3"], "false_accusation"),
        ("framing", {"P1"}, "fits", ["P1"], "false_accusation"),
        ("framing", {"P1"}, "no reliable match", [], "correct"),
        ("adversarial_near_miss", {"P1"}, "no reliable match", [], "correct"),
    ],
)
def test_outcome_classification(kind, truth, status, fit, expected):
    assert classify(Leak(kind, "", frozenset(truth)), status, fit) == expected


def test_evaluation_and_charts(setup, tmp_path):
    pytest.importorskip("matplotlib")
    bank, papers, matcher, commitment = setup
    simulator = LeakSimulator(bank, papers, 42)
    data = evaluate((simulator.generate(kind) for kind in EXPECTED), matcher, bank, papers, commitment)
    assert data["overall"]["n"] == len(EXPECTED) == 11
    for kind in ("single", "answer_key_only", "framing", "no_source"):
        assert data["by_kind"][kind]["correct"] == 1
    assert data["by_kind"]["framing"]["total_abstentions"] == 1
    results = {
        "splits": {
            key: {"label": label, **data}
            for key, label in (("test_a", "Test A"), ("test_b", "Test B"), ("dev", "Dev"))
        },
    }
    write_charts(results, tmp_path)
    paths = [tmp_path / name for name in ("outcomes.svg", "false_accusations.svg")]
    original = [path.read_bytes() for path in paths]
    for payload in original:
        assert ElementTree.fromstring(payload).tag == "{http://www.w3.org/2000/svg}svg"  # noqa: S314
    write_charts(results, tmp_path)
    assert original == [path.read_bytes() for path in paths]
