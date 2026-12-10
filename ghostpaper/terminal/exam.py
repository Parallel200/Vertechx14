"""Local exam screen for one candidate. The terminal's key signs the final sheet.

On a terminal, run it with `python -B -X pycache_prefix=/nonexistent -m ghostpaper.terminal.exam`, so that
Python loads only the source files that the hub's check measures.
"""

import argparse
import json
from base64 import b64encode
from collections.abc import Callable
from functools import cache
from pathlib import Path
from threading import Lock
from typing import Any

import uvicorn
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from jinja2 import Environment, FileSystemLoader
from pydantic import BaseModel

from ghostpaper.terminal.client import DEFAULT_CA, Post, answer, hub_sender

type Prove = Callable[[bytes], dict[str, str]]

DIRECTORY = Path(__file__).resolve().parent
TEMPLATES = Environment(loader=FileSystemLoader(DIRECTORY / "templates"), autoescape=True)
PAGE = TEMPLATES.get_template("exam.html")
WAITING = TEMPLATES.get_template("waiting.html")


def sign_sheet(
    paper: dict[str, Any], answers: dict[str, str | None], key: Ed25519PrivateKey
) -> dict[str, str]:
    """Build and sign the final sheet. Answers use the original option letters."""
    fields = {name: value for name, value in paper.items() if name != "questions"}
    fields["answers"] = {question["qid"]: answers.get(question["qid"]) for question in paper["questions"]}
    sheet = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()
    return {
        "candidate_id": paper["candidate_id"],
        "sheet": b64encode(sheet).decode(),
        "signature": b64encode(key.sign(sheet)).decode(),
    }


class Answers(BaseModel):
    answers: dict[str, str | None]


def create_app(
    candidate_id: str,
    key: Ed25519PrivateKey,
    hub: str,
    *,
    send: Post,
    directory: Path = DIRECTORY,
    prove: Prove | None = None,
) -> FastAPI:
    """Build the screen. `hub` is host:port and `directory` holds the measured terminal files.

    `prove` answers the hub's challenge. By default the terminal measures its own files.
    """
    prove = prove or (lambda nonce: answer(candidate_id, key, nonce, directory))
    app = FastAPI(title="Ghost Paper terminal")
    stylesheet = (directory / "static" / "style.css").read_bytes()

    @app.get("/style.css")
    def style() -> Response:
        return Response(stylesheet, media_type="text/css")

    def call(path: str, body: dict[str, str]) -> dict[str, str]:
        try:
            status, reply = send(hub, path, body)
        except (OSError, ValueError) as exc:
            raise HTTPException(502, "cannot reach a trusted hub") from exc
        if status != 200:
            raise HTTPException(status, reply.get("detail", "hub refused the request"))
        return reply

    paper_lock = Lock()

    @cache
    def fetch_paper() -> dict[str, Any]:
        """Pass the hub's terminal check and fetch the paper, once."""
        nonce = bytes.fromhex(call("/terminal/challenge", {"terminal_id": candidate_id})["nonce"])
        return json.loads(call("/terminal/paper", prove(nonce))["paper"])

    def paper() -> dict[str, Any]:
        with paper_lock:
            return fetch_paper()

    @app.get("/", response_class=HTMLResponse)
    def page(request: Request) -> HTMLResponse:
        try:
            return HTMLResponse(PAGE.render(paper=paper()))
        except HTTPException as exc:  # for example, before the hub starts the exam
            if "text/html" not in request.headers.get("accept", ""):
                raise
            pc_refused = exc.status_code == 403 and exc.detail in (
                "terminal did not boot the approved image",
                "terminal files do not match the approved manifest",
            )
            return HTMLResponse(
                WAITING.render(candidate_id=candidate_id, reason=exc.detail, pc_refused=pc_refused),
                exc.status_code,
            )

    @app.post("/submit")
    def submit(body: Answers) -> dict[str, str]:
        return call("/exam/submit", sign_sheet(paper(), body.answers, key))

    return app


def main() -> int:
    parser = argparse.ArgumentParser(description="Show the exam to one candidate")
    parser.add_argument("--hub", default="127.0.0.1:8001", help="host:port of the hub")
    parser.add_argument("--id", required=True, help="candidate id registered for this terminal")
    parser.add_argument("--key", required=True, type=Path, help="raw Ed25519 terminal key")
    parser.add_argument("--ca", type=Path, default=DEFAULT_CA, help="board CA certificate")
    parser.add_argument("--port", type=int, default=8002)
    args = parser.parse_args()
    key = Ed25519PrivateKey.from_private_bytes(args.key.read_bytes())
    try:
        send = hub_sender(args.ca)
    except OSError:
        print("REFUSED: cannot reach a trusted hub")
        return 1
    uvicorn.run(create_app(args.id, key, args.hub, send=send), host="127.0.0.1", port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
