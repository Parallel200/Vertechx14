"""A read-only demo app, separate from the hub and board services."""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader
from markupsafe import Markup

from .scenario import Scenario, build_scenario

HERE = Path(__file__).resolve().parent
PAGES = {
    "overview": ("/", "Overview"),
    "release": ("/release", "Release"),
    "exam": ("/exam", "Exam"),
    "attribution": ("/attribution", "Attribution"),
    "fairness": ("/fairness", "Fairness"),
    "log": ("/log", "Log"),
}


def fairness_chart(reports: list[dict]) -> Markup | None:
    try:
        from matplotlib import rc_context
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
    except ImportError:
        return None

    with rc_context({"svg.hashsalt": "ghostpaper-fairness", "svg.fonttype": "none", "text.usetex": False}):
        figure = Figure(figsize=(10, 4), layout="constrained")
        FigureCanvasAgg(figure)
        axis = figure.subplots()
        for index, report in enumerate(reports):
            passed = report["passed"]
            axis.bar(
                [index + offset for offset in (-0.23, 0, 0.23)],
                [report["spread_marks"][f"ability_{ability}"] for ability in ("-1", "0", "+1")],
                width=0.19,
                color="#0aac23" if passed else "#dc3c3d",
            )
        limit = reports[0]["spread_limit"]
        axis.axhline(limit, color="#0b0b0b", linestyle="--", label=f"limit {limit:g}")
        axis.legend(loc="upper left")
        labels = [
            f"Seed {int(report['seed'])} · " + ("PASS" if report["passed"] else "FAIL") for report in reports
        ]
        axis.set_xticks(range(len(labels)), labels)
        axis.set_ylabel("Spread (marks)")
        axis.set_xlabel("Within each group, ability −1 / 0 / +1")
        axis.set_title("Expected-score spread by seed and ability")
        output = StringIO()
        figure.savefig(output, format="svg", metadata={"Date": None, "Creator": None})
    svg = output.getvalue()
    # Only the plot renderer supplies markup. All labels above are fixed or numeric.
    return Markup(svg[svg.index("<svg") :])  # noqa: S704


def create_app(*, directory: Path | None = None, scenario: Scenario | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        env_dir = os.getenv("GHOSTPAPER_DEMO_DIR")
        data_dir = directory if directory is not None else (Path(env_dir) if env_dir else None)
        if scenario is not None:
            app.state.scenario = scenario
        elif data_dir is not None:
            app.state.scenario = Scenario.load(data_dir)
        else:
            with TemporaryDirectory(prefix="ghostpaper-demo-") as folder:
                app.state.scenario = build_scenario(Path(folder))
        app.state.chart = fairness_chart(app.state.scenario.fairness)
        yield

    app = FastAPI(
        title="Parallel200 demo", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(env=Environment(loader=FileSystemLoader(HERE / "templates"), autoescape=True))

    def render(request: Request, page: str, **context: object) -> HTMLResponse:
        return templates.TemplateResponse(
            request=request,
            name=f"{page}.html",
            context={"scenario": app.state.scenario, "page": page, "pages": PAGES, **context},
        )

    @app.get("/", response_class=HTMLResponse)
    def overview(request: Request) -> HTMLResponse:
        return render(request, "overview")

    @app.get("/release", response_class=HTMLResponse)
    def release(request: Request) -> HTMLResponse:
        return render(request, "release")

    @app.get("/exam", response_class=HTMLResponse)
    def exam(request: Request, edit: bool = False) -> HTMLResponse:
        return render(request, "exam", edit=edit)

    @app.get("/attribution", response_class=HTMLResponse)
    def attribution(request: Request) -> HTMLResponse:
        return render(request, "attribution")

    @app.get("/fairness", response_class=HTMLResponse)
    def fairness(request: Request) -> HTMLResponse:
        return render(request, "fairness", chart=app.state.chart)

    @app.get("/log", response_class=HTMLResponse)
    def log(request: Request) -> HTMLResponse:
        return render(request, "log")

    return app


app = create_app()
