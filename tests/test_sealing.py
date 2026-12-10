import json
from hashlib import sha256
from secrets import token_bytes

import pytest

from ghostpaper.sealing.keys import (
    generate_board_key,
    generate_device_key,
    key_id,
    load_board_key,
    load_board_public_key,
    load_device_key,
    load_device_public_key,
    save_key,
)
from ghostpaper.sealing.package import open_package, seal

PAPER = b"Paper for centre 42"


@pytest.fixture
def sealed():
    board, device = generate_board_key(), generate_device_key()
    R = token_bytes(16)
    package, manifest = seal(
        PAPER,
        R=R,
        device_pub=device.public_key(),
        exam="VTX14",
        slot=1,
        centre=42,
        version=1,
        board_key=board,
        share_hashes={"trustee 1": sha256(b"share").hexdigest()},
    )
    hub = {"R": R, "device_priv": device, "board_pub": board.public_key(), "my_centre": 42}
    return package, manifest, hub, board


@pytest.mark.parametrize(
    ("generate", "load_private", "load_public"),
    [
        (generate_board_key, load_board_key, load_board_public_key),
        (generate_device_key, load_device_key, load_device_public_key),
    ],
)
def test_raw_key_files(tmp_path, generate, load_private, load_public):
    private = generate()
    public = private.public_key()
    private_path, public_path = tmp_path / "private", tmp_path / "public"
    save_key(private_path, private)
    save_key(public_path, public)
    assert (
        private_path.read_bytes()
        == load_private(private_path).private_bytes_raw()
        == private.private_bytes_raw()
    )
    assert (
        public_path.read_bytes() == load_public(public_path).public_bytes_raw() == public.public_bytes_raw()
    )
    assert key_id(public_path.read_bytes()) == sha256(public_path.read_bytes()).digest()[:8]


def test_json_round_trip(sealed):
    package, manifest, hub, _ = sealed
    package, manifest = json.loads(json.dumps([package, manifest]))
    assert open_package(package, manifest, manifest["signature"], **hub) == PAPER


def test_centre_and_device_key_must_match(sealed):
    package, manifest, hub, _ = sealed
    with pytest.raises(ValueError, match="different centre"):
        open_package(package, manifest, manifest["signature"], **(hub | {"my_centre": 43}))
    with pytest.raises(ValueError, match="different device key"):
        open_package(
            package, manifest, manifest["signature"], **(hub | {"device_priv": generate_device_key()})
        )


@pytest.mark.parametrize(("field", "value"), [("exam", "OTHER"), ("slot", 2), ("centre", 43), ("version", 2)])
def test_package_context_must_match_manifest(sealed, field, value):
    package, manifest, hub, _ = sealed
    with pytest.raises(ValueError, match="package context"):
        open_package(package | {field: value}, manifest, manifest["signature"], **hub)


def test_release_secret_must_match(sealed):
    package, manifest, hub, _ = sealed
    R = hub["R"]
    wrong_R = bytes([R[0] ^ 1]) + R[1:]
    with pytest.raises(ValueError, match="release secret"):
        open_package(package, manifest, manifest["signature"], **(hub | {"R": wrong_R}))


def test_edited_ciphertext_fails_hash_and_authentication(sealed):
    package, manifest, hub, board = sealed
    ciphertext = bytes.fromhex(package["ciphertext"])
    package["ciphertext"] = (bytes([ciphertext[0] ^ 1]) + ciphertext[1:]).hex()
    with pytest.raises(ValueError, match="package hash"):
        open_package(package, manifest, manifest["signature"], **hub)

    manifest.pop("signature")
    manifest["package_hash"] = sha256(
        json.dumps(package, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    signature = board.sign(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hex()
    with pytest.raises(ValueError, match="package authentication"):
        open_package(package, manifest, signature, **hub)


def test_manifest_must_be_signed_by_pinned_board(sealed):
    package, manifest, hub, _ = sealed
    manifest.pop("signature")
    signature = generate_board_key().sign(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    )
    with pytest.raises(ValueError, match="invalid board manifest signature"):
        open_package(package, manifest, signature.hex(), **hub)


def test_share_hashes_are_signed(sealed):
    package, manifest, hub, _ = sealed
    manifest["share_hashes"]["trustee 1"] = sha256(b"different share").hexdigest()
    with pytest.raises(ValueError, match="invalid board manifest signature"):
        open_package(package, manifest, manifest["signature"], **hub)
