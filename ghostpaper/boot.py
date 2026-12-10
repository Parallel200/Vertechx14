"""Boot approval and TPM enrollment shared by setup, the centre and the board."""

import json
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat, load_der_public_key

from ghostpaper.sealing.terminals import BootApproval, approved_boot
from ghostpaper.terminal.tpm import terminal_id


@dataclass(frozen=True)
class RegisteredTPM:
    der: bytes
    key: ec.EllipticCurvePublicKey

    @property
    def identity(self) -> str:
        return terminal_id(self.der)


@dataclass(frozen=True)
class BootConfig:
    approval: BootApproval
    digest: bytes
    terminals: dict[str, RegisteredTPM]  # candidate id -> registered TPM


def load_tpm_keys(directory: Path) -> dict[str, RegisteredTPM]:
    if not directory.is_dir():
        raise ValueError(f"missing TPM key directory: {directory}")
    terminals = {}
    public_points = set()
    identities = set()
    for path in sorted(directory.glob("*.der")):
        der = path.read_bytes()
        try:
            key = load_der_public_key(der)
        except (ValueError, UnsupportedAlgorithm) as exc:
            raise ValueError(f"{path.name}: expected a DER P-256 public key") from exc
        if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
            raise ValueError(f"{path.name}: expected a DER P-256 public key")
        terminal = RegisteredTPM(der, key)
        point = key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
        if point in public_points or terminal.identity in identities:
            raise ValueError(f"duplicate TPM key or terminal ID for {path.stem}")
        terminals[path.stem] = terminal
        public_points.add(point)
        identities.add(terminal.identity)
    return terminals


def load_boot(folder: Path, board_pub: Ed25519PublicKey) -> BootConfig | None:
    path = folder / "boot"
    if not path.exists():
        return None
    approval = json.loads((path / "approval.json").read_text(encoding="utf-8"))
    try:
        digest = approved_boot(approval, board_pub)
    except (KeyError, TypeError) as exc:
        raise ValueError("invalid boot approval") from exc
    if len(digest) != 32:
        raise ValueError("boot approval PCR digest must be 32 bytes")
    return BootConfig(approval, digest, load_tpm_keys(path / "tpm"))
