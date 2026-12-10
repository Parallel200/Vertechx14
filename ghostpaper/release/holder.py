"""Serve one trustee or time service's local approval page."""

import argparse
import json
from collections.abc import Callable
from datetime import datetime
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

import uvicorn
from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse

from ghostpaper.exam_folder import Holder, load_holder
from ghostpaper.localweb import local_pages, read_form
from ghostpaper.profile import load_profile
from ghostpaper.release.desk import _utc_now, early_refusal, release_slot
from ghostpaper.release.shares import GROUP_NAMES, TIME_SERVICE, _share_hash, encode_shares

DEFAULT_DESK = "http://127.0.0.1:8070"


def desk_transport(address: str) -> Callable:
    url = urlsplit(address)
    if (
        url.scheme not in ("http", "https")
        or not url.hostname
        or url.username is not None
        or url.path not in ("", "/")
        or url.query
        or url.fragment
    ):
        raise ValueError("desk must be an HTTP or HTTPS address")
    port = url.port
    connection = HTTPSConnection if url.scheme == "https" else HTTPConnection

    def send(path: str, payload: dict | None = None) -> dict:
        client = connection(url.hostname, port)
        try:
            if payload is None:
                client.request("GET", path)
            else:
                client.request("POST", path, json.dumps(payload), {"Content-Type": "application/json"})
            response = client.getresponse()
            if response.status not in (200, 409):
                raise ValueError("unexpected desk response")
            result = json.loads(response.read())
            if not isinstance(result, dict):
                raise ValueError("invalid desk response")
            return result
        finally:
            client.close()

    return send


def create_app(holder: Holder, *, send: Callable, now: Callable[[], datetime] = _utc_now) -> FastAPI:
    app = FastAPI(title="Ghost Paper holder", docs_url=None, redoc_url=None, openapi_url=None)
    templates = local_pages(app, Path(__file__).resolve().parent / "templates")
    profile = load_profile()
    # The page fetches the schedule so an early approval can be refused without a desk request.
    details: tuple[str, datetime, tuple[str, ...], dict] | None = None

    def page(request: Request, message: str = "", code: int = 200) -> HTMLResponse:
        releases = {}
        approval_counts = {}
        published = set()
        exam, starts_at = None, None
        if details is not None:
            exam, starts_at, keys, release_status = details
            for key in keys:
                slot = release_slot(key)
                if slot in holder.shares:
                    releases[key] = _share_hash(holder.shares[slot], exam, slot)[:8]
                    summary = release_status.get(key)
                    if not isinstance(summary, dict):
                        continue
                    if summary.get("published") is True:
                        published.add(key)
                    if isinstance(approved := summary.get("approved"), list):
                        approval_counts[key] = tuple(
                            sum(isinstance(name, str) and name.startswith(prefix) for name in approved)
                            for prefix in ("trustee-", "time-service-")
                        )
        return templates.TemplateResponse(
            request,
            "holder.html",
            {
                "name": holder.name,
                "group": GROUP_NAMES[holder.group],
                "exam": exam,
                "starts_at": starts_at,
                "releases": releases,
                "published": published,
                "approval_counts": approval_counts,
                "thresholds": profile.release,
                "locked": starts_at is not None and holder.group == TIME_SERVICE and now() < starts_at,
                "message": message,
                "refused": code >= 400,
            },
            status_code=code,
        )

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> HTMLResponse:
        nonlocal details
        try:
            status = send("/status")
            starts_at = datetime.fromisoformat(status["starts_at"])
            if starts_at.tzinfo is None:
                raise ValueError("missing start time offset")
            releases = status["releases"]
            details = (
                status["exam"],
                starts_at,
                tuple(releases),
                releases if isinstance(releases, dict) else {},
            )
        except (OSError, HTTPException, ValueError, KeyError, TypeError):
            details = None
            return page(request, "The release desk is unavailable.", 503)
        return page(request)

    @app.post("/approve", response_class=HTMLResponse)
    def approve(request: Request, form: Annotated[dict[str, str], Depends(read_form)]) -> HTMLResponse:
        key = form.get("release", "")
        current = details
        if current is None:
            return page(request, "Open the holder page to check the release desk first.", 409)
        exam, starts_at, keys, _ = current
        if holder.group == TIME_SERVICE and now() < starts_at:
            return page(request, early_refusal(holder.name, starts_at), 409)
        slot = release_slot(key)
        if key not in keys or slot not in holder.shares:
            return page(request, "Unknown release.", 409)
        share = encode_shares([holder.shares[slot]], exam=exam, slot=slot, profile=profile)
        try:
            result = send("/approve", {"release": key, "share": share.hex()})
            if result.get("ok") is True:
                label = "main papers" if key == "main" else f"reserve paper for centre {key}"
                return page(request, f"Approved {label}.")
            return page(request, result["reason"], 409)
        except (OSError, HTTPException, ValueError, KeyError, TypeError):
            return page(request, "The release desk is unavailable.", 503)

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("holder_file", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--desk", default=DEFAULT_DESK)
    args = parser.parse_args()
    try:
        holder = load_holder(args.holder_file)
        send = desk_transport(args.desk)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(f"cannot start the holder page: {exc}")
    port = args.port if args.port is not None else 8070 + 10 * holder.group + holder.index
    print(f"{holder.name}: http://127.0.0.1:{port}", flush=True)
    uvicorn.run(create_app(holder, send=send), host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
