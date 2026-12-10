"""Unlock a hub's paper after both quorums and both PIN checks."""

from collections.abc import Iterable
from dataclasses import dataclass

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from ghostpaper.profile import Profile
from ghostpaper.release.shares import combine, decode_shares
from ghostpaper.sealing.package import Manifest, Package, check_release_secret, open_package


@dataclass(frozen=True)
class HubState:
    centre: int
    device_priv: X25519PrivateKey
    board_pub: Ed25519PublicKey
    pin_hashes: tuple[str, str]


def _verify_pins(pin_hashes: tuple[str, str], pins: tuple[str, ...]) -> None:
    if len(pin_hashes) != 2 or len(pins) != 2:
        raise ValueError("two PINs are required")
    verifier = PasswordHasher()
    try:
        for pin_hash, pin in zip(pin_hashes, pins, strict=True):
            verifier.verify(pin_hash, pin)
    except (InvalidHashError, VerificationError) as exc:
        raise ValueError("PIN verification failed") from exc


def unlock(
    package: Package,
    manifest: Manifest,
    messages: Iterable[bytes],
    *,
    profile: Profile,
    hub: HubState,
    pins: tuple[str, ...],
) -> bytes:
    exam, slot = manifest["exam"], manifest["slot"]
    entries = (
        share
        for message in messages
        for share in decode_shares(message, exam=exam, slot=slot, profile=profile)
    )
    R = combine(entries, manifest["share_hashes"], exam, slot, profile)
    check_release_secret(R, manifest)
    _verify_pins(hub.pin_hashes, pins)
    return open_package(
        package,
        manifest,
        manifest["signature"],
        R=R,
        device_priv=hub.device_priv,
        board_pub=hub.board_pub,
        my_centre=hub.centre,
    )
