"""Ghost Paper hub web app."""

from typing import Annotated

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, StringConstraints

from ghostpaper.hub.terminals import BootGate, TerminalGate
from ghostpaper.profile import load_profile

profile = load_profile()
app = FastAPI(title="Ghost Paper hub")
app.state.terminal_gate = None  # TerminalGate or BootGate, set when the hub is provisioned
app.state.paper = None  # str, set when the hub unlocks the paper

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
    try:
        terminal_gate().check(
            request.terminal_id,
            bytes.fromhex(request.nonce),
            bytes.fromhex(request.measurement),
            bytes.fromhex(request.signature),
        )
    except ValueError as exc:
        raise HTTPException(403, str(exc)) from exc
    if app.state.paper is None:
        raise HTTPException(503, "the paper has not been released")
    return {"paper": app.state.paper}
