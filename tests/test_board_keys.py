import json
import subprocess
import sys
from base64 import b64encode

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostpaper.board.keys import KeyRegistry
from ghostpaper.sealing.keys import save_key


def test_registry_round_trip(tmp_path):
    path = tmp_path / "keys.json"
    registry = KeyRegistry()
    hub = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    terminal = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    registry.add_hub("C042", hub)
    registry.add_terminal("C042-001", terminal)
    registry.save(path)

    assert json.loads(path.read_text()) == {
        "hubs": {"C042": b64encode(hub).decode()},
        "terminals": {"C042-001": b64encode(terminal).decode()},
    }
    loaded = KeyRegistry.load(path)
    assert loaded.hubs["C042"].public_bytes_raw() == hub
    assert loaded.terminals["C042-001"].public_bytes_raw() == terminal


@pytest.mark.parametrize("centre", [0, True, "42", "C42", "C000", "C0042", "C65536", "C+42", "C０４２"])
def test_invalid_centre(centre):
    with pytest.raises(ValueError, match="centre"):
        KeyRegistry().add_hub(centre, bytes(32))


@pytest.mark.parametrize("centre", ["C001", "C1000", "C65535"])
def test_valid_centre(centre):
    registry = KeyRegistry()
    registry.add_hub(centre, bytes(32))
    assert centre in registry.hubs


def test_invalid_key_and_candidate():
    registry = KeyRegistry()
    with pytest.raises(ValueError):
        registry.add_hub("C042", bytes(31))
    with pytest.raises(ValueError):
        registry.add_terminal("C042-001", bytes(33))
    with pytest.raises(ValueError, match="candidate_id"):
        registry.add_terminal("", bytes(32))


@pytest.mark.parametrize(
    "content",
    [
        "{",
        "{}",
        '{"hubs":[],"terminals":{}}',
        '{"hubs":{},"hubs":{},"terminals":{}}',
        '{"hubs":{"42":"AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="},"terminals":{}}',
        '{"hubs":{"C042":"YQ=="},"terminals":{}}',
        '{"hubs":{},"terminals":{"C042-001":"%"}}',
    ],
)
def test_invalid_registry(tmp_path, content):
    path = tmp_path / "keys.json"
    path.write_text(content)
    with pytest.raises(ValueError):
        KeyRegistry.load(path)


def test_register_keys_cli(tmp_path):
    path = tmp_path / "data" / "keys.json"
    hub = Ed25519PrivateKey.generate().public_key()
    terminal = Ed25519PrivateKey.generate().public_key()
    for kind, identifier, key in (("hub", "C042", hub), ("terminal", "C042-001", terminal)):
        keyfile = tmp_path / f"{kind}.pub"
        save_key(keyfile, key)
        subprocess.run(  # noqa: S603
            [
                sys.executable,
                "-m",
                "ghostpaper.board.keys",
                "--registry",
                str(path),
                kind,
                identifier,
                str(keyfile),
            ],
            check=True,
        )

    registry = KeyRegistry.load(path)
    assert registry.hubs["C042"].public_bytes_raw() == hub.public_bytes_raw()
    assert registry.terminals["C042-001"].public_bytes_raw() == terminal.public_bytes_raw()
