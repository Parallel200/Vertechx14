"""The board command and page, on an exam folder written by setup."""

import json
from base64 import b64decode, b64encode
from datetime import UTC, datetime

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from starlette.datastructures import State

from ghostpaper.bank import make_bank
from ghostpaper.board.__main__ import use_exam
from ghostpaper.board.app import app
from ghostpaper.board.pages import create_pages
from ghostpaper.exam_folder import CONTINGENCY_SLOT, MAIN_SLOT, load_board, load_centre
from ghostpaper.hub.exam import ExamSession
from ghostpaper.sealing.keys import load_board_key
from ghostpaper.setup import setup
from ghostpaper.terminal.exam import sign_sheet

PAGE = "http://127.0.0.1:8060"


@pytest.fixture(scope="module")
def exam(tmp_path_factory):
    folder = tmp_path_factory.mktemp("board") / "exam"
    setup(folder, centres=3, candidates=1, starts_at=datetime.now(UTC))
    return folder


@pytest.fixture
def clients(exam, monkeypatch):
    monkeypatch.setattr(app, "state", State())
    board = load_board(exam)
    use_exam(board)
    pages = create_pages(
        board, audit=app.state.audit, translog=app.state.translog, accepted=app.state.accepted
    )
    return board, TestClient(app), TestClient(pages, base_url=PAGE, headers={"origin": PAGE})


def closed_upload(exam, label, slot, tmp_path, terminal_key=None):
    centre, candidate = load_centre(exam / "centres" / label), f"{label}-001"
    qid = "T00-Q0000"
    session = ExamSession(
        tmp_path / f"{label}.sqlite",
        exam=centre.info.exam,
        slot=slot,
        centre=centre.hub.centre,
        paper=json.dumps(
            {
                "paper_id": "P",
                "version": 1,
                "questions": [{"qid": qid, "text": "t", "options": ["1", "2", "3", "4"]}],
            }
        ).encode(),
        terminals=centre.terminals,
        hub_key=centre.hub_key,
    )
    key = load_board_key(exam / "terminals" / label / f"{candidate}.key")
    signed = sign_sheet(session.paper_for(candidate), {qid: "A"}, key)
    if terminal_key is not None:
        session.close()
        upload = session.export_upload()
        upload["sheets"] = [{**signed, "signature": b64encode(terminal_key.sign(b"x")).decode()}]
        return upload
    session.submit(candidate, b64decode(signed["sheet"]), b64decode(signed["signature"]))
    session.close()
    return session.export_upload()


def test_uploads_for_both_slots_show_on_the_page(exam, clients, tmp_path):
    board, uploads, page = clients
    header = "centre,slot,candidate_id,paper_id,version,question_id,answer\r\n"
    assert page.get("/answers.csv").text == header
    assert "Download answers" not in page.get("/").text
    before = app.state.translog.size
    for label, slot in (("C001", MAIN_SLOT), ("C002", CONTINGENCY_SLOT)):
        reply = uploads.post("/uploads", json=closed_upload(exam, label, slot, tmp_path))
        assert (reply.status_code, reply.json()["centre_id"]) == (200, label), reply.json()
    forged = closed_upload(exam, "C003", MAIN_SLOT, tmp_path, Ed25519PrivateKey.generate())
    reply = uploads.post("/uploads", json=forged)
    assert (reply.status_code, reply.json()["reason"]) == (422, "invalid terminal signature for C003-001")
    assert app.state.translog.size == before + 3

    text = page.get("/").text
    assert 'class="header-context">Board › Exam VTX14</span>' in text
    assert "2 accepted · 1 rejected" in text
    assert "invalid terminal signature for C003-001" in text
    assert f"{before + 3} entries" in text and "upload rejected" in text

    assert "Download answers" in text
    reply = page.get("/answers.csv")
    assert "answers.csv" in reply.headers["content-disposition"]
    rows = [f"C001,{MAIN_SLOT},C001-001,P,1,T00-Q0000,A", f"C002,{CONTINGENCY_SLOT},C002-001,P,1,T00-Q0000,A"]
    assert reply.text == header + "".join(f"{row}\r\n" for row in rows)


def test_leak_names_the_centre(clients):
    board, _, page = clients
    bank = make_bank(0)
    paper = next(paper for paper in board.papers if paper["paper_id"] == board.assignments[1]["paper_id"])
    leak = "\n".join(
        f"{number}. {bank.get(qid).text}" for number, qid in enumerate(paper["qids"][20:34], start=1)
    )
    text = page.post("/leak", data={"leak": leak}).text
    result = text.split('<div class="trace-result" role="status">', 1)[1].lstrip()
    assert result.startswith(
        f'<h3 class="trace-match">Fits committed paper {paper["paper_id"]} · centre C002</h3>'
    )
    assert "matches the commitment made before the exam" in text

    (reserve, centres), *_ = board.contingency.items()
    paper = next(paper for paper in board.papers if paper["paper_id"] == reserve)
    leak = "\n".join(f"{number}. {bank.get(qid).text}" for number, qid in enumerate(paper["qids"][:14], 1))
    text = page.post("/leak", data={"leak": leak}).text
    assert f"Fits reserve paper {reserve} · centre" in text
    assert ", ".join(centres) in text

    text = page.post("/leak", data={"leak": "1. What is <b>this</b>?"}).text
    assert 'class="state-waiting">There is no reliable match' in text
    assert "&lt;b&gt;" in text and 'class="trace-match"' not in text


def test_page_is_local_only(clients):
    _, uploads, page = clients
    assert page.get("/", headers={"host": "board.example"}).status_code == 403
    assert (
        page.post("/leak", data={"leak": "x"}, headers={"origin": "http://evil.example"}).status_code == 403
    )
    assert uploads.get("/").status_code == 404
