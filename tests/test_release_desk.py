"""Release desk: quorum, start time, saved state and the local page."""

import json
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from ghostpaper.exam_folder import SLOTS, ExamInfo, holder_name
from ghostpaper.integrity.commitment import commit, save_commitment
from ghostpaper.profile import load_profile
from ghostpaper.release.code import decode_code, words_to_code
from ghostpaper.release.desk import MAIN, ReleaseDesk, create_app
from ghostpaper.release.shares import combine, deal, decode_shares

PROFILE = load_profile()
START = datetime.fromisoformat("2026-12-11T09:00:00+05:30")
TRUSTEES = [f"trustee-{index}" for index in (1, 3, 5)]
TIMES = ["time-service-1", "time-service-3"]
ORIGIN = {"origin": "http://127.0.0.1:8070"}


@pytest.fixture
def exam(tmp_path):
    (tmp_path / "board").mkdir()
    (tmp_path / "holders").mkdir()
    ExamInfo("VTX14", 5, START).save(tmp_path / "exam.json")
    papers = [{"paper_id": "P1", "kind": "main", "qids": ["Q1"]}]
    assignments = [{"centre_id": "C001", "paper_id": "P1", "version": 1}]
    save_commitment(commit(assignments, papers), tmp_path / "board/commitment.json")
    shares, hashes = {}, {}
    for slot in SLOTS:
        _, trustees, time_services, hashes[slot] = deal(PROFILE, "VTX14", slot)
        for share in trustees + time_services:
            shares.setdefault((share.group, share.index), {})[slot] = share.value.hex()
    for name, data in (
        ("papers", papers),
        ("assignments", assignments),
        ("contingency", {}),
        ("share-hashes", hashes),
    ):
        (tmp_path / f"board/{name}.json").write_text(json.dumps(data))
    for (group, index), values in shares.items():
        data = {"group": group, "index": index, "shares": values}
        (tmp_path / f"holders/{holder_name(group, index)}.json").write_text(json.dumps(data))
    return tmp_path


def events(desk):
    return [json.loads(desk.translog.entry(index)) for index in range(desk.translog.size)]


def test_release_needs_both_groups_and_the_start_time(exam):
    clock = [START - timedelta(seconds=1)]
    desk = ReleaseDesk(exam, now=lambda: clock[0])
    for name in TRUSTEES:
        desk.release(MAIN, name)
    with pytest.raises(ValueError, match="time-service-1 refuses: the exam starts at 11 Dec 2026 09:00"):
        desk.release(MAIN, TIMES[0])
    clock[0] = START
    desk.release(MAIN, TIMES[0])
    assert desk.published(MAIN) is None
    assert events(desk) == []

    desk = ReleaseDesk(exam, now=lambda: clock[0])  # restarted: approvals are on disk
    desk.release(MAIN, TIMES[1])
    published = desk.published(MAIN)
    assert published.size == 92
    shares = decode_shares(bytes.fromhex(published.message), exam="VTX14", slot=1, profile=PROFILE)
    R = combine(shares, desk.board.share_hashes[1], "VTX14", 1, PROFILE)
    assert decode_code(words_to_code(published.words))[1:] == (1, R)

    desk.release(MAIN, "trustee-2")  # a late approval changes nothing
    assert desk.published(MAIN) == published
    (event,) = events(desk)
    assert (event["type"], event["data"]["trustees"], event["data"]["time_services"]) == (
        "shares_published",
        3,
        2,
    )
    saved = (exam / "release.json").read_text() + desk.translog.path.read_text()
    assert not any(
        value in saved
        for holder in desk.holders.values()
        for value in (share.value.hex() for share in holder.shares.values())
    )


def test_contingency_release_is_separate_and_names_the_centre(exam):
    desk = ReleaseDesk(exam, now=lambda: START)
    for centre in ("0", "6", "x", ""):
        with pytest.raises(ValueError, match="1 to 5"):
            desk.open_contingency(centre)
    desk.open_contingency("c002")
    for name in TRUSTEES + TIMES:
        desk.release("C002", name)
    assert desk.published(MAIN) is None
    assert decode_code(words_to_code(desk.published("C002").words))[1] == 2
    (event,) = events(desk)
    assert (event["type"], event["data"]["centre"]) == ("contingency_release", 2)


def test_wrong_share_is_refused(exam):
    desk = ReleaseDesk(exam, now=lambda: START)
    holder = desk.holders["trustee-1"]
    share = replace(holder.shares[1], value=bytes(16))
    desk.holders["trustee-1"] = replace(holder, shares={**holder.shares, 1: share})
    with pytest.raises(ValueError, match="share hash does not match for trustee 1"):
        desk.release(MAIN, "trustee-1")


def test_page(exam):
    client = TestClient(
        create_app(ReleaseDesk(exam, now=lambda: START)), base_url="http://127.0.0.1:8070", headers=ORIGIN
    )
    assert "Release my share" in client.get("/").text
    for name in TRUSTEES + TIMES:
        reply = client.post("/release", data={"release": MAIN, "holder": name})
        assert reply.status_code == 200
    assert "Message · 92 bytes" in reply.text and "read out 17 words" in reply.text
    reply = client.post("/release", data={"release": MAIN, "holder": "trustee-1"})
    assert (reply.status_code, "already released" in reply.text) == (409, True)
    assert "Reserve paper for centre C002" in client.post("/contingency", data={"centre": "C002"}).text


@pytest.mark.parametrize(
    "headers",
    [
        {"origin": "http://evil.example"},
        {"origin": "null"},
        {"host": "evil.example", "origin": "http://evil.example"},
    ],
)
def test_other_sites_cannot_post(exam, headers):
    desk = ReleaseDesk(exam, now=lambda: START)
    client = TestClient(create_app(desk), base_url="http://127.0.0.1:8070")
    data = {"release": MAIN, "holder": "trustee-1"}
    assert client.post("/release", data=data, headers=headers).status_code == 403
    assert client.post("/release", data=data).status_code == 403
    assert desk.releases == {MAIN: {}}
