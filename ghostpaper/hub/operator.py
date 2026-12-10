"""The centre operator's page. Serve it on loopback only: it has no login beyond the two PINs."""

from collections.abc import Awaitable, Callable
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, PlainTextResponse
from jinja2 import Environment, FileSystemLoader
from pydantic import BaseModel, Field

import ghostpaper
from ghostpaper.hub.centre import Centre

STYLE = Path(ghostpaper.__file__).with_name("demo") / "static" / "demo.css"
PAGE = Environment(
    loader=FileSystemLoader(Path(__file__).with_name("templates")), autoescape=True
).get_template("operator.html")


class Unlock(BaseModel):
    release: str = Field(max_length=1000)
    pins: tuple[str, str]


def create_operator_app(centre: Centre, port: int) -> FastAPI:
    app = FastAPI(title="Ghost Paper centre operator", docs_url=None, redoc_url=None, openapi_url=None)
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    @app.middleware("http")
    async def same_site(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        """Refuse requests that another website makes through the operator's browser."""
        host = request.headers.get("host")
        if host not in hosts:
            return PlainTextResponse("unknown host", 403)
        if request.method != "GET" and request.headers.get("origin") != f"http://{host}":
            return PlainTextResponse("request came from another site", 403)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
        response.headers["Cache-Control"] = "no-store"
        return response

    def run(action: Callable[[], None]) -> dict:
        try:
            action()
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return centre.status()

    @app.get("/", response_class=HTMLResponse)
    def page() -> str:
        return PAGE.render(centre.status())

    @app.get("/style.css")
    def style() -> Response:
        return Response(STYLE.read_bytes(), media_type="text/css")

    @app.get("/status")
    def status() -> dict:
        return centre.status()

    @app.post("/unlock")
    def unlock(body: Unlock) -> dict:
        return run(lambda: centre.unlock(body.release, body.pins))

    @app.post("/start")
    def start() -> dict:
        return run(centre.start)

    @app.post("/close")
    def close() -> dict:
        return run(centre.close)

    @app.post("/send")
    def send() -> dict:
        return run(centre.send)

    return app
