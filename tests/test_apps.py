import ast
from pathlib import Path

from fastapi.testclient import TestClient
from starlette.datastructures import State

from ghostpaper.board.accepted import AcceptedRecords
from ghostpaper.board.app import app as board_app
from ghostpaper.hub.app import app as hub_app
from ghostpaper.integrity.audit import AuditLog

ROOT = Path(__file__).resolve().parent.parent


def test_health_endpoints(tmp_path, monkeypatch):
    state = State(
        {
            "hub_keys": {},
            "terminal_keys": None,
            "audit": AuditLog(tmp_path / "audit.jsonl"),
            "accepted": AcceptedRecords(tmp_path / "accepted.sqlite"),
        }
    )
    monkeypatch.setattr(board_app, "state", state)
    assert TestClient(board_app).get("/health").json() == {"service": "board", "exam": "VTX14"}
    assert TestClient(hub_app).get("/health").json() == {"service": "hub", "exam": "VTX14"}


def test_hub_never_imports_board():
    """Trust boundary: centre-side code must not pull in exam-authority code."""
    for path in (ROOT / "ghostpaper" / "hub").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            assert not any(n.startswith("ghostpaper.board") for n in names), f"{path} imports board code"
