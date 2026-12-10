"""Board-signed approval of terminal files and terminal boot measurements."""

from pathlib import Path
from typing import TypedDict

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from ghostpaper.terminal.client import measure, measurement_hash

MANIFEST_DOMAIN = b"ghostpaper/terminal-manifest/v1"
BOOT_DOMAIN = b"ghostpaper/terminal-boot/v1"


class TerminalManifest(TypedDict):
    files: dict[str, str]
    signature: str


def approve_terminal(directory: Path, board_key: Ed25519PrivateKey) -> TerminalManifest:
    files = measure(directory)
    if not files:
        raise ValueError(f"no terminal files in {directory}")
    return TerminalManifest(
        files=files, signature=board_key.sign(MANIFEST_DOMAIN + measurement_hash(files)).hex()
    )


def approved_measurement(manifest: TerminalManifest, board_pub: Ed25519PublicKey) -> bytes:
    """Verify the board's signature and return the only measurement the hub may accept."""
    measurement = measurement_hash(manifest["files"])
    try:
        board_pub.verify(bytes.fromhex(manifest["signature"]), MANIFEST_DOMAIN + measurement)
    except (InvalidSignature, ValueError) as exc:
        raise ValueError("invalid board signature on the terminal manifest") from exc
    return measurement


class BootApproval(TypedDict):
    pcr_digest: str
    signature: str


def approve_boot(pcr_digest: bytes, board_key: Ed25519PrivateKey) -> BootApproval:
    return BootApproval(pcr_digest=pcr_digest.hex(), signature=board_key.sign(BOOT_DOMAIN + pcr_digest).hex())


def approved_boot(approval: BootApproval, board_pub: Ed25519PublicKey) -> bytes:
    """Verify the board's signature and return the only PCR digest the hub may accept."""
    try:
        pcr_digest = bytes.fromhex(approval["pcr_digest"])
        board_pub.verify(bytes.fromhex(approval["signature"]), BOOT_DOMAIN + pcr_digest)
    except (InvalidSignature, ValueError) as exc:
        raise ValueError("invalid board signature on the boot approval") from exc
    return pcr_digest
