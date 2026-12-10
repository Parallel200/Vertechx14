"""Ghost Paper board web app."""

import json
import os
from base64 import b64decode
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from ghostpaper.board.accepted import AcceptedRecords
from ghostpaper.board.keys import KeyRegistry
from ghostpaper.board.uploads import UploadResult, log_upload, verify_upload
from ghostpaper.integrity.audit import AuditLog
from ghostpaper.integrity.translog import TransparencyLog
from ghostpaper.profile import load_profile

MAX_UPLOAD_BYTES = 8 * 1024 * 1024
UPLOAD_TOO_LARGE = "upload is larger than 8 MiB"

profile = load_profile()
app = FastAPI(title="Ghost Paper board")
registry_path = Path(os.environ.get("GHOSTPAPER_KEYS", "data/keys.json"))
registry = KeyRegistry.load(registry_path) if registry_path.exists() else KeyRegistry()
app.state.hub_keys = registry.hubs
app.state.terminal_keys = registry.terminals or None
app.state.slots = {1}  # exam slots whose uploads are accepted
app.state.audit = AuditLog(os.environ.get("GHOSTPAPER_AUDIT_LOG", "data/audit.jsonl"))
app.state.accepted = AcceptedRecords(os.environ.get("GHOSTPAPER_ACCEPTED_RECORDS", "data/accepted.sqlite"))


translog_path = os.environ.get("GHOSTPAPER_TRANSLOG")
app.state.translog = TransparencyLog(translog_path) if translog_path else None


@app.get("/health")
def health() -> dict[str, str]:
    return {"service": "board", "exam": profile.exam.id}


def _upload_response(result: UploadResult, *, rejection_status: int = 422) -> JSONResponse:
    return JSONResponse(asdict(result), status_code=200 if result.accepted else rejection_status)


def _reject_upload(reason: str, record: bytes | None = None, *, status_code: int = 422) -> JSONResponse:
    result = UploadResult(False, reason)
    log_upload(app.state.audit, getattr(app.state, "translog", None), result, record)
    return _upload_response(result, rejection_status=status_code)


@app.post("/uploads")
async def uploads(request: Request) -> JSONResponse:
    try:
        content_length = int(request.headers.get("content-length", "0"))
    except ValueError:
        content_length = 0
    if content_length > MAX_UPLOAD_BYTES:
        return _reject_upload(UPLOAD_TOO_LARGE, status_code=413)

    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_UPLOAD_BYTES:
            return _reject_upload(UPLOAD_TOO_LARGE, status_code=413)
        data.extend(chunk)
    try:
        body = json.loads(data)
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
        accepted=app.state.accepted,
        translog=getattr(app.state, "translog", None),
    )
    return _upload_response(result)
