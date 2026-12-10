"""Shared parts of the plain operator pages: localhost-only access, forms and the page style."""

from collections.abc import Callable
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader

LOCAL_NAMES = {"127.0.0.1", "localhost"}
DEMO = Path(__file__).resolve().parent / "demo"
MAX_FORM_BYTES = 64 * 1024


def is_local(request: Request, post_allowed: Callable[[Request], bool | None] | None = None) -> bool:
    """Refuse other host names (DNS rebinding) and posts sent by other sites."""
    host = request.headers.get("host", "")
    if urlsplit(f"//{host}").hostname not in LOCAL_NAMES:
        return False
    if request.method == "POST" and post_allowed is not None:
        allowed = post_allowed(request)
        if allowed is not None:
            return allowed
    return request.method in ("GET", "HEAD") or request.headers.get("origin") == f"http://{host}"


def local_pages(
    app: FastAPI, templates: Path, *, post_allowed: Callable[[Request], bool | None] | None = None
) -> Jinja2Templates:
    """Limit `app` to this computer and return its templates, which can use the demo macros."""

    @app.middleware("http")
    async def only_local(request: Request, call_next):
        if not is_local(request, post_allowed):
            return PlainTextResponse("Open this page on this computer.", status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
        return response

    app.mount("/static", StaticFiles(directory=DEMO / "static"), name="static")
    loader = FileSystemLoader([templates, DEMO / "templates"])
    return Jinja2Templates(env=Environment(loader=loader, autoescape=True))


async def read_form(request: Request) -> dict[str, str]:
    """Read a small URL-encoded form."""
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_FORM_BYTES:
            return {}
    return dict(parse_qsl(body.decode("utf-8", "replace")))
