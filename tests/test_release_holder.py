"""Separate holder pages send one share at a time to the release desk."""

from dataclasses import replace
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from test_release_desk import MAIN, PROFILE, START, TIMES, TRUSTEES, holder_share
from test_release_desk import exam as exam

from ghostpaper.exam_folder import load_holder
from ghostpaper.release import desk, holder
from ghostpaper.release.shares import _share_hash, decode_shares, encode_shares

ADDRESS = "http://127.0.0.1:8071"
ORIGIN = {"origin": ADDRESS}


def holder_client(exam, name, send, now=lambda: START):
    own = load_holder(exam / f"holders/{name}.json")
    return TestClient(holder.create_app(own, send=send, now=now), base_url=ADDRESS, headers=ORIGIN)


def test_holder_page_shows_only_its_own_fingerprints(exam):
    state = desk.ReleaseDesk(exam, now=lambda: START)
    state.open_contingency("C002")
    state.approve(MAIN, holder_share(exam, "trustee-2"))
    client = TestClient(desk.create_app(state), base_url=holder.DEFAULT_DESK)
    page = holder_client(exam, "trustee-1", lambda path: client.get(path).json()).get("/")
    assert page.status_code == 200
    assert "trustee-1 · Trustee" in page.text
    assert 'class="header-context">Trustee › Exam VTX14 › trustee-1</span>' in page.text
    assert "VTX14" in page.text and "11 Dec 2026 09:00" in page.text
    assert 'value="main"' in page.text and 'value="C002"' in page.text
    assert page.text.count('<button class="primary" name="release"') == 2
    assert "1 of 3 trustees, 0 of 2 time services" in page.text
    release = PROFILE.release
    threshold = release.trustee_threshold + release.time_service_threshold
    assert page.text.count('class="approval-ring"') == 2
    assert page.text.count('class="approval-segment approved"') == 1
    assert page.text.count('class="approval-segment pending"') == 2 * threshold - 1
    for slot in (1, 2):
        own = holder_share(exam, "trustee-1", slot)
        other = holder_share(exam, "trustee-2", slot)
        assert _share_hash(own, "VTX14", slot)[:8] in page.text
        assert _share_hash(other, "VTX14", slot)[:8] not in page.text
        assert own.value.hex() not in page.text and other.value.hex() not in page.text
    assert "trustee-2" not in page.text


def test_approval_sends_only_one_share_and_desk_needs_both_groups(exam):
    state = desk.ReleaseDesk(exam, now=lambda: START)
    desk_client = TestClient(desk.create_app(state), base_url=holder.DEFAULT_DESK)
    sent = []

    def send(path, payload=None):
        if payload is None:
            return desk_client.get(path).json()
        sent.append(payload)
        return desk_client.post(path, json=payload).json()

    names = TRUSTEES + TIMES
    for index, name in enumerate(names, start=1):
        client = holder_client(exam, name, send)
        assert client.get("/").status_code == 200
        response = client.post("/approve", data={"release": MAIN})
        assert (
            response.status_code == 200
            and 'class="state-approved" role="status">Approved main papers.' in response.text
        )
        assert len(sent) == index and set(sent[-1]) == {"release", "share"}
        assert sent[-1]["release"] == MAIN
        assert decode_shares(bytes.fromhex(sent[-1]["share"]), exam="VTX14", slot=1, profile=PROFILE) == [
            holder_share(exam, name)
        ]
        page = desk_client.get("/").text
        assert ("Message · 92 bytes" in page) == (index == 5)
        assert ("Read out 17 words" in page) == (index == 5)
    assert desk_client.get("/status").json()["releases"][MAIN] == {"approved": names, "published": True}


def test_time_service_refuses_early_without_contacting_desk(exam):
    def send(path):
        assert path == "/status"
        return {"exam": "VTX14", "starts_at": START.isoformat(), "releases": {MAIN: {}}}

    with holder_client(exam, TIMES[0], send, now=lambda: START - timedelta(seconds=1)) as client:
        page = client.get("/")
        assert page.status_code == 200
        assert 'class="header-context">Time service › Exam VTX14 › time-service-1</span>' in page.text
        assert 'class="state-locked">Locked until 11 Dec 2026 09:00' in page.text
        assert 'name="release" value="main" disabled' in page.text
        response = client.post("/approve", data={"release": MAIN})
    assert response.status_code == 409
    assert 'class="state-refused" role="alert"' in response.text
    assert "time-service-1 refuses: the exam starts at 11 Dec 2026 09:00" in response.text


def test_holder_reports_unreachable_desk(exam):
    def send(path):
        raise ConnectionRefusedError

    response = holder_client(exam, TRUSTEES[0], send).get("/")
    assert response.status_code == 503
    assert "The release desk is unavailable." in response.text


def test_desk_starts_without_holder_files_and_checks_the_hash(exam):
    share = holder_share(exam, "trustee-1")
    (exam / "holders").rename(exam / "offline-holders")
    state = desk.ReleaseDesk(exam, now=lambda: START)
    client = TestClient(desk.create_app(state), base_url=holder.DEFAULT_DESK)

    def approve(entry):
        encoded = encode_shares([entry], exam="VTX14", slot=1, profile=PROFILE).hex()
        return client.post("/approve", json={"release": MAIN, "share": encoded}, headers=ORIGIN)

    response = approve(replace(share, value=bytes(16)))
    assert response.status_code == 409
    assert response.json() == {"reason": "share does not match the published hash"}
    assert approve(share).json() == {"ok": True}


@pytest.mark.parametrize("content_type", ["text/plain", "application/x-www-form-urlencoded"])
@pytest.mark.parametrize("origin", ["http://evil.example", ADDRESS, None])
def test_approval_requires_json(exam, content_type, origin):
    state = desk.ReleaseDesk(exam, now=lambda: START)
    client = TestClient(desk.create_app(state), base_url=holder.DEFAULT_DESK)
    headers = {"content-type": content_type}
    if origin is not None:
        headers["origin"] = origin
    assert client.post("/approve", content="release=main", headers=headers).status_code == 403
    assert state.releases == {MAIN: {}}
