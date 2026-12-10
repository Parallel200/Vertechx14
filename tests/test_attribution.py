import json
import random
import re
import subprocess  # noqa: S404 - exercises the local CLI
import sys
from dataclasses import replace

import pytest

from ghostpaper.attribution import LeakMatcher, normalise, numbers, split_leak
from ghostpaper.bank import Bank, make_bank
from ghostpaper.generator import GenConfig, Generator


@pytest.fixture(scope="module")
def exam():
    bank = make_bank(0)
    papers = Generator(bank, seed=0, config=GenConfig(n_papers=40)).build()
    return bank, papers, LeakMatcher(bank, papers)


def test_reordered_leak(exam):
    bank, papers, matcher = exam
    paper = papers[0]
    leak = [bank.get(qid).text for qid in paper["qids"][:14]]
    random.Random(0).shuffle(leak)  # noqa: S311 - reproducible shuffle
    report = matcher.match_leak(leak)
    assert (report.best, report.best_count, report.total) == (paper["paper_id"], 14, 14)
    assert (
        report.summary == f"fits {paper['paper_id']}: 14 of 14 questions; next best {report.next_best_count}"
    )
    assert [v.verdict for v in report.verdicts] == ["confirmed"] * 14
    assert matcher.explain_top_papers(report)[report.best] == report.verdicts
    assert not report.mixed


def test_partial_leak_and_repeats(exam):
    bank, papers, matcher = exam
    paper = papers[-1]
    leak = [bank.get(qid).text for qid in paper["qids"][:5]]
    report = matcher.match_leak("\n\n" + "\n\n".join(f"  {text}   " for text in leak))
    assert (report.best, report.best_count, report.total) == (paper["paper_id"], 5, 5)
    assert all(v.in_papers for v in report.verdicts)
    repeated = matcher.match_leak([*leak, " ", leak[0]])
    assert (repeated.best_count, repeated.total) == (5, 6)


def test_mixed_leak(exam):
    bank, papers, matcher = exam
    first, second = papers[:2]
    qids_a = [qid for qid in first["qids"] if qid not in second["qids"]][:7]
    qids_b = [qid for qid in second["qids"] if qid not in first["qids"]][:7]
    report = matcher.match_leak([bank.get(qid).text for qid in qids_a + qids_b])
    assert report.ranking[:2] == [(first["paper_id"], 7), (second["paper_id"], 7)]
    assert report.mixed
    explained = matcher.explain_top_papers(report)
    assert [v.position for v in explained[second["paper_id"]]] == list(range(8, 15))


def test_rephrased(exam):
    bank, papers, matcher = exam
    paper = papers[0]
    question = next(bank.get(qid) for qid in paper["qids"] if "Calculate" in bank.get(qid).text)
    text = re.sub(r"^\[.*?\] | \(item \d+\)\.", "", question.text)
    text = text.replace("Calculate", "Work out").upper() + "?!"
    report = matcher.match_leak([text])
    verdict = report.verdicts[0]
    assert (verdict.verdict, verdict.qid, verdict.number_overlap) == ("rephrased", question.qid, 1.0)
    assert (paper["paper_id"], 1) in report.ranking


@pytest.mark.parametrize("change_both", [False, True])
def test_near_miss(exam, change_both):
    bank, papers, matcher = exam
    question = bank.get(papers[0]["qids"][0])
    first, second = question.facts
    near = question.text.replace(first, "1009 m^2", 1)
    if change_both:
        near = near.replace(second, "1019 m^2", 1)
    report = matcher.match_leak([near])
    verdict = report.verdicts[0]
    assert (verdict.verdict, verdict.qid, verdict.in_papers) == ("near-miss", question.qid, True)
    if change_both:
        assert verdict.number_overlap == 0.0
    assert report.ranking == sorted((paper["paper_id"], 0) for paper in papers)
    assert not any(matcher.explain_top_papers(report).values())


def test_nonmatching_verdicts(exam):
    bank, papers, matcher = exam
    first = bank.get(papers[0]["qids"][0]).facts[0]
    fabricated = "Estimate the speed using 1009 m^2 and 1019 m^2."
    doubtful = f"Estimate the speed using only {first}."
    report = matcher.match_leak([fabricated, "Who wrote Hamlet?", doubtful])
    assert [v.verdict for v in report.verdicts] == ["fabricated", "unmatched", "doubtful"]
    assert report.best is None
    assert report.best_count == 0


def test_ambiguous(exam):
    bank, _, _ = exam
    original = bank.questions[0]
    duplicate = replace(original, qid="duplicate")
    matcher = LeakMatcher(Bank([original, duplicate]), [])
    exact = matcher.match_question(original.text)
    assert exact.verdict == "ambiguous"
    assert exact.qid is None
    assert {qid for qid, _ in exact.candidates} == {original.qid, duplicate.qid}
    reworded = re.sub(r" \(item \d+\)\.", "?", original.text)
    assert matcher.match_question(reworded).verdict == "ambiguous"


def test_split_and_normalise():
    leak = "  1. Calculate 18.5 kg.\n    and 5 kg.\nA) 19\n(b) 23.5\n\nQ.2 Explain.\nQ3) Compare.\n"
    assert split_leak(leak) == ["1. Calculate 18.5 kg. and 5 kg.", "Q.2 Explain.", "Q3) Compare."]
    assert split_leak("First\n\nSecond\nD) option") == ["First", "Second"]
    assert normalise("  (a) Ｃalculate: １８.５ kg, please?!  ") == "calculate 18.5 kg please"
    assert normalise("Q1) [Physics] Work out 18.5.") == "physics work out 18.5"
    assert numbers("Q.1 [Topic 5] Given 18.5 m^2 and 18.5 m² (item 26).") == ("18.5", "18.5")
    assert numbers("Given .5kg and 18.5kg.") == (".5", "18.5")


def test_empty_leak(exam):
    _, _, matcher = exam
    report = matcher.match_leak("\n \t\n")
    assert (report.total, report.best, report.best_count, report.next_best_count) == (0, None, 0, 0)
    assert report.verdicts == []
    assert report.summary == "no committed paper matches"
    assert not report.mixed


def test_cli(exam, tmp_path):
    bank, papers, _ = exam
    paper = papers[0]
    leak_path = tmp_path / "leak.txt"
    papers_path = tmp_path / "papers.json"
    leak_path.write_text("\n".join(bank.get(qid).text for qid in paper["qids"][:14]), encoding="utf-8")
    papers_path.write_text(json.dumps(papers), encoding="utf-8")
    output = subprocess.run(  # noqa: S603 - fixed local module and test-generated paths
        [sys.executable, "-m", "ghostpaper.attribution", str(leak_path), "--papers", str(papers_path)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    assert output[0].startswith(f"fits {paper['paper_id']}: 14 of 14 questions; next best ")
    assert output[2] == f"{paper['paper_id']}  14"
    assert output[8] == f"1  confirmed  {paper['qids'][0]}  1.000"
