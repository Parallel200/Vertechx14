"""Append-only transparency log, signed checkpoints, and trustee witnesses."""

import argparse
import json
import os
from base64 import b64decode, b64encode
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from fcntl import LOCK_EX, LOCK_SH, flock
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from typing import BinaryIO

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from ghostpaper.profile import Profile, load_profile
from ghostpaper.sealing.keys import load_board_key, load_board_public_key

from . import merkle
from .canonical import canonical_json

EVENT_TYPES = frozenset(
    {
        "package_sealed",
        "assignment_root",
        "device_key_registered",
        "package_received",
        "shares_published",
        "r_accepted",
        "unlock",
        "attestation_result",
        "contingency_release",
        "answers_committed",
        "upload_accepted",
        "upload_rejected",
    }
)


def _reject_constant(value: str) -> None:
    raise ValueError(f"{value} is not a JSON value")


def _validate_entry(line: bytes, seq: int) -> None:
    entry = json.loads(line, parse_constant=_reject_constant)
    if not isinstance(entry, dict) or type(entry.get("seq")) is not int or entry["seq"] != seq:
        raise ValueError(f"invalid transparency log sequence at index {seq}")
    if (
        entry.keys() != {"seq", "time", "type", "data"}
        or not isinstance(entry["time"], str)
        or datetime.fromisoformat(entry["time"]).utcoffset() != timedelta(0)
        or not isinstance(entry["type"], str)
        or entry["type"] not in EVENT_TYPES
        or not isinstance(entry["data"], dict)
        or canonical_json(entry) + b"\n" != line
    ):
        raise ValueError(f"invalid transparency log entry at index {seq}")


class TransparencyLog:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._entries: list[bytes] = []
        self._leaves: list[bytes] = []
        self._version: tuple[int, ...] | None = None
        self._lock = RLock()
        self._refresh()

    @staticmethod
    def _file_version(log: BinaryIO) -> tuple[int, ...]:
        info = os.fstat(log.fileno())
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    def _load(self, log: BinaryIO) -> None:
        version = self._file_version(log)
        if self._version == version:
            return
        entries = []
        log.seek(0)
        for seq, line in enumerate(log):
            _validate_entry(line, seq)
            entries.append(line[:-1])
        self._entries = entries
        self._leaves = [merkle.leaf_hash(entry) for entry in entries]
        self._version = version

    def _refresh(self) -> None:
        try:
            log = self.path.open("rb")
        except FileNotFoundError:
            if self._version is not None:
                raise
            return
        with log:
            flock(log.fileno(), LOCK_SH)
            self._load(log)

    def append(self, event_type: str, data: dict) -> tuple[int, bytes]:
        if not isinstance(event_type, str) or event_type not in EVENT_TYPES:
            raise ValueError(f"unknown transparency log event type: {event_type!r}")
        if not isinstance(data, dict):
            raise ValueError("event data must be a JSON object")
        # Reject non-finite values before creating any files.
        json.dumps(data, allow_nan=False)

        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a+b") as log:
                flock(log.fileno(), LOCK_EX)
                self._load(log)
                seq = len(self._entries)
                entry = canonical_json(
                    {"seq": seq, "time": datetime.now(UTC).isoformat(), "type": event_type, "data": data}
                )
                leaf = merkle.leaf_hash(entry)
                log.write(entry + b"\n")
                log.flush()
                os.fsync(log.fileno())
                self._entries.append(entry)
                self._leaves.append(leaf)
                self._version = self._file_version(log)
                return seq, leaf

    @property
    def size(self) -> int:
        with self._lock:
            self._refresh()
            return len(self._leaves)

    def _tree_head(self) -> tuple[int, bytes]:
        with self._lock:
            self._refresh()
            return len(self._leaves), merkle.root_from_leaf_hashes(self._leaves)

    def root(self) -> bytes:
        return self._tree_head()[1]

    def entry(self, index: int) -> bytes:
        with self._lock:
            self._refresh()
            if not 0 <= index < len(self._entries):
                raise IndexError("entry index is outside the log")
            return self._entries[index]

    def inclusion_proof(self, index: int) -> list[bytes]:
        with self._lock:
            self._refresh()
            return merkle.inclusion_proof_from_leaf_hashes(self._leaves, index)

    def consistency_proof(self, old_size: int) -> list[bytes]:
        with self._lock:
            self._refresh()
            return merkle.consistency_proof_from_leaf_hashes(self._leaves, old_size)


def checkpoint_message(log_id: str, size: int, root: bytes) -> bytes:
    if not isinstance(log_id, str):
        raise ValueError("log ID must be a string")
    encoded_id = log_id.encode("utf-8")
    if len(encoded_id) >= 2**16:
        raise ValueError("log ID is too long")
    if type(size) is not int or not 0 <= size < 2**64:
        raise ValueError("invalid checkpoint size")
    if not isinstance(root, bytes) or len(root) != 32:
        raise ValueError("invalid checkpoint root")
    return (
        b"ghostpaper/checkpoint/v1\x00" + len(encoded_id).to_bytes(2) + encoded_id + size.to_bytes(8) + root
    )


def _write_json(path: str | Path, data: dict) -> None:
    path = Path(path)
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temp_path = Path(file.name)
        try:
            file.write(canonical_json(data) + b"\n")
            file.flush()
            os.fsync(file.fileno())
            file.close()
            os.replace(temp_path, path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temp_path.unlink(missing_ok=True)


@dataclass(frozen=True)
class Checkpoint:
    log_id: str
    size: int
    root: bytes
    board_signature: bytes
    cosignatures: dict[str, bytes] = field(default_factory=dict)

    def save(self, path: str | Path) -> None:
        _write_json(
            path,
            {
                "log_id": self.log_id,
                "size": self.size,
                "root": self.root.hex(),
                "board_signature": b64encode(self.board_signature).decode("ascii"),
                "cosignatures": {
                    trustee_id: b64encode(signature).decode("ascii")
                    for trustee_id, signature in self.cosignatures.items()
                },
            },
        )

    @classmethod
    def load(cls, path: str | Path) -> "Checkpoint":
        try:
            data = json.loads(Path(path).read_bytes())
            checkpoint = cls(
                data["log_id"],
                data["size"],
                bytes.fromhex(data["root"]),
                b64decode(data["board_signature"], validate=True),
                {key: b64decode(value, validate=True) for key, value in data["cosignatures"].items()},
            )
            checkpoint_message(checkpoint.log_id, checkpoint.size, checkpoint.root)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ValueError(f"invalid checkpoint file: {exc}") from exc
        return checkpoint


@dataclass(frozen=True)
class TrusteeRoster:
    trustees: dict[str, tuple[Ed25519PublicKey, str]]

    def __post_init__(self) -> None:
        keys = set()
        for key, role in self.trustees.values():
            if role not in ("internal", "external"):
                raise ValueError(f"invalid trustee role: {role!r}")
            raw_key = key.public_bytes_raw()
            if raw_key in keys:
                raise ValueError("trustee public keys must be distinct")
            keys.add(raw_key)

    @classmethod
    def load(cls, path: str | Path) -> "TrusteeRoster":
        try:
            data = json.loads(Path(path).read_bytes())
            return cls(
                {
                    trustee_id: (
                        Ed25519PublicKey.from_public_bytes(b64decode(trustee["key"], validate=True)),
                        trustee["role"],
                    )
                    for trustee_id, trustee in data["trustees"].items()
                }
            )
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ValueError(f"invalid trustee roster: {exc}") from exc

    def save(self, path: str | Path) -> None:
        _write_json(
            path,
            {
                "trustees": {
                    trustee_id: {"key": b64encode(key.public_bytes_raw()).decode("ascii"), "role": role}
                    for trustee_id, (key, role) in self.trustees.items()
                }
            },
        )


@dataclass(frozen=True)
class CheckpointPolicy:
    threshold: int
    min_external: int
    min_external_trustees: int = 2

    def __post_init__(self) -> None:
        if type(self.threshold) is not int or self.threshold < 1:
            raise ValueError("trustee threshold must be a positive integer")
        if type(self.min_external) is not int or self.min_external < 1:
            raise ValueError("minimum external trustees must be a positive integer")
        if type(self.min_external_trustees) is not int or self.min_external_trustees < self.min_external:
            raise ValueError("min_external_trustees must be an integer at least as large as min_external")

    @classmethod
    def from_profile(cls, profile: Profile) -> "CheckpointPolicy":
        return cls(threshold=profile.release.trustee_threshold, min_external=1, min_external_trustees=2)


def validate_roster(roster: TrusteeRoster, policy: CheckpointPolicy, profile: Profile | None = None) -> None:
    externals = sum(role == "external" for _, role in roster.trustees.values())
    if externals < policy.min_external_trustees:
        noun = "trustee" if policy.min_external_trustees == 1 else "trustees"
        message = f"roster needs at least {policy.min_external_trustees} external {noun}"
        if policy.min_external_trustees > policy.min_external:
            message += " so one outsider can be unavailable"
        raise ValueError(message)
    if profile is not None and len(roster.trustees) != profile.release.trustees:
        raise ValueError(
            f"roster needs exactly {profile.release.trustees} trustees (has {len(roster.trustees)})"
        )


@dataclass(frozen=True)
class Readiness:
    ok: bool
    available_internal: int
    available_external: int
    missing: list[str]
    message: str


def readiness(roster: TrusteeRoster, policy: CheckpointPolicy, available: Iterable[str]) -> Readiness:
    available_ids = set(available)
    missing = []
    internal = external = 0
    for trustee_id, (_, role) in roster.trustees.items():
        if trustee_id not in available_ids:
            missing.append(trustee_id)
        elif role == "external":
            external += 1
        else:
            internal += 1

    count = internal + external
    if external < policy.min_external:
        total_external = sum(role == "external" for _, role in roster.trustees.values())
        if external == 0 and total_external == 2:
            gap = "both outsiders unavailable"
        else:
            gap = f"only {external} outsiders available (need {policy.min_external})"
    elif count < policy.threshold:
        gap = f"only {count} trustees available (need {policy.threshold})"
    else:
        noun = "outsider" if external == 1 else "outsiders"
        message = f"ready: {count} of {len(roster.trustees)} trustees available, including {external} {noun}"
        return Readiness(True, internal, external, missing, message)
    return Readiness(False, internal, external, missing, f"not ready: {gap}")


def sign_checkpoint(log: TransparencyLog, board_key: Ed25519PrivateKey, log_id: str) -> Checkpoint:
    size, root = log._tree_head()
    return Checkpoint(log_id, size, root, board_key.sign(checkpoint_message(log_id, size, root)))


def _valid_signature(key: Ed25519PublicKey, signature: bytes, message: bytes) -> bool:
    try:
        key.verify(signature, message)
    except (InvalidSignature, TypeError, ValueError):
        return False
    return True


def _board_message(checkpoint: Checkpoint, board_public_key: Ed25519PublicKey) -> bytes:
    message = checkpoint_message(checkpoint.log_id, checkpoint.size, checkpoint.root)
    if not _valid_signature(board_public_key, checkpoint.board_signature, message):
        raise ValueError("invalid board signature")
    return message


class Witness:
    def __init__(self, trustee_id: str, key: Ed25519PrivateKey, state_path: str | Path) -> None:
        self.trustee_id = trustee_id
        self.key = key
        self.state_path = Path(state_path)

    def cosign(
        self, checkpoint: Checkpoint, board_public_key: Ed25519PublicKey, consistency_proof: Sequence[bytes]
    ) -> bytes:
        message = _board_message(checkpoint, board_public_key)
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.state_path.with_name(self.state_path.name + ".lock")
        with lock_path.open("ab") as lock:
            flock(lock.fileno(), LOCK_EX)
            saved = self._load_state()
            if saved is not None and not verify_log_against_checkpoint(saved, checkpoint, consistency_proof):
                raise ValueError("inconsistent with the last checkpoint I signed")
            signature = self.key.sign(message)
            self._save_state(checkpoint)
            return signature

    def _load_state(self) -> Checkpoint | None:
        try:
            raw = self.state_path.read_bytes()
        except FileNotFoundError:
            return None
        try:
            state = json.loads(raw)
            saved = Checkpoint(state["log_id"], state["size"], bytes.fromhex(state["root"]), b"")
            checkpoint_message(saved.log_id, saved.size, saved.root)
        except (ValueError, TypeError, KeyError) as exc:
            raise ValueError("invalid witness state") from exc
        return saved

    def _save_state(self, checkpoint: Checkpoint) -> None:
        data = {"log_id": checkpoint.log_id, "size": checkpoint.size, "root": checkpoint.root.hex()}
        _write_json(self.state_path, data)


def verify_checkpoint(
    checkpoint: Checkpoint,
    board_public_key: Ed25519PublicKey,
    roster: TrusteeRoster,
    policy: CheckpointPolicy,
) -> tuple[bool, str]:
    validate_roster(roster, policy)
    try:
        message = _board_message(checkpoint, board_public_key)
    except ValueError as exc:
        return False, str(exc)
    count = externals = 0
    counted_keys = set()
    for trustee_id, signature in checkpoint.cosignatures.items():
        trustee = roster.trustees.get(trustee_id)
        if trustee is None:
            continue
        key, role = trustee
        raw_key = key.public_bytes_raw()
        if raw_key in counted_keys or not _valid_signature(key, signature, message):
            continue
        counted_keys.add(raw_key)
        count += 1
        externals += role == "external"
    if count < policy.threshold:
        return False, f"only {count} of {policy.threshold} trustee co-signatures"
    if externals < policy.min_external:
        reason = (
            "no external trustee co-signed"
            if not externals
            else f"only {externals} external trustees co-signed"
        )
        return False, reason
    return True, "valid checkpoint"


def verify_inclusion_in_checkpoint(
    entry_bytes: bytes, index: int, proof: Sequence[bytes], checkpoint: Checkpoint
) -> bool:
    """Verify inclusion against a separately authenticated checkpoint."""
    return merkle.verify_inclusion(
        merkle.leaf_hash(entry_bytes), index, checkpoint.size, proof, checkpoint.root
    )


def verify_log_against_checkpoint(
    saved_checkpoint: Checkpoint, new_checkpoint: Checkpoint, proof: Sequence[bytes]
) -> bool:
    """Verify that two separately authenticated heads belong to the same history."""
    return saved_checkpoint.log_id == new_checkpoint.log_id and merkle.verify_consistency(
        saved_checkpoint.size, new_checkpoint.size, saved_checkpoint.root, new_checkpoint.root, proof
    )


def _main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    append = commands.add_parser("append")
    append.add_argument("log", type=Path)
    append.add_argument("event_type", choices=sorted(EVENT_TYPES))
    append.add_argument("data", help="event data as a JSON object")

    checkpoint = commands.add_parser("checkpoint")
    checkpoint.add_argument("log", type=Path)
    checkpoint.add_argument("board_key", type=Path)
    checkpoint.add_argument("log_id")
    checkpoint.add_argument("output", type=Path)

    cosign = commands.add_parser("cosign")
    cosign.add_argument("checkpoint", type=Path)
    cosign.add_argument("board_public_key", type=Path)
    cosign.add_argument("trustee_id")
    cosign.add_argument("trustee_key", type=Path)
    cosign.add_argument("state", type=Path)
    cosign.add_argument("--proof", type=Path, help="JSON proof file from prove-consistency")

    verify = commands.add_parser("verify")
    verify.add_argument("checkpoint", type=Path)
    verify.add_argument("board_public_key", type=Path)
    verify.add_argument("roster", type=Path)

    check_readiness = commands.add_parser("readiness")
    check_readiness.add_argument("--roster", type=Path, required=True)
    check_readiness.add_argument("--available", required=True, help="comma-separated trustee IDs")

    prove = commands.add_parser("prove-consistency")
    prove.add_argument("log", type=Path)
    prove.add_argument("old_checkpoint", type=Path)

    args = parser.parse_args()
    try:
        match args.command:
            case "append":
                index, leaf = TransparencyLog(args.log).append(args.event_type, json.loads(args.data))
                print(json.dumps({"index": index, "leaf_hash": leaf.hex()}))
            case "checkpoint":
                signed = sign_checkpoint(
                    TransparencyLog(args.log), load_board_key(args.board_key), args.log_id
                )
                signed.save(args.output)
            case "cosign":
                proof = (
                    []
                    if args.proof is None
                    else [bytes.fromhex(node) for node in json.loads(args.proof.read_bytes())]
                )
                witness = Witness(args.trustee_id, load_board_key(args.trustee_key), args.state)
                path = args.checkpoint.resolve()
                if path == args.state.resolve():
                    raise ValueError("checkpoint and witness state require distinct paths")
                with path.with_name(path.name + ".lock").open("ab") as lock:
                    flock(lock.fileno(), LOCK_EX)
                    signed = Checkpoint.load(path)
                    signed.cosignatures[witness.trustee_id] = witness.cosign(
                        signed, load_board_public_key(args.board_public_key), proof
                    )
                    signed.save(path)
            case "verify" | "readiness":
                profile = load_profile()
                policy = CheckpointPolicy.from_profile(profile)
                roster = TrusteeRoster.load(args.roster)
                validate_roster(roster, policy, profile)
                if args.command == "readiness":
                    result = readiness(roster, policy, (item.strip() for item in args.available.split(",")))
                    ok, reason = result.ok, result.message
                else:
                    ok, reason = verify_checkpoint(
                        Checkpoint.load(args.checkpoint),
                        load_board_public_key(args.board_public_key),
                        roster,
                        policy,
                    )
                print(reason)
                if not ok:
                    raise SystemExit(1)
            case "prove-consistency":
                old = Checkpoint.load(args.old_checkpoint)
                proof = TransparencyLog(args.log).consistency_proof(old.size)
                print(json.dumps([node.hex() for node in proof]))
    except (OSError, ValueError, TypeError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    _main()
