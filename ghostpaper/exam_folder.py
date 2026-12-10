"""Read the exam folder written by `python -m ghostpaper.setup`. The layout is in docs/formats.md."""

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from ghostpaper.boot import BootConfig, load_boot
from ghostpaper.integrity.audit import AuditLog
from ghostpaper.integrity.commitment import Commitment, load_commitment
from ghostpaper.release.attempts import PinAttempts
from ghostpaper.release.shares import GROUP_NAMES, Share
from ghostpaper.release.unlock import HubState
from ghostpaper.sealing.keys import load_board_key, load_board_public_key, load_device_key
from ghostpaper.sealing.package import Manifest, Package
from ghostpaper.sealing.terminals import TerminalManifest

MAIN_SLOT = 1
CONTINGENCY_SLOT = 2
SLOTS = (MAIN_SLOT, CONTINGENCY_SLOT)


def holder_name(group: int, index: int) -> str:
    """Return a release holder's file name, for example `trustee-1` or `time-service-2`."""
    return f"{GROUP_NAMES[group].replace(' ', '-')}-{index}"


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class ExamInfo:
    """`exam.json`: the same public facts for the board, the holders and every centre."""

    exam: str
    centres: int
    starts_at: datetime  # always has a UTC offset

    @classmethod
    def load(cls, path: Path) -> "ExamInfo":
        data = _read(path)
        starts_at = datetime.fromisoformat(data["starts_at"])
        if starts_at.tzinfo is None:
            raise ValueError("starts_at needs a UTC offset")
        return cls(data["exam"], data["centres"], starts_at)

    def save(self, path: Path) -> None:
        data = {"exam": self.exam, "centres": self.centres, "starts_at": self.starts_at.isoformat()}
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


@dataclass(frozen=True)
class Holder:
    """One trustee or time service, with its own share for each slot."""

    name: str
    group: int
    index: int
    shares: dict[int, Share]


def load_holder(path: Path) -> Holder:
    data = _read(path)
    group, index = data["group"], data["index"]
    shares = {int(slot): Share(group, index, bytes.fromhex(value)) for slot, value in data["shares"].items()}
    for share in shares.values():
        share.validate()
    return Holder(holder_name(group, index), group, index, shares)


def load_holders(exam_folder: Path) -> list[Holder]:
    """Load every holder, trustees first."""
    holders = [load_holder(path) for path in (exam_folder / "holders").glob("*.json")]
    return sorted(holders, key=lambda holder: (holder.group, holder.index))


@dataclass(frozen=True)
class CentreFolder:
    """Everything one centre's hub needs. `packages` and `manifests` are keyed by slot."""

    path: Path
    info: ExamInfo
    hub: HubState  # centre number, device key, pinned board key, two PIN hashes and the PIN limit
    hub_key: Ed25519PrivateKey  # signs the close record
    packages: dict[int, Package]
    manifests: dict[int, Manifest]
    terminals: dict[str, Ed25519PublicKey]  # candidate id -> terminal key
    terminal_manifest: TerminalManifest
    boot: BootConfig | None = None

    @property
    def certificates(self) -> Path:
        """Folder with `hub.pem`, `hub.key` and `board-ca.pem`."""
        return self.path / "tls"

    @property
    def translog(self) -> Path:
        """The hub's own event log."""
        return self.path / "translog.jsonl"

    @property
    def answers(self) -> Path:
        return self.path / "answers.sqlite"


def load_centre(path: Path) -> CentreFolder:
    folders = {MAIN_SLOT: path, CONTINGENCY_SLOT: path / "contingency"}
    manifests = {slot: _read(folder / "manifest.json") for slot, folder in folders.items()}
    first, second = _read(path / "pins.json")
    board_pub = load_board_public_key(path / "board.pub")
    return CentreFolder(
        path=path,
        info=ExamInfo.load(path / "exam.json"),
        hub=HubState(
            centre=int(path.resolve().name.removeprefix("C")),
            device_priv=load_device_key(path / "device.key"),
            board_pub=board_pub,
            pin_hashes=(first, second),
            pin_attempts=PinAttempts(path / "pin-attempts.sqlite", AuditLog(path / "audit.jsonl")),
        ),
        hub_key=load_board_key(path / "hub.key"),
        packages={slot: _read(folder / "package.json") for slot, folder in folders.items()},
        manifests=manifests,
        terminals={
            key.stem: load_board_public_key(key) for key in sorted((path / "terminals").glob("*.pub"))
        },
        terminal_manifest=_read(path / "terminal-manifest.json"),
        boot=load_boot(path, board_pub),
    )


@dataclass(frozen=True)
class BoardFolder:
    """The board's files. Load `keys` with `ghostpaper.board.keys.KeyRegistry.load`."""

    path: Path
    info: ExamInfo
    papers: list[dict]
    assignments: list[dict]
    contingency: dict[str, list[str]]  # reserve paper id -> centres that hold it
    commitment: Commitment
    share_hashes: dict[int, dict[str, str]]  # slot -> holder -> hash, as in every signed manifest

    boot: BootConfig | None = None

    @property
    def keys(self) -> Path:
        return self.path / "keys.json"

    @property
    def translog(self) -> Path:
        return self.path / "translog.jsonl"

    def board_key(self) -> Ed25519PrivateKey:
        return load_board_key(self.path / "board.key")


def load_board(exam_folder: Path) -> BoardFolder:
    path = exam_folder / "board"
    return BoardFolder(
        path=path,
        info=ExamInfo.load(exam_folder / "exam.json"),
        papers=_read(path / "papers.json"),
        assignments=_read(path / "assignments.json"),
        contingency=_read(path / "contingency.json"),
        commitment=load_commitment(path / "commitment.json"),
        share_hashes={int(slot): hashes for slot, hashes in _read(path / "share-hashes.json").items()},
        boot=load_boot(path, load_board_public_key(path / "board.pub")) if (path / "boot").exists() else None,
    )
