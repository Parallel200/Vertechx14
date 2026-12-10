"""Entry point of the terminal image: prove the verified boot, then show the exam page.

Runs in the image as `python3 -B -m ghostpaper.terminal.image`.
"""

import argparse
import sys
import threading
import time
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostpaper.terminal.client import DEFAULT_CA, hub_sender, post
from ghostpaper.terminal.exam import create_app
from ghostpaper.terminal.tpm import load_key, quote, quoted_data, terminal_id

PORT = 8002


def demo_candidate() -> int:
    """Stand in for a candidate, because the demo machine has no screen: open the page and submit once."""
    address = f"127.0.0.1:{PORT}"
    connection = HTTPConnection(address, timeout=30)
    connection.request("GET", "/")
    response = connection.getresponse()
    page = response.read().decode()
    if response.status != 200:
        print(f"REFUSED ({response.status}): {page}")
        return 1
    print(f"EXAM PAGE SHOWN: {page.count('<fieldset>')} questions")
    status, reply = post(address, "/submit", {"answers": {}})
    if status != 200:
        print(f"SHEET REJECTED ({status}): {reply.get('detail')}")
        return 1
    print(f"SHEET ACCEPTED: {reply['sheet_hash']}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Show the exam after a verified boot")
    parser.add_argument("--hub", required=True, help="host:port of the hub")
    parser.add_argument("--ca", type=Path, default=DEFAULT_CA, help="board CA certificate")
    parser.add_argument("--demo", action="store_true", help="submit a blank sheet automatically and exit")
    args = parser.parse_args()

    try:
        send = hub_sender(args.ca)
    except OSError:
        print("REFUSED: cannot reach a trusted hub")
        return 1

    with TemporaryDirectory() as temporary:
        work = Path(temporary)
        identity = terminal_id(load_key(work))
        key = Ed25519PrivateKey.generate()  # lives in memory for this boot only
        public_key = key.public_key().public_bytes_raw()

        def prove(nonce: bytes) -> dict[str, str]:
            message, signature = quote(work, quoted_data(nonce, public_key))
            return {
                "terminal_id": identity,
                "nonce": nonce.hex(),
                "measurement": message.hex(),
                "signature": signature.hex(),
                "signing_key": public_key.hex(),
            }

        app = create_app(identity, key, args.hub, send=send, prove=prove)
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning"))
        if not args.demo:
            server.run()
            return 0
        threading.Thread(target=server.run, daemon=True).start()
        while not server.started:  # the service's start timeout bounds this
            time.sleep(0.05)
        return demo_candidate()


if __name__ == "__main__":
    sys.exit(main())
