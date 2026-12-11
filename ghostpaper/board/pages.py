"""The board's own page: uploads, leak tracing and the log, on this computer only."""

import csv
import io
import json
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, Response

from ghostpaper.attribution.confidence import attribute_leak
from ghostpaper.attribution.matcher import LeakMatcher
from ghostpaper.bank import Bank, load_questions, make_bank
from ghostpaper.board.accepted import AcceptedRecords
from ghostpaper.board.uploads import centre_label
from ghostpaper.exam_folder import BoardFolder
from ghostpaper.integrity.audit import AuditLog, read_events
from ghostpaper.integrity.commitment import prove, verify_assignment
from ghostpaper.integrity.translog import TransparencyLog
from ghostpaper.localweb import local_pages, read_form
from ghostpaper.profile import load_profile

SHOWN = 20


def _cell(text: str) -> str:
    """Stop a spreadsheet from running sheet text as a formula."""
    return f"'{text}" if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


class LeakDesk:
    """Match leaked text to papers, and papers to the centres they were assigned to."""

    def __init__(self, board: BoardFolder, bank: Bank) -> None:
        self.board = board
        self.papers = {paper["paper_id"]: paper for paper in board.papers}
        self.matcher = LeakMatcher(bank, board.papers)

    def centres(self, paper_id: str) -> dict:
        """Name a paper's centres and check a main paper against the commitment made before the exam."""
        if paper_id in self.board.contingency:
            return {"paper": paper_id, "reserve": True, "centres": self.board.contingency[paper_id]}
        rows = [row for row in self.board.assignments if row["paper_id"] == paper_id]
        commitment, committed = self.board.commitment, bool(rows)
        for row in rows:
            index, proof = prove(commitment, row["centre_id"])
            salt = commitment.leaves[index][3]
            committed &= verify_assignment(
                commitment.root,
                commitment.size,
                row["centre_id"],
                self.papers[paper_id],
                row["version"],
                salt,
                index,
                proof,
            )
        centres = [row["centre_id"] for row in rows]
        return {"paper": paper_id, "reserve": False, "centres": centres, "committed": committed}

    def trace(self, text: str) -> dict:
        result = attribute_leak(self.matcher, text)
        found = result.status == "fits"
        return {
            "found": found,
            "wording": result.wording,
            "papers": [self.centres(paper_id) for paper_id in result.papers] if found else [],
        }


def load_exam_bank(directory: Path) -> Bank:
    profile_path = directory / "profile.toml"
    profile = load_profile(profile_path if profile_path.exists() else None)
    for suffix in (".csv", ".jsonl"):
        questions = directory / f"questions{suffix}"
        if questions.exists():
            return load_questions(questions, profile)
    return make_bank(0, profile)


def create_pages(
    board: BoardFolder,
    *,
    audit: AuditLog,
    translog: TransparencyLog,
    accepted: AcceptedRecords,
    bank: Bank | None = None,
) -> FastAPI:
    app = FastAPI(title="Parallel200 board page", docs_url=None, redoc_url=None, openapi_url=None)
    templates = local_pages(app, Path(__file__).resolve().parent / "templates")
    leaks = LeakDesk(board, bank if bank is not None else load_exam_bank(board.path))

    def page(request: Request, *, leak: str = "", trace: dict | None = None) -> HTMLResponse:
        checks = read_events(audit.path) if audit.path.exists() else []
        size = translog.size
        context = {
            "info": board.info,
            "accepted": sum(check["accepted"] for check in checks),
            "rejected": sum(not check["accepted"] for check in checks),
            "checks": checks[: -SHOWN - 1 : -1],
            "leak": leak,
            "trace": trace,
            "log_size": size,
            "log_root": translog.root().hex(),
            "events": [
                json.loads(translog.entry(seq)) for seq in range(size - 1, max(size - SHOWN, 0) - 1, -1)
            ],
        }
        return templates.TemplateResponse(request, "board.html", context)

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> HTMLResponse:
        return page(request)

    @app.get("/answers.csv")
    def answers() -> Response:
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(["centre", "slot", "candidate_id", "paper_id", "version", "question_id", "answer"])
        for sheet in accepted.sheets():
            row = [
                centre_label(sheet["centre"]),
                sheet["slot"],
                sheet["candidate_id"],
                _cell(sheet["paper_id"]),
            ]
            for qid, answer in sorted(sheet["answers"].items()):
                writer.writerow([*row, sheet["version"], _cell(qid), answer or ""])
        headers = {"Content-Disposition": 'attachment; filename="answers.csv"'}
        return Response(output.getvalue(), media_type="text/csv", headers=headers)

    @app.post("/leak", response_class=HTMLResponse)
    def trace_leak(request: Request, form: Annotated[dict[str, str], Depends(read_form)]) -> HTMLResponse:
        leak = form.get("leak", "").strip()
        return page(request, leak=leak, trace=leaks.trace(leak) if leak else None)

    return app
