"""Encrypt a paper for one hub and sign its manifest."""

import json
from collections.abc import Mapping
from hashlib import sha256
from secrets import token_bytes
from struct import Struct, error
from typing import TypedDict

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from ghostpaper.integrity.translog import TransparencyLog
from ghostpaper.sealing.keys import key_id

CONTEXT = Struct(">32sBII")


class Context(TypedDict):
    exam: str
    slot: int
    centre: int
    version: int


class Package(Context):
    eph_pub: str
    nonce: str
    ciphertext: str


class Manifest(Context):
    device_key_id: str
    package_hash: str
    release_hash: str
    share_hashes: dict[str, str]
    signature: str


def _context_bytes(context: Context) -> bytes:
    exam_digest = sha256(context["exam"].encode()).digest()
    try:
        return CONTEXT.pack(exam_digest, context["slot"], context["centre"], context["version"])
    except error as exc:
        raise ValueError("context requires an 8-bit slot and 32-bit centre and version") from exc


def _json(data: Mapping[str, object]) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()


def _derive_key(secret: bytes, context: bytes, private: X25519PrivateKey, public: X25519PublicKey) -> bytes:
    shared = private.exchange(public)
    return HKDF(hashes.SHA256(), 32, salt=b"ghostpaper/v1", info=context).derive(secret + shared)


def check_release_secret(R: bytes, manifest: Manifest) -> None:
    if len(R) != 16 or sha256(R).hexdigest() != manifest["release_hash"]:
        raise ValueError("release secret does not match the manifest")


def seal(
    paper: bytes,
    *,
    R: bytes,
    device_pub: X25519PublicKey,
    exam: str,
    slot: int,
    centre: int,
    version: int,
    board_key: Ed25519PrivateKey,
    share_hashes: Mapping[str, str] | None = None,
    translog: TransparencyLog | None = None,
) -> tuple[Package, Manifest]:
    if len(R) != 16:
        raise ValueError("release secret must be 16 bytes")
    context = Context(exam=exam, slot=slot, centre=centre, version=version)
    info = _context_bytes(context)
    device_id = key_id(device_pub.public_bytes_raw())
    ephemeral = X25519PrivateKey.generate()
    key = _derive_key(R, info, ephemeral, device_pub)
    nonce = token_bytes(12)
    ciphertext = AESGCM(key).encrypt(nonce, paper, info + device_id)
    package = Package(
        **context,
        eph_pub=ephemeral.public_key().public_bytes_raw().hex(),
        nonce=nonce.hex(),
        ciphertext=ciphertext.hex(),
    )
    manifest = {
        **context,
        "device_key_id": device_id.hex(),
        "package_hash": sha256(_json(package)).hexdigest(),
        "release_hash": sha256(R).hexdigest(),
        "share_hashes": dict(share_hashes or {}),
    }
    signature = board_key.sign(_json(manifest)).hex()
    if translog is not None:
        translog.append("package_sealed", {**context, "package_hash": manifest["package_hash"]})
    return package, {**manifest, "signature": signature}


def open_package(
    package: Package,
    manifest: Manifest,
    sig: str,
    *,
    R: bytes,
    device_priv: X25519PrivateKey,
    board_pub: Ed25519PublicKey,
    my_centre: int,
) -> bytes:
    signed_fields = {field: value for field, value in manifest.items() if field != "signature"}
    try:
        board_pub.verify(bytes.fromhex(sig), _json(signed_fields))
    except (InvalidSignature, ValueError) as exc:
        raise ValueError("invalid board manifest signature") from exc

    if manifest["centre"] != my_centre:
        raise ValueError("manifest is for a different centre")
    if any(package[field] != manifest[field] for field in ("exam", "slot", "centre", "version")):
        raise ValueError("package context does not match the manifest")
    check_release_secret(R, manifest)
    device_id = key_id(device_priv.public_key().public_bytes_raw())
    if device_id.hex() != manifest["device_key_id"]:
        raise ValueError("package is for a different device key")
    if sha256(_json(package)).hexdigest() != manifest["package_hash"]:
        raise ValueError("package hash does not match the manifest")

    info = _context_bytes(package)
    try:
        ephemeral = X25519PublicKey.from_public_bytes(bytes.fromhex(package["eph_pub"]))
        key = _derive_key(R, info, device_priv, ephemeral)
        return AESGCM(key).decrypt(
            bytes.fromhex(package["nonce"]), bytes.fromhex(package["ciphertext"]), info + device_id
        )
    except InvalidTag as exc:
        raise ValueError("package authentication failed") from exc
    except ValueError as exc:
        raise ValueError("invalid encrypted package fields") from exc
