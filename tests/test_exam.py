import json
import re
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from shutil import copytree
from threading import Barrier
from time import sleep

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from ghostpaper.bank import make_bank
from ghostpaper.exam_paper import decode_paper, encode_paper
from ghostpaper.hub.app import app as hub_app
from ghostpaper.hub.exam import ExamSession
from ghostpaper.hub.terminals import TerminalGate
from ghostpaper.integrity import merkle_root
from ghostpaper.integrity.close_record import RECORD_SIZE, sheet_leaf, verify_record
from ghostpaper.release.shares import exam_tag
from ghostpaper.sealing.terminals import approve_terminal
from ghostpaper.terminal.exam import DIRECTORY, create_app, sign_sheet

DEMO_CSS = DIRECTORY.parent / "demo" / "static" / "demo.css"
TERMINAL_CSS = DIRECTORY / "static" / "style.css"

CANDIDATE = "C042-001"
BANK = make_bank(0)
QIDS = [question.qid for topic in range(10) for question in BANK.by_topic(topic)[:9]]


@pytest.fixture
def terminal_key():
    return Ed25519PrivateKey.generate()


@pytest.fixture
def hub_key():
    return Ed25519PrivateKey.generate()


@pytest.fixture
def make_session(tmp_path, terminal_key, hub_key):
    def make(**changes):
        options = {
            "exam": "VTX14",
            "slot": 1,
            "centre": 42,
            "paper": encode_paper(BANK, "P0042", 1, QIDS),
            "terminals": {CANDIDATE: terminal_key.public_key(), "C042-002": terminal_key.public_key()},
            "hub_key": hub_key,
        }
        return ExamSession(tmp_path / "answers.sqlite", **(options | changes))

    return make


@pytest.fixture
def session(make_session):
    return make_session()


def signed(session, key, candidate=CANDIDATE, answers=None, **changes):
    body = sign_sheet(session.paper_for(candidate) | changes, answers or {QIDS[0]: "B"}, key)
    return candidate, b64decode(body["sheet"]), b64decode(body["signature"])


def test_sealed_paper_has_no_answers():
    paper = encode_paper(BANK, "P0042", 1, QIDS)
    assert [set(question) for question in decode_paper(paper)["questions"]] == [
        {"qid", "text", "options"}
    ] * 90
    with pytest.raises(ValueError, match="invalid exam paper"):
        decode_paper(b"{}")


def test_shuffle_is_per_candidate_stable_and_reversible(session, make_session):
    first, second = session.paper_for(CANDIDATE), session.paper_for("C042-002")
    assert make_session().paper_for(CANDIDATE) == first
    assert first["questions"] != second["questions"]
    for question in first["questions"]:
        options = {option["choice"]: option["text"] for option in question["options"]}
        assert tuple(options[choice] for choice in "ABCD") == BANK.get(question["qid"]).options
    assert sorted(question["qid"] for question in first["questions"]) == sorted(QIDS)


def test_only_one_signed_submission_is_kept(session, terminal_key, make_session):
    candidate, sheet, signature = signed(session, terminal_key)
    with pytest.raises(ValueError, match="terminal signature"):
        session.submit(candidate, sheet.replace(b'"B"', b'"C"'), signature)
    with pytest.raises(ValueError, match="terminal signature"):
        session.submit(*signed(session, Ed25519PrivateKey.generate()))
    session.submit(candidate, sheet, signature)
    with pytest.raises(ValueError, match="already submitted"):
        session.submit(*signed(session, terminal_key, answers={QIDS[0]: "C"}))

    reopened = make_session()
    reopened.close()
    stored = reopened.export_upload()["sheets"]
    assert [b64decode(entry["sheet"]) for entry in stored] == [sheet]


@pytest.mark.parametrize("changes", [{"slot": 2}, {"centre": 7}, {"paper_id": "P0001"}, {"version": 2}])
def test_signed_sheet_for_another_paper_is_rejected(session, terminal_key, changes):
    with pytest.raises(ValueError, match="does not match"):
        session.submit(*signed(session, terminal_key, **changes))


def test_invalid_choices_are_rejected(session, terminal_key):
    for choice in ("E", "AB", ""):
        with pytest.raises(ValueError, match="does not match"):
            session.submit(*signed(session, terminal_key, answers={QIDS[0]: choice}))


def test_close_signs_108_bytes_and_stops_submissions(session, terminal_key, hub_key):
    candidate, sheet, signature = signed(session, terminal_key)
    session.submit(candidate, sheet, signature)
    with pytest.raises(ValueError, match="still open"):
        session.export_upload()
    record = session.close(closed_at=1_800_000_000)
    assert len(record) == RECORD_SIZE == 108
    assert session.close() == record

    fields = verify_record(record, hub_key.public_key())
    assert (fields.exam_tag, fields.slot, fields.centre) == (exam_tag("VTX14"), 1, 42)
    assert (fields.count, fields.closed_at) == (1, 1_800_000_000)
    assert fields.root == merkle_root([sheet_leaf("VTX14", 1, 42, candidate, sheet)])
    with pytest.raises(ValueError, match="exam is closed"):
        session.submit(*signed(session, terminal_key, candidate="C042-002"))


def test_repeating_the_stored_sheet_succeeds(session, terminal_key):
    submission = signed(session, terminal_key)
    session.submit(*submission)
    session.submit(*submission)
    record = session.close()
    session.submit(*submission)
    with pytest.raises(ValueError, match="already submitted"):
        session.submit(*signed(session, terminal_key, answers={QIDS[0]: "C"}))
    assert session.close() == record
    assert len(session.export_upload()["sheets"]) == 1


def test_exported_upload_matches_the_record(session, terminal_key, hub_key):
    for candidate in ("C042-002", CANDIDATE):
        session.submit(*signed(session, terminal_key, candidate=candidate))
    session.close()
    upload = session.export_upload()
    fields = verify_record(b64decode(upload["close_record"]), hub_key.public_key())
    assert [entry["candidate_id"] for entry in upload["sheets"]] == [CANDIDATE, "C042-002"]

    def root(sheets):
        return merkle_root([sheet_leaf("VTX14", 1, 42, name, sheet) for name, sheet in sheets])

    sheets = [(entry["candidate_id"], b64decode(entry["sheet"])) for entry in upload["sheets"]]
    assert (fields.count, fields.root) == (2, root(sheets))
    name, sheet = sheets[1]
    assert root([sheets[0], (name, sheet.replace(b'"B"', b'"C"'))]) != fields.root


def test_any_changed_record_byte_fails(session, hub_key):
    record = session.close()
    for index in range(len(record)):
        edited = bytearray(record)
        edited[index] ^= 1
        with pytest.raises(ValueError, match="close record signature"):
            verify_record(bytes(edited), hub_key.public_key())
    with pytest.raises(ValueError, match="108 bytes"):
        verify_record(record[:-1], hub_key.public_key())


def test_database_is_tied_to_one_session(session, make_session):
    with pytest.raises(ValueError, match="different exam session"):
        make_session(slot=2)


@pytest.fixture
def make_terminal(session, terminal_key):
    """Connect a terminal to the hub app, with the shipped terminal files approved."""
    board_key = Ed25519PrivateKey.generate()
    manifest = approve_terminal(DIRECTORY, board_key)
    hub_app.state.terminal_gate = TerminalGate(board_key.public_key(), manifest, session.terminals)
    hub_app.state.exam = session
    hub = TestClient(hub_app)

    def send(address, path, body):
        response = hub.post(path, json=body)
        return response.status_code, response.json()

    def make(directory=DIRECTORY):
        return TestClient(create_app(CANDIDATE, terminal_key, "hub", directory=directory, send=send))

    yield make
    hub_app.state.terminal_gate = hub_app.state.exam = None


def test_terminal_stylesheet_matches_the_shared_stylesheet():
    assert TERMINAL_CSS.read_bytes() == DEMO_CSS.read_bytes(), (
        "copy ghostpaper/demo/static/demo.css to ghostpaper/terminal/static/style.css"
    )


def test_terminal_stylesheet_is_measured():
    manifest = approve_terminal(DIRECTORY, Ed25519PrivateKey.generate())
    assert manifest["files"]["static/style.css"] == sha256(TERMINAL_CSS.read_bytes()).hexdigest()


def test_terminal_serves_its_stylesheet(make_terminal):
    response = make_terminal().get("/style.css")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/css; charset=utf-8"
    assert response.content == TERMINAL_CSS.read_bytes()


@pytest.mark.parametrize(
    ("status", "reason"), [(503, "The exam has not started"), (403, "terminal is not registered")]
)
def test_waiting_page_shows_the_hub_reason(terminal_key, status, reason):
    def send(address, path, body):
        return status, {"detail": reason}

    terminal = TestClient(create_app(CANDIDATE, terminal_key, "hub", send=send))
    response = terminal.get("/", headers={"Accept": "text/html"})
    assert response.status_code == status
    assert '<link rel="stylesheet" href="/style.css">' in response.text
    assert not re.search(r"https?://", response.text, re.IGNORECASE)
    assert "<style" not in response.text
    assert 'class="state-waiting"' in response.text
    assert "The exam is not ready" in response.text
    assert f"Candidate {CANDIDATE}" in response.text
    assert reason in response.text
    assert "Try again" in response.text


@pytest.mark.parametrize(
    "reason",
    ["terminal did not boot the approved image", "terminal files do not match the approved manifest"],
)
def test_pc_refusal_page_shows_the_hub_reason(terminal_key, reason):
    def send(address, path, body):
        if path == "/terminal/challenge":
            return 200, {"nonce": "00" * 32}
        return 403, {"detail": reason}

    machine_id = "a1b2c3d4e5f6"
    terminal = TestClient(create_app(machine_id, terminal_key, "hub", send=send))
    response = terminal.get("/", headers={"Accept": "text/html"})
    assert response.status_code == 403
    assert 'class="state-refused"' in response.text
    assert "<h1>This PC is refused</h1>" in response.text
    assert "It did not start the approved exam system, so no paper was sent." in response.text
    assert f"<small>{reason}</small>" in response.text
    assert "Candidate" not in response.text and machine_id not in response.text
    assert "Try again" in response.text


def test_shared_stylesheet_text_contrast():
    colours = dict(re.findall(r"--([a-z-]+):\s*#([0-9a-fA-F]{6});", DEMO_CSS.read_text()))

    def luminance(hex_colour):
        channels = [int(hex_colour[index : index + 2], 16) / 255 for index in (0, 2, 4)]
        red, green, blue = [
            channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4
            for channel in channels
        ]
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue

    pairs = [
        (text, background, 4.5)
        for text in ("ink", "muted", "accent")
        for background in ("surface", "surface-alt", "bg", "locked")
    ]
    pairs.extend(
        [
            ("surface", "accent", 4.5),
            ("ok", "ok-soft", 4.5),
            ("ok", "surface-alt", 4.5),
            ("warn", "warn-soft", 4.5),
            ("bad", "bad-soft", 4.5),
            ("bad", "surface", 4.5),
            ("ring-outline", "surface", 3),
            ("ink", "surface", 3),
        ]
    )
    for text, background, minimum in pairs:
        dark, light = sorted((luminance(colours[text]), luminance(colours[background])))
        ratio = (light + 0.05) / (dark + 0.05)
        assert ratio >= minimum, f"--{text} on --{background} has contrast {ratio:.2f}:1"


def test_candidate_answers_on_the_terminal(session, make_terminal):
    terminal = make_terminal()
    page = terminal.get("/").text
    assert '<link rel="stylesheet" href="/style.css">' in page
    assert not re.search(r"https?://", page, re.IGNORECASE)
    assert "<style" not in page
    assert '<form id="exam">' in page
    assert 'id="status" role="status"' in page
    assert 'id="progress" class="status" aria-live="polite">0 of 90 answered' in page
    assert page.count("<fieldset>") == 90
    radios = re.findall(r'<input type="radio" name="([^"]+)" value="([^"]+)">', page)
    assert sorted(radios) == sorted((qid, choice) for qid in QIDS for choice in "ABCD")
    assert BANK.get(QIDS[0]).text in page
    result = terminal.post("/submit", json={"answers": {QIDS[0]: "D"}})
    assert result.json()["status"] == "submitted"
    again = terminal.post("/submit", json={"answers": {}})
    assert (again.status_code, again.json()["detail"]) == (400, "candidate has already submitted")

    session.close()
    sheet = b64decode(session.export_upload()["sheets"][0]["sheet"])
    assert json.loads(sheet)["answers"][QIDS[0]] == "D"
    assert result.json()["sheet_hash"] == sha256(sheet).hexdigest()


def test_simultaneous_requests_fetch_paper_once(make_terminal, monkeypatch):
    terminal = make_terminal()
    gate = hub_app.state.terminal_gate
    challenge = gate.challenge
    challenges = []

    def delayed_challenge(terminal_id):
        challenges.append(terminal_id)
        nonce = challenge(terminal_id)
        sleep(0.15)
        return nonce

    monkeypatch.setattr(gate, "challenge", delayed_challenge)
    requests = 4
    start = Barrier(requests)

    def get_page(_):
        start.wait(timeout=1)
        return terminal.get("/").status_code

    with ThreadPoolExecutor(max_workers=requests) as pool:
        statuses = list(pool.map(get_page, range(requests)))

    assert statuses == [200] * requests
    assert challenges == [CANDIDATE]


def test_modified_terminal_gets_no_paper(make_terminal, tmp_path):
    modified = tmp_path / "terminal"
    copytree(DIRECTORY, modified)
    page = modified / "templates" / "exam.html"
    page.write_text(page.read_text() + " ")
    response = make_terminal(modified).get("/")
    assert (response.status_code, response.json()["detail"]) == (
        403,
        "terminal files do not match the approved manifest",
    )


def test_hub_without_an_exam_refuses_submissions():
    body = {"candidate_id": CANDIDATE, "sheet": "", "signature": ""}
    assert TestClient(hub_app).post("/exam/submit", json=body).status_code == 503
