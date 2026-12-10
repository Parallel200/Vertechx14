"""Run an unmodified and a modified terminal against a real hub on localhost."""

import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostpaper import terminal
from ghostpaper.hub.app import app
from ghostpaper.hub.serve import serve
from ghostpaper.hub.terminals import TerminalGate
from ghostpaper.sealing.keys import generate_board_key, save_key
from ghostpaper.sealing.terminals import approve_terminal
from ghostpaper.sealing.tls import write_certificates
from ghostpaper.terminal.client import answer, hub_sender

SOURCE = Path(terminal.__file__).parent


def run_terminal(directory: Path, hub: str, terminal_id: str, key: Path) -> bool:
    command = [sys.executable, "-I", "-B", directory / "client.py"]
    command += ["--hub", hub, "--id", terminal_id, "--key", key]
    result = subprocess.run(command, capture_output=True, text=True, timeout=30)  # noqa: S603
    print(f"   {(result.stdout or result.stderr).strip()}")
    return result.returncode == 0


def main() -> int:
    with TemporaryDirectory() as temporary:
        work = Path(temporary)
        write_certificates(work)
        ca = work / "board-ca.pem"
        send = hub_sender(ca)
        genuine, modified = work / "genuine", work / "modified"
        for copy in (genuine, modified):
            shutil.copytree(SOURCE, copy, ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copyfile(ca, copy / ca.name)

        board_key, terminal_key = generate_board_key(), Ed25519PrivateKey.generate()
        manifest = approve_terminal(genuine, board_key)
        app.state.terminal_gate = TerminalGate(
            board_key.public_key(), manifest, {"seat-01": terminal_key.public_key()}
        )
        app.state.paper = "Exam paper for centre 1"
        key_file, unknown_key_file = work / "terminal-key", work / "unknown-key"
        save_key(key_file, terminal_key)
        save_key(unknown_key_file, Ed25519PrivateKey.generate())
        with serve(app, certificates=work) as hub:
            print(f"Board approved {len(manifest['files'])} terminal files; hub listening on {hub}")
            outcomes = []

            print("\n1. Unmodified terminal")
            outcomes.append(run_terminal(genuine, hub, "seat-01", key_file))

            print("\n2. Same terminal, one byte of client.py changed")
            client = bytearray((modified / "client.py").read_bytes())
            position = client.index(b"Exam terminal")
            client[position] ^= 0x20
            (modified / "client.py").write_bytes(client)
            outcomes.append(run_terminal(modified, hub, "seat-01", key_file))

            print("\n3. Replay of an earlier accepted answer")
            _, challenge = send(hub, "/terminal/challenge", {"terminal_id": "seat-01"})
            recorded = answer("seat-01", terminal_key, bytes.fromhex(challenge["nonce"]), genuine)
            first, _ = send(hub, "/terminal/paper", recorded)
            replayed, reply = send(hub, "/terminal/paper", recorded)
            print(f"   first use: {first}; replay: REFUSED ({replayed}): {reply.get('detail')}")
            outcomes.append(first == 200 and replayed == 200)

            print("\n4. Terminal with an unregistered key")
            outcomes.append(run_terminal(genuine, hub, "seat-01", unknown_key_file))

    passed = outcomes == [True, False, False, False] and first == 200
    print(f"\n{'All four results as expected' if passed else 'UNEXPECTED RESULT'}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
