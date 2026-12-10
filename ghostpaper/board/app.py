"""Ghost Paper board web app."""

import os
from base64 import b64decode
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from ghostpaper.board.keys import KeyRegistry
from ghostpaper.board.uploads import UploadResult, audit_upload, verify_upload
from ghostpaper.integrity.audit import AuditLog
from ghostpaper.profile import load_profile

profile = load_profile()
app = FastAPI(title="Ghost Paper board")
registry_path = Path(os.environ.get("GHOSTPAPER_KEYS", "data/keys.json"))
registry = KeyRegistry.load(registry_path) if registry_path.exists() else KeyRegistry()
app.state.hub_keys = registry.hubs
app.state.terminal_keys = registry.terminals or None
app.state.slots = {1}  # exam slots whose uploads are accepted
app.state.audit = AuditLog(os.environ.get("GHOSTPAPER_AUDIT_LOG", "data/audit.jsonl"))


@app.get("/health")
def health() -> dict[str, str]:
    return {"service": "board", "exam": profile.exam.id}


def _upload_response(result: UploadResult) -> JSONResponse:
    return JSONResponse(asdict(result), status_code=200 if result.accepted else 422)


def _reject_upload(reason: str, record: bytes | None = None) -> JSONResponse:
    result = UploadResult(False, reason)
    audit_upload(app.state.audit, result, record)
    return _upload_response(result)


@app.post("/uploads")
async def uploads(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except (ValueError, RecursionError):
        return _reject_upload("request body must be valid JSON")
    if not isinstance(body, dict) or not isinstance(body.get("close_record"), str):
        return _reject_upload("request body must be an object with a base64 close_record string")
    try:
        record = b64decode(body["close_record"], validate=True)
    except ValueError:
        return _reject_upload("close_record must be valid base64")
    if not isinstance(body.get("sheets"), list):
        return _reject_upload("request body must contain a sheets list", record)
    result = await run_in_threadpool(
        verify_upload,
        record,
        body["sheets"],
        app.state.hub_keys,
        exam=profile.exam.id,
        slots=app.state.slots,
        audit=app.state.audit,
        terminal_keys=app.state.terminal_keys,
    )
    return _upload_response(result)
