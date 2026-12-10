from collections import Counter
from itertools import chain
from json import loads
from time import perf_counter

import pytest

from ghostpaper.bank import make_bank
from ghostpaper.generator import GenConfig, Generator, check, shuffle_for_candidate
from ghostpaper.generator.cli import main
from ghostpaper.profile import load_profile


@pytest.fixture(scope="module")
def small_run():
    profile = load_profile()
    bank = make_bank(seed=0, profile=profile)
    config = GenConfig(n_papers=40)
    papers = Generator(bank, seed=0, config=config, profile=profile).build()
    return profile, bank, config, papers


def test_valid_papers(small_run):
    profile, bank, config, papers = small_run
    report = check(papers, bank, profile)
    assert report["passed"], report["failures"]
    assert report["n_main"] == config.n_papers
    assert report["n_contingency"] == 6
    assert [paper["paper_id"] for paper in papers] == [f"P{i + 1:04d}" for i in range(len(papers))]
    for paper in papers:
        topics = [bank.get(qid).topic for qid in paper["qids"]]
        assert topics == sorted(topics)


def test_pools(small_run):
    _, bank, _, papers = small_run
    reserve = {q.qid for q in bank.reserve_pool()}
    main_ids = [paper["qids"] for paper in papers if paper["kind"] == "main"]
    contingency = [paper["qids"] for paper in papers if paper["kind"] == "contingency"]
    assert len(contingency) == 6
    assert reserve.isdisjoint(chain.from_iterable(main_ids))
    used = list(chain.from_iterable(contingency))
    assert set(used) <= reserve
    assert len(set(used)) == len(used)


def test_same_seed(small_run):
    profile, bank, config, papers = small_run
    assert Generator(bank, seed=0, config=config, profile=profile).build() == papers


def test_unbalanced_paper(small_run):
    profile, bank, _, papers = small_run
    setters = Counter()
    qids = []
    for topic in range(profile.bank.topics):
        picked = 0
        for q in sorted(bank.by_topic(topic), key=lambda q: q.b, reverse=True):
            if setters[q.setter] < profile.paper.max_per_setter:
                qids.append(q.qid)
                setters[q.setter] += 1
                picked += 1
                if picked == profile.paper.per_topic:
                    break
        assert picked == profile.paper.per_topic

    report = check([{**papers[0], "qids": qids}, papers[1]], bank, profile)
    assert not report["passed"]
    assert all("score spread" in failure for failure in report["failures"])
    assert report["failures"]


@pytest.mark.parametrize(
    ("defect", "reason"),
    [
        ("setter", "setter cap"),
        ("overlap", "main paper overlap"),
        ("reserve", "main paper uses reserve"),
        ("topics", "wrong topic counts"),
        ("unknown", "unknown qids"),
        ("shared reserve", "contingency papers are not disjoint"),
    ],
)
def test_gate_rejects_invalid_papers(small_run, defect, reason):
    profile, bank, _, papers = small_run
    first, second = papers[:2]
    qids = first["qids"].copy()
    if defect == "setter":
        setter = bank.get(qids[0]).setter
        for pos, qid in enumerate(qids):
            pool = bank.by_topic(bank.get(qid).topic)
            replacement = next((q.qid for q in pool if q.setter == setter and q.qid not in qids), None)
            if replacement is not None and bank.get(qid).setter != setter:
                qids[pos] = replacement
    elif defect == "overlap":
        qids = second["qids"]
    elif defect == "reserve":
        qids[0] = bank.by_topic(bank.get(qids[0]).topic, reserve=True)[0].qid
    elif defect == "topics":
        topic = bank.get(qids[-1]).topic
        qids[0] = next(q.qid for q in bank.by_topic(topic) if q.qid not in qids)
    elif defect == "shared reserve":
        first, second = papers[-2:]
        qids = second["qids"]
    else:
        qids[0] = "unknown"

    report = check([{**first, "qids": qids}, second], bank, profile)
    assert not report["passed"]
    assert any(reason in failure for failure in report["failures"])


def test_shuffle_answer_key(small_run):
    _, bank, _, papers = small_run
    paper = papers[0]
    copy, key = shuffle_for_candidate(paper, bank, "C001-001", 2, seed=123)
    assert (copy, key) == shuffle_for_candidate(paper, bank, "C001-001", 2, seed=123)
    assert key["candidate_id"] == "C001-001"
    assert key["paper_id"] == paper["paper_id"]
    assert key["version"] == 2
    assert set(key["qids"]) == set(paper["qids"])
    assert key["qids"] != paper["qids"]
    for item, qid, permutation, answer in zip(
        copy["items"], key["qids"], key["option_permutations"], key["answers"], strict=True
    ):
        question = bank.get(qid)
        assert item["qid"] == qid
        assert item["text"] == question.text
        assert sorted(permutation) == list(range(len(question.options)))
        assert item["options"] == [question.options[i] for i in permutation]
        assert permutation["ABCD".index(answer)] == question.answer


def test_cli(tmp_path, capsys):
    assert main(["--papers", "3", "--seeds", "1", "--out", str(tmp_path)]) == 0
    report = loads((tmp_path / "report-seed0.json").read_text())
    papers = loads((tmp_path / "papers-seed0.json").read_text())
    assignments = loads((tmp_path / "assignments-seed0.json").read_text())
    assert report["passed"] and report["n_main"] == len(assignments) == 3
    assert report["build_seconds"] >= 0
    assert len(papers) == 9
    assert assignments == [
        {"centre_id": f"C{i:03d}", "paper_id": paper["paper_id"], "version": 1}
        for i, paper in enumerate(papers[:3], start=1)
    ]
    assert capsys.readouterr().out.splitlines()[-1] == "GATE PASS"


def test_cli_passes(tmp_path):
    assert main(["--papers", "3", "--passes", "6", "--seeds", "1", "--out", str(tmp_path)]) == 0
    profile = load_profile()
    expected = Generator(
        make_bank(0, profile), config=GenConfig(n_papers=3, passes=6), profile=profile
    ).build()
    assert loads((tmp_path / "papers-seed0.json").read_text()) == expected
    assert loads((tmp_path / "report-seed0.json").read_text())["passes"] == 6


def test_full_run():
    start = perf_counter()
    profile = load_profile()
    bank = make_bank(seed=0, profile=profile)
    papers = Generator(bank, profile=profile).build()
    report = check(papers, bank, profile)
    assert report["passed"], report["failures"]
    assert report["n_main"] == 500
    assert report["n_contingency"] == 6
    assert papers[-1]["paper_id"] == "P0506"
    assert perf_counter() - start < 60


def test_cli_writes_report_when_build_fails(tmp_path, monkeypatch, capsys):
    def fail_build(self):
        raise RuntimeError("could not build within the retry budget")

    monkeypatch.setattr(Generator, "build", fail_build)
    assert main(["--papers", "3", "--seeds", "1", "--out", str(tmp_path)]) == 1
    report_path = tmp_path / "report-seed0.json"
    report = loads(report_path.read_text())
    assert not report["passed"]
    assert report["failures"] == ["could not build within the retry budget"]
    assert report["build_seconds"] >= 0
    assert list(tmp_path.iterdir()) == [report_path]
    assert capsys.readouterr().out.splitlines()[-1] == "GATE FAIL"
