import base64
import csv
import re
from datetime import UTC, datetime
from io import StringIO
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from make_sample_questions import sample_rows

from ghostpaper.bank import BankFileError, load_questions, save_bank
from ghostpaper.bank.csvbank import HEADER, SAMPLE_PROFILE, SAMPLE_QUESTIONS
from ghostpaper.board.pages import load_exam_bank
from ghostpaper.exam_folder import load_board
from ghostpaper.generator import check
from ghostpaper.profile import load_profile
from ghostpaper.setup import MAX_QUESTION_BYTES, create_setup_page, setup

PROFILE = load_profile(SAMPLE_PROFILE)
START = datetime(2026, 12, 20, 10, tzinfo=UTC)
ROW = (
    "0",
    "1",
    "0.5",
    'A shop has 4 "large" boxes, each with 3 books.',
    "9",
    "12",
    "15",
    "18",
    "b",
    "4; 3",
    "yes",
)
ORIGIN = "http://127.0.0.1:8050"


def csv_text(*rows):
    stream = StringIO()
    csv.writer(stream, lineterminator="\n").writerows((HEADER, *rows))
    return stream.getvalue()


def test_csv_bom_quotes_commas_and_topic_counters(tmp_path):
    path = tmp_path / "bank.CSV"
    path.write_text(csv_text(ROW, ("1", *ROW[1:]), ROW), encoding="utf-8-sig")
    bank = load_questions(path, PROFILE)
    assert [q.qid for q in bank.questions] == ["T00-Q0000", "T01-Q0000", "T00-Q0001"]
    q = bank.questions[0]
    assert (q.text, q.options[q.answer], q.facts, q.reserve) == (ROW[3], "12", ("4", "3"), True)


@pytest.mark.parametrize(
    ("column", "bad"),
    [
        ("topic", "-1"),
        ("topic", "1.5"),
        ("setter", "10"),
        ("difficulty", "inf"),
        ("difficulty", "nan"),
        ("question", " "),
        ("option_a", ""),
        ("option_b", "9"),
        ("answer", "AB"),
        ("reserve", "maybe"),
    ],
)
def test_csv_column_errors(tmp_path, column, bad):
    row = list(ROW)
    row[HEADER.index(column)] = bad
    path = tmp_path / "bad.csv"
    path.write_text(csv_text(row))
    with pytest.raises(BankFileError, match=f"line 2, column {column}:"):
        load_questions(path, PROFILE)


def test_csv_structural_errors_and_error_limit(tmp_path):
    path = tmp_path / "bad.csv"
    path.write_text("bad\n")
    with pytest.raises(BankFileError, match="line 1, column header:"):
        load_questions(path, PROFILE)
    path.write_text(csv_text(*([("0",)] * 12)))
    with pytest.raises(BankFileError) as error:
        load_questions(path, PROFILE)
    assert str(error.value).count("column row:") == 10
    path.write_text(csv_text() + '"unterminated')
    with pytest.raises(BankFileError, match="line 2, column row:"):
        load_questions(path, PROFILE)


def test_sample_regenerates_and_jsonl_still_loads(tmp_path):
    bank = load_questions(SAMPLE_QUESTIONS, PROFILE)
    assert len(bank.questions) == 300
    for question, expected in zip(bank.questions, sample_rows(), strict=True):
        assert question.text == expected[3]
        assert question.options[question.answer] == str(expected[4 + "ABCD".index(expected[8])])
        assert len(set(question.options)) == 4
    path = tmp_path / "bank.jsonl"
    save_bank(bank, path)
    assert load_questions(path, PROFILE) == bank


def test_jsonl_reports_bad_records(tmp_path):
    path = tmp_path / "bank.jsonl"
    path.write_text("{}\n{broken\n", encoding="utf-8")
    with pytest.raises(BankFileError) as error:
        load_questions(path, PROFILE)
    assert "line 1, column record:" in str(error.value)
    assert "line 2, column record:" in str(error.value)


def test_setup_uses_sample_and_passes_gate(tmp_path):
    folder = tmp_path / "exam"
    pins = setup(
        folder, centres=5, candidates=1, starts_at=START, profile=PROFILE, questions=SAMPLE_QUESTIONS
    )
    board = load_board(folder)
    assert len(pins) == 5
    assert board.info.exam == PROFILE.exam.id
    assert (board.path / "questions.csv").read_bytes() == SAMPLE_QUESTIONS.read_bytes()
    bank = load_exam_bank(board.path)
    assert bank == load_questions(SAMPLE_QUESTIONS, PROFILE)
    assert check(board.papers, bank, PROFILE)["passed"]


def test_setup_small_bank_fails_without_exam_folder(tmp_path):
    tiny = tmp_path / "tiny.csv"
    tiny.write_text(csv_text(ROW))
    folder = tmp_path / "exam"
    with pytest.raises(BankFileError, match="topic 0 has 0 main questions; this exam needs at least 4"):
        setup(folder, centres=5, candidates=1, starts_at=START, profile=PROFILE, questions=tiny)
    assert list(tmp_path.iterdir()) == [tiny]


def test_setup_rejects_gate_failure_without_exam_folder(tmp_path):
    with SAMPLE_QUESTIONS.open(newline="") as stream:
        _, *rows = csv.reader(stream)
    for row in rows:
        row[2] = "3" if row[-1] == "yes" else "-3"
    path = tmp_path / "unbalanced.csv"
    path.write_text(csv_text(*rows))
    folder = tmp_path / "exam"
    with pytest.raises(RuntimeError, match="score spread"):
        setup(folder, centres=1, candidates=1, starts_at=START, profile=PROFILE, questions=path)
    assert list(tmp_path.iterdir()) == [path]


@pytest.fixture
def client(tmp_path):
    with TestClient(create_setup_page(tmp_path), base_url=ORIGIN, client=("127.0.0.1", 5000)) as web:
        yield web


def form_for(client, **overrides):
    page = client.get("/")
    assert page.status_code == 200
    assert 'class="header-context">Exam body</span>' in page.text
    assert "Candidates per centre" in page.text
    assert 'type="file"' in page.text
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text)[1]
    return {
        "csrf_token": token,
        "folder": "exam",
        "profile": "sample",
        "centres": "1",
        "candidates": "1",
        "start": "2026-12-20T10:00",
        **overrides,
    }


def post(client, form):
    return client.post("/", data=form, headers={"Origin": ORIGIN})


def test_setup_page_refuses_missing_or_invalid_token(client):
    form = form_for(client)
    del form["csrf_token"]
    assert post(client, form).status_code == 403
    form["csrf_token"] = "wrong"  # noqa: S105 - deliberately invalid form value
    assert post(client, form).status_code == 403


def test_setup_page_refuses_remote_host(tmp_path):
    app = create_setup_page(tmp_path)
    with TestClient(app, base_url=ORIGIN, client=("192.0.2.1", 5000)) as remote:
        assert remote.get("/").status_code == 403
    with TestClient(app, base_url="http://example.org", client=("127.0.0.1", 5000)) as remote:
        assert remote.get("/").status_code == 403


@pytest.mark.parametrize("name", ["../escape", "/absolute", "<script>", "."])
def test_setup_page_refuses_bad_folder_names(client, name):
    result = post(client, form_for(client, folder=name))
    assert result.status_code == 400
    assert "simple exam folder name" in result.text
    assert "<script>" not in result.text


def test_setup_page_upload_never_shows_pins(client, tmp_path):
    contents = SAMPLE_QUESTIONS.read_bytes()
    form = form_for(client, extension=".csv", questions=base64.urlsafe_b64encode(contents).decode())
    result = post(client, form)
    assert result.status_code == 200
    assert result.headers["cache-control"] == "no-store"
    assert re.search(r"C001</th><td>P0001</td><td>Locked</td>", result.text)
    slips = sorted((tmp_path / "exam" / "pin-slips").iterdir())
    assert [slip.name for slip in slips] == ["C001-official-1.txt", "C001-official-2.txt"]
    for slip in slips:
        assert slip.stat().st_mode & 0o077 == 0
        pin = re.search(r"PIN (\d{6})", slip.read_text()).group(1)
        assert pin not in result.text
    assert 'class="header-context">Exam body › Exam SAMPLE1</span>' in result.text
    assert '<h1 class="state-approved">Exam created</h1>' in result.text
    assert "This screen never shows questions or PINs." in result.text
    main, details = result.text.split("<details>", 1)
    assert "<th>Centre</th><th>Paper</th><th>Status</th>" in main
    assert str(tmp_path / "exam") not in main and "uv run" not in main
    assert str(tmp_path / "exam") in details.split("</details>", 1)[0] and "uv run" in details
    assert (tmp_path / "exam" / "board" / "questions.csv").read_bytes() == contents
    assert post(client, form).status_code == 403
    assert post(client, form_for(client)).status_code == 400


def test_setup_page_oversize_upload(client, tmp_path):
    encoded = base64.urlsafe_b64encode(b"x" * (MAX_QUESTION_BYTES + 1)).decode()
    form = form_for(client, extension=".csv", questions=encoded)
    oversized = client.post(
        "/",
        content=urlencode(form) + "x" * 8192,
        headers={"Origin": ORIGIN, "Content-Type": "application/x-www-form-urlencoded"},
    )
    assert oversized.status_code == 413
    assert "2 MiB" in oversized.text
    form = form_for(client, extension=".csv", questions=encoded)
    assert "2 MiB" in post(client, form).text
    assert not (tmp_path / "exam").exists()
