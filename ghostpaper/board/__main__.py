"""Serve the board for one exam folder: uploads from the hubs, and a page for the board's staff.

Run `python -m ghostpaper.board exam/`. The page only opens on this computer.
"""

import argparse
from pathlib import Path

import uvicorn

from ghostpaper.board.accepted import AcceptedRecords
from ghostpaper.board.app import app
from ghostpaper.board.keys import KeyRegistry
from ghostpaper.board.pages import create_pages
from ghostpaper.exam_folder import SLOTS, BoardFolder, load_board
from ghostpaper.hub.serve import serve
from ghostpaper.integrity.audit import AuditLog
from ghostpaper.integrity.translog import TransparencyLog


def use_exam(board: BoardFolder) -> None:
    """Point the upload service at one exam's keys and logs."""
    keys = KeyRegistry.load(board.keys)
    app.state.hub_keys, app.state.terminal_keys = keys.hubs, keys.terminals
    app.state.boot = board.boot
    app.state.slots = set(SLOTS)
    app.state.audit = AuditLog(board.path / "audit.jsonl")
    app.state.accepted = AcceptedRecords(board.path / "accepted.sqlite")
    app.state.translog = TransparencyLog(board.translog)


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve the board for one exam folder.")
    parser.add_argument("exam", type=Path, help="exam folder written by ghostpaper.setup")
    parser.add_argument("--host", default="127.0.0.1", help="address for uploads (default: this computer)")
    parser.add_argument("--port", type=int, default=8000, help="port for uploads (default: 8000)")
    parser.add_argument("--page-port", type=int, default=8060, help="port for the board page (default: 8060)")
    args = parser.parse_args()
    try:
        board = load_board(args.exam)
        use_exam(board)
    except (OSError, ValueError, KeyError) as exc:
        parser.error(f"cannot open the exam folder: {exc}")
    pages = create_pages(
        board, audit=app.state.audit, translog=app.state.translog, accepted=app.state.accepted
    )
    with serve(pages, port=args.page_port) as page:
        print(f"Board page: http://{page}")
        print(f"Uploads:    http://{args.host}:{args.port}/uploads", flush=True)
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
