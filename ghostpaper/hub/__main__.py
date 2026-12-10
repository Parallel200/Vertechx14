"""Run a centre's hub, or send one operator step to the running hub.

`python -m ghostpaper.hub --centre exam/centres/C042` serves the terminals over TLS and the operator's page on
this computer only. The steps `unlock`, `start`, `close`, `send` and `status` do the same as the page.
"""

import argparse
import json
import os
import sys
from getpass import getpass
from http.client import HTTPConnection
from pathlib import Path

import uvicorn

from ghostpaper.hub.app import app as hub_app
from ghostpaper.hub.centre import Centre
from ghostpaper.hub.operator import create_operator_app
from ghostpaper.hub.serve import serve

STEPS = ("status", "unlock", "start", "close", "send")


def send_step(step: str, port: int) -> int:
    """Ask the running hub to do one step."""
    body = {}
    if step == "unlock":
        release = input("Release message or the 17 words: ")
        body = {"release": release, "pins": [getpass("First PIN: "), getpass("Second PIN: ")]}
    address = f"127.0.0.1:{port}"
    headers = {"Content-Type": "application/json", "Origin": f"http://{address}"}
    connection = HTTPConnection(address, timeout=60)
    try:
        connection.request("GET" if step == "status" else "POST", f"/{step}", json.dumps(body), headers)
        response = connection.getresponse()
        reply = json.loads(response.read())
    except (OSError, ValueError):
        print(f"No hub answers at {address}. Start it with --centre.", file=sys.stderr)
        return 1
    finally:
        connection.close()
    if response.status != 200:
        print(f"Not done: {reply['detail']}", file=sys.stderr)
        return 1
    for name, value in reply.items():
        print(f"{name}: {value}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", nargs="?", choices=STEPS, help="send this step to the running hub")
    parser.add_argument("--centre", type=Path, help="the centre's folder; runs the hub")
    parser.add_argument("--check", choices=("files", "boot"), default="files", help="terminal check")
    parser.add_argument("--host", default="127.0.0.1", help="address for the terminals, or 0.0.0.0")
    parser.add_argument("--port", type=int, default=8001, help="TLS port for the terminals")
    parser.add_argument("--operator-port", type=int, default=8003)
    parser.add_argument("--board", default="http://127.0.0.1:8000", help="the board's address")
    args = parser.parse_args()
    if (args.step is None) == (args.centre is None):
        parser.error("give either --centre to run the hub, or one step for a running hub")
    if args.step is not None:
        return send_step(args.step, args.operator_port)

    os.umask(0o077)  # the answers are private to the person running the hub
    try:
        centre = Centre(args.centre, hub_app, board=args.board, check=args.check)
    except (OSError, ValueError, KeyError) as exc:
        print(f"Cannot use {args.centre}: {exc}", file=sys.stderr)
        return 1
    tls = centre.folder.certificates
    with serve(create_operator_app(centre, args.operator_port), args.operator_port) as operator:
        print(f"Operator page: http://{operator} (this computer only)", flush=True)
        print(f"Terminals: https://{args.host}:{args.port}. Press Ctrl+C to stop.", flush=True)
        uvicorn.run(
            hub_app,
            host=args.host,
            port=args.port,
            log_level="warning",
            ssl_certfile=tls / "hub.pem",
            ssl_keyfile=tls / "hub.key",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
