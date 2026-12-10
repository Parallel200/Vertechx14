import json

import benchmark
import pytest


def test_seal_reports_every_case():
    rows = benchmark.benchmark_seal(required=3, national=5, stretch=7)
    assert [row["Centres"] for row in rows] == [3, 3, 5, 7, 5]
    assert all(row["Package KB (mean)"] > row["Paper KB (mean)"] for row in rows)


def test_release_message_is_the_same_size_and_opens_every_package():
    rows = benchmark.benchmark_release(required=2, national=4, stretch=20)
    assert [row["Centres that opened their paper"] for row in rows] == [2, 4, 20]
    assert {(row["Share message bytes"], row["Release code bytes"]) for row in rows} == {(92, 23)}


def test_papers_pass_the_gate():
    rows = benchmark.benchmark_papers(required=2, national=4, seeds=1)
    assert [(row["Centre papers"], row["Gate"]) for row in rows] == [(2, "pass"), (4, "pass"), (4, "pass")]


def test_records_cover_every_answer_sheet():
    rows = benchmark.benchmark_records(required=(2, 5), national=(3, 10))
    assert [(row["Centres"], row["Answer sheets"]) for row in rows] == [(2, 5), (3, 10)]


def test_hub_serves_every_candidate(tmp_path):
    rows = benchmark.benchmark_hub(sizes=(4,), windows=(0,), clients=2, disk=tmp_path)
    assert [(row["Operation"], row["Attempts"], row["Errors"]) for row in rows] == [
        ("Open the exam", 4, 0),
        ("Submit answers", 4, 0),
    ]


def test_whole_paper_leaks_are_traced():
    rows = benchmark.benchmark_leaks(required=2, national=3, sizes=(90,), leaks=2)
    assert [(row["Centre papers"], row["Wording"], row["Traced"]) for row in rows] == [
        (2, "exact", 2),
        (2, "reworded", 2),
        (3, "exact", 2),
        (3, "reworded", 2),
    ]


def test_results_merge_and_render(tmp_path, monkeypatch):
    monkeypatch.setitem(benchmark.PARTS, "seal", ("Sealing", lambda: [{"Centres": 5400}]))
    monkeypatch.setitem(
        benchmark.PARTS,
        "unlock",
        ("Unlocking", lambda: benchmark.benchmark_unlock(combine_runs=5, unlock_runs=2)),
    )
    benchmark.main(["seal", "--out", str(tmp_path)])
    benchmark.main(["unlock", "--out", str(tmp_path)])
    results = json.loads((tmp_path / "benchmark.json").read_text())
    assert results.keys() == {"seal", "unlock"}
    assert results["seal"]["machine"]["threads"] > 0
    report = (tmp_path / "benchmark.md").read_text()
    assert "| 5,400 |" in report
    assert "Full unlock from shares" in report


def test_unknown_part_is_rejected():
    with pytest.raises(SystemExit):
        benchmark.main(["nonsense"])
