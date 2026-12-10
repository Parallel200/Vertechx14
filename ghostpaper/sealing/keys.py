"""Generate and store board and hub keys in raw form."""

from hashlib import sha256
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey

type PrivateKey = Ed25519PrivateKey | X25519PrivateKey
type PublicKey = Ed25519PublicKey | X25519PublicKey


def generate_board_key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.generate()


def generate_device_key() -> X25519PrivateKey:
    return X25519PrivateKey.generate()


def save_key(path: Path, key: PrivateKey | PublicKey) -> None:
    if isinstance(key, Ed25519PrivateKey | X25519PrivateKey):
        path.write_bytes(key.private_bytes_raw())
    else:
        path.write_bytes(key.public_bytes_raw())


def load_board_key(path: Path) -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(path.read_bytes())


def load_board_public_key(path: Path) -> Ed25519PublicKey:
    return Ed25519PublicKey.from_public_bytes(path.read_bytes())


def load_device_key(path: Path) -> X25519PrivateKey:
    return X25519PrivateKey.from_private_bytes(path.read_bytes())


def load_device_public_key(path: Path) -> X25519PublicKey:
    return X25519PublicKey.from_public_bytes(path.read_bytes())


def key_id(pub: bytes) -> bytes:
    return sha256(pub).digest()[:8]
