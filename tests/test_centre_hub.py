"""Run one exam through the operator's page, using only the centre's folder."""

import json
from datetime import UTC, datetime
from shutil import copytree

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from ghostpaper.board.accepted import AcceptedRecords
from ghostpaper.board.app import app as board_app
from ghostpaper.board.keys import KeyRegistry
from ghostpaper.exam_folder import CONTINGENCY_SLOT, MAIN_SLOT, load_board, load_holders
from ghostpaper.hub.app import app as hub_app
from ghostpaper.hub.centre import Centre, board_address, read_release
from ghostpaper.hub.operator import create_operator_app
from ghostpaper.hub.serve import serve
from ghostpaper.integrity.audit import AuditLog
from ghostpaper.profile import load_profile
from ghostpaper.release.code import code_to_words, encode_code
from ghostpaper.release.shares import combine, encode_shares
from ghostpaper.setup import setup
from ghostpaper.terminal.exam import create_app

PORT = 8003
ORIGIN = f"http://127.0.0.1:{PORT}"
CANDIDATE = "C002-001"


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    folder = tmp_path_factory.mktemp("setup") / "exam"
    return folder, setup(folder, centres=2, candidates=2, starts_at=datetime(2026, 12, 20, 10, tzinfo=UTC))


@pytest.fixture
def exam(prepared, tmp_path):
    folder, pins = prepared
    return copytree(folder, tmp_path / "exam"), list(pins["C002"])


@pytest.fixture(autouse=True)
def restore_apps():
    saved = [(app.state, dict(app.state._state)) for app in (hub_app, board_app)]
    yield
    for state, values in saved:
        state._state.clear()
        state._state.update(values)


def release(folder, slot=MAIN_SLOT):
    """Return the release as the desk shows it: the message in hex and the words."""
    profile, board = load_profile(), load_board(folder)
    holders = load_holders(folder)
    shares = [holder.shares[slot] for holder in holders[:3] + holders[5:7]]
    exam = board.info.exam
    secret = combine(shares, board.share_hashes[slot], exam, slot, profile)
    message = encode_shares(shares, exam=exam, slot=slot, profile=profile)
    return message.hex(), " ".join(code_to_words(encode_code(secret, exam, slot)))


def operator(folder, **options):
    centre = Centre(folder / "centres" / "C002", hub_app, **options)
    app = create_operator_app(centre, PORT)
    return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})


def terminal(folder):
    key = (folder / "terminals" / "C002" / f"{CANDIDATE}.key").read_bytes()
    hub = TestClient(hub_app)

    def send(_, path, body):
        response = hub.post(path, json=body)
        return response.status_code, response.json()

    return TestClient(create_app(CANDIDATE, Ed25519PrivateKey.from_private_bytes(key), "hub", send=send))


def test_one_exam_from_unlock_to_the_board(exam, tmp_path):
    folder, pins = exam
    registry = KeyRegistry.load(folder / "board" / "keys.json")
    board_app.state.hub_keys, board_app.state.terminal_keys = registry.hubs, registry.terminals
    board_app.state.slots = {MAIN_SLOT}
    board_app.state.audit = AuditLog(tmp_path / "audit.jsonl")
    board_app.state.accepted = AcceptedRecords(tmp_path / "accepted.sqlite")
    message, _ = release(folder)

    with serve(board_app) as address:
        page = operator(folder, board=f"http://{address}")
        candidate = terminal(folder)
        assert "Unlock the paper first" in page.get("/").text
        waiting = candidate.get("/", headers={"Accept": "text/html"})
        assert waiting.status_code == 503 and "Try again" in waiting.text

        for step in ("start", "close", "send"):
            assert page.post(f"/{step}").status_code == 400
        refused = page.post("/unlock", json={"release": message, "pins": [pins[0], "wrong"]})
        assert refused.status_code == 400 and "PIN" in refused.json()["detail"]
        assert page.get("/status").json()["step"] == "locked"

        assert page.post("/unlock", json={"release": message, "pins": pins}).json()["step"] == "unlocked"
        assert candidate.get("/").status_code == 503  # open, but the exam has not started
        assert page.post("/start").json()["step"] == "running"
        assert "Question 90" in candidate.get("/").text
        assert candidate.post("/submit", json={"answers": {}}).status_code == 200
        assert page.get("/status").json()["submitted"] == 1

        closed = page.post("/close").json()
        assert (closed["step"], len(bytes.fromhex(closed["close_record"]))) == ("closed", 108)
        assert "accepted by the board" in page.post("/send").json()["sent"]
        assert "accepted by the board" in page.get("/").text

    events = [json.loads(line) for line in (folder / "centres/C002/translog.jsonl").read_text().splitlines()]
    kinds = [event["type"] for event in events]
    assert [kind for kind in kinds if kind != "attestation_result"] == [
        "r_accepted",
        "r_accepted",
        "unlock",
        "answers_committed",
    ]


def test_restart_continues_the_exam_and_keeps_the_upload(exam):
    folder, pins = exam
    message, words = release(folder)
    page = operator(folder)
    page.post("/unlock", json={"release": message, "pins": pins})
    page.post("/start")
    assert terminal(folder).post("/submit", json={"answers": {}}).status_code == 200

    page = operator(folder)
    assert "An exam was interrupted" in page.get("/").text
    assert page.post("/unlock", json={"release": words, "pins": pins}).status_code == 200
    assert page.post("/start").json()["submitted"] == 1
    record = page.post("/close").json()["close_record"]

    page = operator(folder, board="http://127.0.0.1:9")
    status = page.get("/status").json()
    assert (status["step"], status["submitted"], status["close_record"]) == ("closed", 1, record)
    assert "cannot reach the board" in page.post("/send").json()["detail"]
    assert page.post("/unlock", json={"release": words, "pins": pins}).status_code == 400


def test_restart_keeps_the_delay_after_wrong_pins(exam):
    folder, pins = exam
    message, _ = release(folder)
    page = operator(folder)
    for _ in range(3):
        wrong = page.post("/unlock", json={"release": message, "pins": [pins[0], "wrong"]})
        assert wrong.json()["detail"] == "PIN verification failed"

    page = operator(folder)
    early = page.post("/unlock", json={"release": message, "pins": pins})
    assert early.status_code == 400 and "try again in" in early.json()["detail"]
    assert page.get("/status").json()["step"] == "locked"
    log = (folder / "centres/C002/audit.jsonl").read_text()
    assert log.count('"wrong"') == 3 and not any(pin in log for pin in pins)


def test_contingency_release_opens_the_reserve_paper(exam):
    folder, pins = exam
    _, words = release(folder, CONTINGENCY_SLOT)
    page = operator(folder)
    assert page.post("/unlock", json={"release": words, "pins": pins}).json()["slot"] == CONTINGENCY_SLOT
    assert "reserve paper" in page.get("/").text


def test_operator_page_marks_the_current_step(exam):
    folder, pins = exam
    message, _ = release(folder)
    page = operator(folder)
    text = page.get("/").text
    assert 'class="header-context">Exam centre › Exam VTX14 › Centre C002</span>' in text
    assert '<li aria-current="step">1. Unlock the paper</li>' in text
    assert '<section class="sheet" aria-current="step">' in text
    assert "<h2>1. Unlock the paper</h2>" in text
    assert text.count('<details class="state-locked">') == 3
    assert text.count('<button class="primary"') == 1

    assert page.post("/unlock", json={"release": message, "pins": pins}).status_code == 200
    current = (
        page.get("/")
        .text.split('<section class="sheet" aria-current="step">', 1)[1]
        .split("</section>", 1)[0]
    )
    assert '<button class="primary" data-action="start">Start</button>' in current


def test_operator_word_entry_and_native_fallback(exam):
    folder, pins = exam
    message, _ = release(folder)
    page = operator(folder)
    text = page.get("/").text
    assert '<div id="guided-entry" hidden>' in text
    assert '<p id="release-field">' in text
    assert '<textarea name="release"' in text
    assert "Paste the release message instead" in text
    headings = [text.index(f"Words {first}–{last}") for first, last in [(1, 4), (5, 8), (9, 12), (13, 17)]]
    assert headings == sorted(headings)
    assert all(f'aria-label="Word {slot}, empty"' in text for slot in range(1, 18))
    assert text.count('class="word-tile"') == 17

    form = {"release": message, "first": pins[0], "second": pins[1]}
    assert page.post("/", data=form, headers={"Origin": "http://evil.example"}).status_code == 403
    reply = page.post("/", data=form, follow_redirects=False)
    assert (reply.status_code, reply.headers["location"]) == (303, "/")
    assert page.get("/status").json()["step"] == "unlocked"


def test_operator_serves_the_release_word_list(exam):
    page = operator(exam[0])
    response = page.get("/words.txt")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/plain; charset=utf-8"
    words = response.text.splitlines()
    assert len(words) == len(set(words)) == 2048
    assert len({word[:4] for word in words}) == 2048
    style = page.get("/style.css")
    for header in ("content-security-policy", "cache-control"):
        assert response.headers[header] == style.headers[header]
    assert page.get("/words.txt", headers={"Host": "evil.example"}).status_code == 403


def test_operator_page_refuses_other_sites(exam):
    page = operator(exam[0])
    assert page.get("/", headers={"Host": "evil.example"}).status_code == 403
    assert page.post("/start", headers={"Origin": "http://evil.example"}).status_code == 403
    del page.headers["Origin"]
    assert page.post("/start").status_code == 403
    assert page.get("/style.css").status_code == 200


def test_release_text_and_board_address():
    message = bytes((1, 2, 3, 4, 1)) + b"rest"
    for text in (message.hex(), message.hex(" ", 4) + "\n", "AQIDBAFyZXN0"):
        assert read_release(text) == (1, message, False)
    for text in ("", "only three words", "not a release!"):
        with pytest.raises(ValueError, match="17 words"):
            read_release(text)
    board_address("https://board.example")
    for url in ("http://board.example", "board.example", "file:///etc/passwd"):
        with pytest.raises(ValueError, match="board address"):
            board_address(url)
