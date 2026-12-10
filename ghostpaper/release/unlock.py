"""Unlock a hub's paper after both quorums and both PIN checks."""

from collections.abc import Iterable
from dataclasses import dataclass

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from ghostpaper.integrity.translog import TransparencyLog
from ghostpaper.profile import Profile
from ghostpaper.release.attempts import PinAttempts
from ghostpaper.release.code import decode_code
from ghostpaper.release.shares import combine, decode_shares, exam_tag
from ghostpaper.sealing.package import Manifest, Package, check_release_secret, open_package
from ghostpaper.sealing.pinwrap import WrongPins, open_device_key


@dataclass(frozen=True)
class HubState:
    centre: int
    sealed_device_key: dict
    board_pub: Ed25519PublicKey
    pin_attempts: PinAttempts | None = None  # limits wrong PINs; a deployed hub must set it


def _verify_pins(hub: HubState, pins: tuple[str, ...]) -> X25519PrivateKey:
    if len(pins) != 2:
        raise ValueError("two PINs are required")
    failures = hub.pin_attempts.begin(hub.centre) if hub.pin_attempts else 0
    try:
        key = open_device_key(hub.sealed_device_key, pins, hub.centre)
    except WrongPins as exc:
        if hub.pin_attempts:
            hub.pin_attempts.failed(hub.centre, failures)
        raise ValueError("PIN verification failed") from exc
    if hub.pin_attempts:
        hub.pin_attempts.succeeded(hub.centre)
    return key


def unlock(
    package: Package,
    manifest: Manifest,
    messages: Iterable[bytes],
    *,
    profile: Profile,
    hub: HubState,
    pins: tuple[str, ...],
    translog: TransparencyLog | None = None,
) -> bytes:
    exam, slot = manifest["exam"], manifest["slot"]
    entries = (
        share
        for message in messages
        for share in decode_shares(message, exam=exam, slot=slot, profile=profile)
    )
    R = combine(entries, manifest["share_hashes"], exam, slot, profile)
    return unlock_with_release(package, manifest, R, hub=hub, pins=pins, translog=translog)


def unlock_with_code(
    package: Package,
    manifest: Manifest,
    code: bytes,
    *,
    hub: HubState,
    pins: tuple[str, ...],
    translog: TransparencyLog | None = None,
) -> bytes:
    tag, slot, R = decode_code(code)
    if tag != exam_tag(manifest["exam"]) or slot != manifest["slot"]:
        raise ValueError("release code is for a different exam or slot")
    return unlock_with_release(package, manifest, R, hub=hub, pins=pins, translog=translog)


def unlock_with_release(
    package: Package,
    manifest: Manifest,
    R: bytes,
    *,
    hub: HubState,
    pins: tuple[str, ...],
    translog: TransparencyLog | None = None,
) -> bytes:
    """Open a paper with an already reconstructed release and both PINs."""
    check_release_secret(R, manifest)
    if translog is not None:
        context = {"exam": manifest["exam"], "slot": manifest["slot"], "centre": hub.centre}
        translog.append("r_accepted", {**context, "release_hash": manifest["release_hash"]})
    device_key = _verify_pins(hub, pins)
    paper = open_package(
        package,
        manifest,
        manifest["signature"],
        R=R,
        device_priv=device_key,
        board_pub=hub.board_pub,
        my_centre=hub.centre,
    )
    if translog is not None:
        translog.append(
            "unlock", {**context, "version": manifest["version"], "package_hash": manifest["package_hash"]}
        )
    return paper
