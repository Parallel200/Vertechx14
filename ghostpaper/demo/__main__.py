"""Serve the Parallel200 demo."""

import argparse
from pathlib import Path

import uvicorn

from .app import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--dir", type=Path, help="directory containing scenario.json")
    args = parser.parse_args()
    uvicorn.run(create_app(directory=args.dir), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
