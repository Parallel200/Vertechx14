from dataclasses import replace

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from starlette.datastructures import State
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from ghostpaper.board.app import app
from ghostpaper.board.limits import REJECTED_PER_WINDOW, WINDOW_SECONDS, UploadLimiter
from ghostpaper.integrity.audit import AuditLog, read_events
from ghostpaper.profile import load_profile
from ghostpaper.release.attempts import MAX_DELAY, PinAttempts, delay_after
from ghostpaper.release.shares import deal
from ghostpaper.release.unlock import HubState, unlock_with_release
from ghostpaper.sealing.keys import generate_board_key, generate_device_key
from ghostpaper.sealing.package import seal

PINS, WRONG = ("1379", "8264"), ("1379", "0000")
PROXY = "172.30.0.130"


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def hub(tmp_path, clock):
    """Return a function that opens the paper, the hub state and a way to restart the hub."""
    R, *_ = deal(load_profile(), "VTX14", 1)
    board_key, device_key = generate_board_key(), generate_device_key()
    package, manifest = seal(
        b"paper",
        R=R,
        device_pub=device_key.public_key(),
        exam="VTX14",
        slot=1,
        centre=42,
        version=1,
        board_key=board_key,
    )
    hasher = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
    hashes = (hasher.hash(PINS[0]), hasher.hash(PINS[1]))

    def start() -> HubState:
        attempts = PinAttempts(tmp_path / "pins.sqlite", AuditLog(tmp_path / "hub.jsonl"), clock)
        return HubState(42, device_key, board_key.public_key(), hashes, attempts)

    def open_paper(state: HubState, pins: tuple[str, ...]) -> bytes:
        return unlock_with_release(package, manifest, R, hub=state, pins=pins)

    return start, open_paper


def fail(open_paper, state, times):
    for _ in range(times):
        with pytest.raises(ValueError, match="PIN verification failed"):
            open_paper(state, WRONG)


def test_delay_grows_to_a_limit():
    assert [delay_after(failures) for failures in range(9)] == [0, 0, 0, 5, 10, 20, 40, 60, 60]
    assert delay_after(10**6) == MAX_DELAY


def test_wrong_pins_wait_and_then_the_right_pins_open(hub, clock):
    start, open_paper = hub
    state = start()
    fail(open_paper, state, 3)
    with pytest.raises(ValueError, match="try again in 5 s"):
        open_paper(state, PINS)  # even the right PINs wait
    clock.now += 4
    with pytest.raises(ValueError, match="try again in 1 s"):
        open_paper(state, WRONG)  # does not extend the wait
    clock.now += 1
    assert open_paper(state, PINS) == b"paper"
    fail(open_paper, state, 2)  # the count started again
    assert open_paper(state, PINS) == b"paper"


def test_a_restart_keeps_the_delay(hub):
    start, open_paper = hub
    fail(open_paper, start(), 3)
    with pytest.raises(ValueError, match="try again in 5 s"):
        open_paper(start(), PINS)


def test_a_centre_is_never_locked_out(hub, clock):
    start, open_paper = hub
    state = start()
    for _ in range(50):
        fail(open_paper, state, 1)
        clock.now += MAX_DELAY
    assert open_paper(state, PINS) == b"paper"


def test_clock_set_back_waits_only_once(hub, clock):
    start, open_paper = hub
    state = start()
    fail(open_paper, state, 3)
    clock.now -= 900
    with pytest.raises(ValueError, match="try again in 5 s"):
        open_paper(state, PINS)
    clock.now += 5
    assert open_paper(state, PINS) == b"paper"


def test_attempts_are_logged_without_the_pins(hub, tmp_path):
    start, open_paper = hub
    state = start()
    assert open_paper(state, PINS) == b"paper"
    fail(open_paper, state, 3)
    with pytest.raises(ValueError, match="try again"):
        open_paper(state, WRONG)
    events = read_events(tmp_path / "hub.jsonl")
    assert [event["result"] for event in events] == ["accepted", "wrong", "wrong", "wrong", "refused"]
    assert all(event["centre"] == 42 for event in events)
    for entry in events:
        assert entry.keys() <= {"event", "time", "centre", "result", "failures", "retry_after_seconds"}


def test_both_pins_are_checked_whichever_is_wrong(hub, monkeypatch):
    start, open_paper = hub
    checked = []
    verify = PasswordHasher.verify
    monkeypatch.setattr(
        PasswordHasher, "verify", lambda self, *args: checked.append(args[1]) or verify(self, *args)
    )
    with pytest.raises(ValueError, match="PIN verification failed"):
        open_paper(replace(start(), pin_attempts=None), ("0000", "1111"))
    assert checked == ["0000", "1111"]


@pytest.fixture
def board(tmp_path, monkeypatch, clock):
    state = State({"audit": AuditLog(tmp_path / "audit.jsonl"), "upload_limiter": UploadLimiter(clock)})
    monkeypatch.setattr(app, "state", state)
    return ProxyHeadersMiddleware(app, trusted_hosts=PROXY)


def bad_upload(client: TestClient, sender: str) -> int:
    return client.post("/uploads", content=b"{", headers={"X-Forwarded-For": sender}).status_code


def test_rejected_uploads_are_limited_per_client(board, tmp_path, clock):
    proxy = TestClient(board, client=(PROXY, 1))
    assert {bad_upload(proxy, "203.0.113.7") for _ in range(REJECTED_PER_WINDOW)} == {422}
    refused = proxy.post("/uploads", content=b"{", headers={"X-Forwarded-For": "203.0.113.7"})
    assert refused.status_code == 429
    assert 0 < int(refused.headers["Retry-After"]) <= WINDOW_SECONDS + 1
    assert len(read_events(tmp_path / "audit.jsonl")) == REJECTED_PER_WINDOW
    assert bad_upload(proxy, "203.0.113.8") == 422  # another client is not affected
    clock.now += WINDOW_SECONDS
    assert bad_upload(proxy, "203.0.113.7") == 422


def test_only_the_proxy_may_name_the_client(board):
    direct = TestClient(board, client=("198.51.100.9", 1))
    statuses = [bad_upload(direct, f"203.0.113.{number}") for number in range(REJECTED_PER_WINDOW + 1)]
    assert statuses[-1] == 429


def test_every_centre_can_upload_once(clock):
    limiter = UploadLimiter(clock)
    assert not any(limiter.retry_after("203.0.113.1") for _ in range(5400))  # all behind one address
    for centre in range(5400):  # even if every centre's first try is rejected
        host = f"10.0.{centre // 256}.{centre % 256}"
        assert limiter.retry_after(host) == 0
        limiter.rejected(host)


def test_ipv6_clients_are_grouped_by_network(clock):
    limiter = UploadLimiter(clock)
    for number in range(REJECTED_PER_WINDOW):
        assert limiter.retry_after(f"2001:db8:0:1::{number + 1:x}") == 0
        limiter.rejected(f"2001:db8:0:1::{number + 1:x}")
    assert limiter.retry_after("2001:db8:0:1:ffff::1") > 0
    assert limiter.retry_after("2001:db8:0:2::1") == 0
