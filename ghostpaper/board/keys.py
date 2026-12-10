"""Register the public keys the board uses to verify uploads."""

import argparse
import json
import os
import re
from base64 import b64decode, b64encode
from pathlib import Path
from tempfile import NamedTemporaryFile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from ghostpaper.board.uploads import centre_label


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate registry field {key!r}")
        result[key] = value
    return result


def _decode_key(value: object) -> bytes:
    if not isinstance(value, str):
        raise ValueError("public key must be a base64 string")
    raw = b64decode(value, validate=True)
    if b64encode(raw).decode("ascii") != value:
        raise ValueError("public key must use canonical base64")
    return raw


def _public_key(raw: bytes) -> Ed25519PublicKey:
    if not isinstance(raw, bytes):
        raise ValueError("public key must be raw bytes")
    return Ed25519PublicKey.from_public_bytes(raw)


class KeyRegistry:
    def __init__(self) -> None:
        self.hubs: dict[str, Ed25519PublicKey] = {}
        self.terminals: dict[str, Ed25519PublicKey] = {}

    def add_hub(self, centre: str, public_key: bytes) -> None:
        if not isinstance(centre, str) or not re.fullmatch(r"C[0-9]{3,5}", centre):
            raise ValueError("centre must be a label like C042")
        number = int(centre[1:])
        if not 1 <= number <= 65535 or centre != centre_label(number):
            raise ValueError("centre must use the board label for a number in 1..65535")
        self.hubs[centre] = _public_key(public_key)

    def add_terminal(self, candidate_id: str, public_key: bytes) -> None:
        if not isinstance(candidate_id, str) or not candidate_id:
            raise ValueError("candidate_id must be a non-empty string")
        candidate_id.encode("utf-8")
        self.terminals[candidate_id] = _public_key(public_key)

    @classmethod
    def load(cls, path: str | Path) -> "KeyRegistry":
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
        except RecursionError as exc:
            raise ValueError("registry JSON is nested too deeply") from exc
        if not isinstance(data, dict) or data.keys() != {"hubs", "terminals"}:
            raise ValueError("registry must contain hubs and terminals")
        hubs, terminals = data["hubs"], data["terminals"]
        if not isinstance(hubs, dict) or not isinstance(terminals, dict):
            raise ValueError("hubs and terminals must be JSON objects")

        registry = cls()
        for centre, key in hubs.items():
            registry.add_hub(centre, _decode_key(key))
        for candidate_id, key in terminals.items():
            registry.add_terminal(candidate_id, _decode_key(key))
        return registry

    def save(self, path: str | Path) -> None:
        path = Path(path)
        data = {
            "hubs": {
                centre: b64encode(key.public_bytes_raw()).decode("ascii") for centre, key in self.hubs.items()
            },
            "terminals": {
                candidate: b64encode(key.public_bytes_raw()).decode("ascii")
                for candidate, key in self.terminals.items()
            },
        }
        temp = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
        temp_path = Path(temp.name)
        try:
            with temp:
                json.dump(data, temp, indent=2, sort_keys=True)
                temp.write("\n")
            os.replace(temp_path, path)
        finally:
            temp_path.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    hub = commands.add_parser("hub")
    hub.add_argument("centre", metavar="CENTRE_LABEL")
    hub.add_argument("keyfile", type=Path)
    terminal = commands.add_parser("terminal")
    terminal.add_argument("candidate", metavar="CANDIDATE")
    terminal.add_argument("keyfile", type=Path)
    args = parser.parse_args()

    try:
        try:
            registry = KeyRegistry.load(args.registry)
        except FileNotFoundError:
            registry = KeyRegistry()
        raw = args.keyfile.read_bytes()
        if args.command == "hub":
            registry.add_hub(args.centre, raw)
        else:
            registry.add_terminal(args.candidate, raw)
        args.registry.parent.mkdir(parents=True, exist_ok=True)
        registry.save(args.registry)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
