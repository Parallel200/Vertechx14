"""Ghost Paper hub web app."""

import json
from base64 import b64decode
from hashlib import sha256
from typing import Annotated

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, StringConstraints

from ghostpaper.hub.exam import ExamSession
from ghostpaper.hub.terminals import BootGate, TerminalGate
from ghostpaper.profile import load_profile

profile = load_profile()
app = FastAPI(title="Ghost Paper hub")
app.state.terminal_gate = None  # TerminalGate or BootGate, set when the hub is provisioned
app.state.paper = None  # str, set when the hub unlocks the paper
app.state.exam = None  # ExamSession, set when the hub starts the exam; terminal ids are candidate ids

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
    proof = [bytes.fromhex(field) for field in (request.nonce, request.measurement, request.signature)]
    signing_key = bytes.fromhex(request.signing_key or "")
    try:
        if isinstance(gate, BootGate):
            gate.check(request.terminal_id, *proof, signing_key)
            if session is not None:
                public_key = Ed25519PublicKey.from_public_bytes(signing_key)
                session.register_terminal(request.terminal_id, public_key)
        else:
            gate.check(request.terminal_id, *proof)
    except ValueError as exc:
        raise HTTPException(403, str(exc)) from exc
    if session is not None:
        try:
            return {"paper": json.dumps(session.paper_for(request.terminal_id))}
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
