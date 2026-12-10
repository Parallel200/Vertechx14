"""Encrypt a centre's device key with a key derived from both PINs."""

import os

from argon2.low_level import Type, hash_secret_raw
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_VERSION = 1
_KDF = {"time_cost": 3, "memory_cost": 65536, "parallelism": 1, "hash_len": 32}


class WrongPins(ValueError):
    """The PINs could not authenticate the sealed device key."""


def _cipher(pins: tuple[str, ...], salt: bytes) -> AESGCM:
    if len(pins) != 2:
        raise ValueError("two PINs are required")
    encoded = [pin.encode("utf-8") for pin in pins]
    secret = b"".join(len(pin).to_bytes(4, "big") + pin for pin in encoded)
    return AESGCM(hash_secret_raw(secret, salt, type=Type.ID, **_KDF))


def _aad(centre: int) -> bytes:
    return b"ghostpaper device key v%d|C%03d" % (_VERSION, centre)


def seal_device_key(key: X25519PrivateKey, pins: tuple[str, str], centre: int) -> dict:
    salt, nonce = os.urandom(16), os.urandom(12)
    ciphertext = _cipher(pins, salt).encrypt(nonce, key.private_bytes_raw(), _aad(centre))
    return {
        "version": _VERSION,
        "kdf": {"type": "argon2id", **_KDF},
        "salt": salt.hex(),
        "nonce": nonce.hex(),
        "ciphertext": ciphertext.hex(),
    }


def _read_hex(box: dict, field: str, size: int) -> bytes:
    value = box.get(field)
    if not isinstance(value, str) or len(value) != 2 * size:
        raise ValueError(f"invalid sealed device key {field}")
    try:
        decoded = bytes.fromhex(value)
    except ValueError as exc:
        raise ValueError(f"invalid sealed device key {field}") from exc
    if len(decoded) != size:
        raise ValueError(f"invalid sealed device key {field}")
    return decoded


def open_device_key(box: dict, pins: tuple[str, ...], centre: int) -> X25519PrivateKey:
    if not isinstance(box, dict) or type(box.get("version")) is not int or box["version"] != _VERSION:
        raise ValueError("invalid sealed device key version")
    kdf = box.get("kdf")
    if kdf != {"type": "argon2id", **_KDF} or any(type(kdf[name]) is not int for name in _KDF):
        raise ValueError("invalid sealed device key KDF parameters")
    salt = _read_hex(box, "salt", 16)
    nonce = _read_hex(box, "nonce", 12)
    ciphertext = _read_hex(box, "ciphertext", 48)
    try:
        raw = _cipher(pins, salt).decrypt(nonce, ciphertext, _aad(centre))
    except InvalidTag as exc:
        raise WrongPins("PIN verification failed") from exc
    return X25519PrivateKey.from_private_bytes(raw)
