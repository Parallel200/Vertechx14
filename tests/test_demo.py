"""Exercise the offline demo with the real proof pipeline."""

import re
import sys
from html import unescape

import pytest
from fastapi.testclient import TestClient

from ghostpaper.demo.app import create_app
from ghostpaper.demo.scenario import build_scenario


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    directory = tmp_path_factory.mktemp("demo")
    return directory, build_scenario(directory, papers=8)


def test_demo_pages(demo):
    _, scenario = demo
    expectations = {
        "/": ("Release console", "Terminal and upload check", "Attribution", "Fairness", "Transparency log"),
        "/release": ("Threshold met", "Threshold short", "92 of 200 bytes", "17 words", "time service 2"),
        "/exam": (
            "accepted",
            "rejected",
            scenario.exam["edited"]["reason"],
            "108 bytes",
            "shuffled questions",
        ),
        "/exam?edit=1": ('id="edited"', "Merkle root mismatch"),
        "/attribution": (
            "fits committed paper",
            "no reliable match",
            "Confidence",
            "Ranked alternatives",
            "Per-question verdicts",
            "Answer-key sample",
        ),
        "/fairness": ("PASS", "FAIL", "deliberate failure", "spread", "0.5"),
        "/log": (
            "Checkpoint size",
            str(scenario.log["size"]),
            "Checkpoint root",
            scenario.log["root"],
            "valid",
            "upload_accepted",
            "upload_rejected",
            "external",
        ),
    }
    with TestClient(create_app(scenario=scenario)) as client:
        for route, facts in expectations.items():
            response = client.get(route)
            assert response.status_code == 200
            missing = [fact for fact in facts if fact not in unescape(response.text)]
            assert not missing, (route, missing)
            assert not re.search(r"\b(?:centre\s+)?C?\d{1,5}\s+leaked\b", response.text, re.IGNORECASE)
            if route == "/fairness":
                assert "<svg" in response.text or "<table" in response.text
        css = client.get("/static/demo.css")
        assert css.status_code == 200
        assert css.headers["content-type"].startswith("text/css")


def test_scenario_proofs_and_seeded_results(demo, tmp_path):
    _, scenario = demo
    other = build_scenario(tmp_path, papers=8)
    assert scenario.fairness == other.fairness
    assert scenario.attribution == other.attribution
    assert scenario.release["cases"] == other.release["cases"]
    assert [case["unlocked"] for case in scenario.release["cases"]] == [True, False, False]
    assert len(scenario.release["words"]) == 17
    assert scenario.exam["honest"]["accepted"]
    assert not scenario.exam["edited"]["accepted"]
    assert "Merkle root mismatch" in scenario.exam["edited"]["reason"]
    assert [report["passed"] for report in scenario.fairness] == [True, True, True, False]
    assert scenario.log["valid"]
    assert sorted(scenario.log["signers"].values()) == ["external", "internal", "internal"]


def test_configured_snapshot_with_no_matplotlib(demo, monkeypatch):
    directory, _ = demo
    monkeypatch.setenv("GHOSTPAPER_DEMO_DIR", str(directory))
    monkeypatch.setitem(sys.modules, "matplotlib", None)
    with TestClient(create_app()) as client:
        response = client.get("/fairness")
        assert response.status_code == 200
        assert "<table" in response.text
        assert "<svg" not in response.text
        assert "PASS" in response.text and "FAIL" in response.text
