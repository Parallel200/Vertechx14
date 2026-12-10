"""Exam terminal client: prove the terminal's files to the hub and fetch the paper.

This file runs on its own (`python -I -B client.py`), so the terminal needs no other project code.
"""

import argparse
import json
import sys
from hashlib import sha256
from http.client import HTTPConnection
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

CHECK_DOMAIN = b"ghostpaper/terminal-check/v1"


def measure(directory: Path) -> dict[str, str]:
    """Hash every file under `directory`.

    `__pycache__` is skipped because the client runs as a single script with -B and never loads it.
    """
    return {
        path.relative_to(directory).as_posix(): sha256(path.read_bytes()).hexdigest()
        for path in sorted(directory.rglob("*"))
        if path.is_file() and "__pycache__" not in path.relative_to(directory).parts
    }


def measurement_hash(files: dict[str, str]) -> bytes:
    return sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).digest()


def check_message(nonce: bytes, measurement: bytes) -> bytes:
    return CHECK_DOMAIN + nonce + measurement


def answer(terminal_id: str, key: Ed25519PrivateKey, nonce: bytes, directory: Path) -> dict[str, str]:
    """Measure the terminal now and sign the result together with the hub's nonce."""
    measurement = measurement_hash(measure(directory))
    return {
        "terminal_id": terminal_id,
        "nonce": nonce.hex(),
        "measurement": measurement.hex(),
        "signature": key.sign(check_message(nonce, measurement)).hex(),
    }


def post(hub: str, path: str, body: dict[str, str]) -> tuple[int, dict[str, str]]:
    connection = HTTPConnection(hub, timeout=10)
    try:
        connection.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch the exam paper from the hub")
    parser.add_argument("--hub", default="127.0.0.1:8001", help="host:port of the hub")
    parser.add_argument("--id", required=True, help="registered terminal id")
    parser.add_argument("--key", required=True, type=Path, help="raw Ed25519 terminal key")
    args = parser.parse_args()

    key = Ed25519PrivateKey.from_private_bytes(args.key.read_bytes())
    status, reply = post(args.hub, "/terminal/challenge", {"terminal_id": args.id})
    if status == 200:
        nonce = bytes.fromhex(reply["nonce"])
        body = answer(args.id, key, nonce, Path(__file__).resolve().parent)
        status, reply = post(args.hub, "/terminal/paper", body)
    if status != 200:
        print(f"REFUSED ({status}): {reply.get('detail')}")
        return 1
    print(f"PAPER RECEIVED: {reply['paper']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
