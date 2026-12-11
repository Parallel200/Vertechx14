"""Parallel200 hub web app."""

import json
import os
from base64 import b64decode
from hashlib import sha256
from typing import Annotated

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, StringConstraints

from ghostpaper.hub.exam import ExamSession
from ghostpaper.hub.terminals import BootGate, TerminalGate
from ghostpaper.integrity.translog import TransparencyLog
from ghostpaper.profile import load_profile

profile = load_profile()
app = FastAPI(title="Parallel200 hub")
app.state.terminal_gate = None  # TerminalGate or BootGate, set when the hub is provisioned
app.state.paper = None  # str, set when the hub unlocks the paper
app.state.exam = None  # ExamSession, set when the hub starts the exam

translog_path = os.environ.get("GHOSTPAPER_TRANSLOG")
app.state.translog = TransparencyLog(translog_path) if translog_path else None

TerminalId = Annotated[str, StringConstraints(min_length=1, max_length=64)]
Hex32 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
HexBytes = Annotated[str, StringConstraints(pattern=r"^([0-9a-f]{2}){1,512}$")]


class ChallengeRequest(BaseModel):
    terminal_id: TerminalId


class PaperRequest(BaseModel):
    terminal_id: TerminalId
    nonce: Hex32
    measurement: HexBytes  # file measurement or TPM quote, depending on the gate
    signature: HexBytes
    signing_key: Hex32 | None = None  # answer sheet key of a verified boot, covered by the quote


class Submission(BaseModel):
    candidate_id: TerminalId
    sheet: str
    signature: str


def terminal_gate() -> TerminalGate | BootGate:
    if app.state.terminal_gate is None:
        raise HTTPException(503, "terminal checks are not set up")
    return app.state.terminal_gate


@app.get("/health")
def health() -> dict[str, str]:
    return {"service": "hub", "exam": profile.exam.id}


@app.post("/terminal/challenge")
def terminal_challenge(request: ChallengeRequest) -> dict[str, str]:
    try:
        return {"nonce": terminal_gate().challenge(request.terminal_id).hex()}
    except ValueError as exc:
        raise HTTPException(403, str(exc)) from exc


@app.post("/terminal/paper")
def terminal_paper(request: PaperRequest) -> dict[str, str]:
    """Serve the paper only to a terminal that passes the integrity check."""
    gate = terminal_gate()
    session: ExamSession | None = app.state.exam
    proof = tuple(bytes.fromhex(field) for field in (request.nonce, request.measurement, request.signature))
    candidate_id = request.terminal_id
    signing_key = bytes.fromhex(request.signing_key or "")
    check, failure = "files", None
    try:
        if isinstance(gate, BootGate):
            check = "boot"
            gate.check(request.terminal_id, *proof, signing_key)
            candidate_id = gate.candidate_for(request.terminal_id)
            if session is not None:
                if request.signing_key is None:
                    raise ValueError("boot signing key is required")
                session.register_boot(
                    candidate_id,
                    {
                        "terminal_id": request.terminal_id,
                        "nonce": request.nonce,
                        "quote": request.measurement,
                        "signature": request.signature,
                        "signing_key": request.signing_key,
                    },
                )
        else:
            gate.check(request.terminal_id, *proof)
    except ValueError as exc:
        failure = exc
    translog = getattr(app.state, "translog", None)
    if translog is not None:
        translog.append(
            "attestation_result",
            {
                "exam": session.exam if session is not None else profile.exam.id,
                "slot": session.slot if session is not None else None,
                "centre": session.centre if session is not None else None,
                "check": check,
                "accepted": failure is None,
                "reason": str(failure) if failure is not None else "terminal passed the check",
            },
        )
    if failure is not None:
        raise HTTPException(403, str(failure)) from failure
    if session is not None:
        try:
            return {"paper": json.dumps(session.paper_for(candidate_id))}
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
    if app.state.paper is None:
        raise HTTPException(503, "the paper has not been released")
    return {"paper": app.state.paper}


@app.post("/exam/submit")
def exam_submit(submission: Submission) -> dict[str, str]:
    """Store a candidate's final sheet. The terminal's signature authenticates it."""
    session: ExamSession | None = app.state.exam
    if session is None:
        raise HTTPException(503, "no exam is running")
    try:
        sheet = b64decode(submission.sheet, validate=True)
        session.submit(submission.candidate_id, sheet, b64decode(submission.signature, validate=True))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"status": "submitted", "sheet_hash": sha256(sheet).hexdigest()}
