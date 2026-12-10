"""Prepare one exam: papers, keys, sealed packages and release shares.

Run it on an offline machine, because it sees every paper, key and share. The result is described in
docs/formats.md under "Exam folder".
"""

import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from secrets import randbelow, randbits
from shutil import copyfile
from tempfile import TemporaryDirectory

from argon2 import PasswordHasher
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostpaper.bank import Bank, make_bank
from ghostpaper.board.keys import KeyRegistry
from ghostpaper.board.uploads import centre_label
from ghostpaper.boot import load_tpm_keys
from ghostpaper.exam_folder import CONTINGENCY_SLOT, MAIN_SLOT, SLOTS, ExamInfo, holder_name
from ghostpaper.exam_paper import encode_paper
from ghostpaper.generator import GenConfig, Generator, check
from ghostpaper.integrity.commitment import commit, save_commitment
from ghostpaper.integrity.translog import TransparencyLog
from ghostpaper.profile import Profile, load_profile
from ghostpaper.release.shares import deal
from ghostpaper.sealing.keys import generate_board_key, generate_device_key, load_board_key, save_key
from ghostpaper.sealing.package import seal
from ghostpaper.sealing.terminals import approve_boot, approve_terminal
from ghostpaper.sealing.tls import create_board_ca, issue_hub_certificate, save_pair
from ghostpaper.terminal.exam import DIRECTORY

BUILD_ATTEMPTS = 5
PIN_DIGITS = 6

type Pins = tuple[str, str]


def _write(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")


def build_papers(bank: Bank, profile: Profile, centres: int) -> list[dict]:
    """Generate papers until the fairness gate passes.

    The seed is secret and is not kept, because the bank and the seed together reveal every paper.
    """
    for _ in range(BUILD_ATTEMPTS):
        papers = Generator(
            bank, seed=randbits(128), config=GenConfig(n_papers=centres), profile=profile
        ).build()
        report = check(papers, bank, profile)
        if report["passed"]:
            return papers
    raise RuntimeError(f"no balanced paper set in {BUILD_ATTEMPTS} attempts: {report['failures'][0]}")


def make_pins() -> Pins:
    first, second = (f"{randbelow(10**PIN_DIGITS):0{PIN_DIGITS}}" for _ in range(2))
    return (first, second) if first != second else make_pins()


def build(
    folder: Path, profile: Profile, centres: int, candidates: int, starts_at: datetime
) -> dict[str, Pins]:
    """Write the exam into the empty `folder` and return each centre's two PINs."""
    exam = profile.exam.id
    info = ExamInfo(exam, centres, starts_at)
    info.save(folder / "exam.json")
    board = folder / "board"
    for path in (board / "tls", folder / "holders"):
        path.mkdir(parents=True)

    bank = make_bank(0, profile)
    papers = build_papers(bank, profile, centres)
    reserve = [paper for paper in papers if paper["kind"] == "contingency"]
    labels = [centre_label(number) for number in range(1, centres + 1)]
    assignments = [
        {"centre_id": label, "paper_id": paper["paper_id"], "version": 1}
        for label, paper in zip(labels, papers, strict=False)
    ]
    papers_of = {
        MAIN_SLOT: papers[:centres],
        CONTINGENCY_SLOT: [reserve[number % len(reserve)] for number in range(centres)],
    }
    contingency: dict[str, list[str]] = {}
    for label, paper in zip(labels, papers_of[CONTINGENCY_SLOT], strict=True):
        contingency.setdefault(paper["paper_id"], []).append(label)
    _write(board / "papers.json", papers)
    _write(board / "assignments.json", assignments)
    _write(board / "contingency.json", contingency)

    board_key = generate_board_key()
    save_key(board / "board.key", board_key)
    save_key(board / "board.pub", board_key.public_key())
    ca_key, ca = create_board_ca()
    save_pair(board / "tls", "board-ca", ca_key, ca)

    secrets: dict[int, bytes] = {}
    share_hashes: dict[int, dict[str, str]] = {}
    holders: dict[str, dict] = {}
    for slot in SLOTS:
        secrets[slot], trustees, time_services, share_hashes[slot] = deal(profile, exam, slot)
        for share in trustees + time_services:
            holder = holders.setdefault(
                holder_name(share.group, share.index),
                {"group": share.group, "index": share.index, "shares": {}},
            )
            holder["shares"][slot] = share.value.hex()
    for name, holder in holders.items():
        _write(folder / "holders" / f"{name}.json", holder)
    _write(board / "share-hashes.json", share_hashes)

    pins = {label: make_pins() for label in labels}
    hasher = PasswordHasher()
    with ThreadPoolExecutor(4) as pool:
        pin_hashes = dict(
            zip(labels, pool.map(lambda pair: [hasher.hash(pin) for pin in pair], pins.values()), strict=True)
        )

    registry = KeyRegistry()
    terminal_manifest = approve_terminal(DIRECTORY, board_key)
    # The log syncs every event to disk, so build it on the temporary disk and copy it once.
    with TemporaryDirectory() as temporary:
        translog = TransparencyLog(Path(temporary) / "translog.jsonl")
        save_commitment(commit(assignments, papers, translog=translog), board / "commitment.json")
        for number, label in enumerate(labels, start=1):
            centre = folder / "centres" / label
            terminal_keys = folder / "terminals" / label
            for path in (centre / "contingency", centre / "tls", centre / "terminals", terminal_keys):
                path.mkdir(parents=True)
            info.save(centre / "exam.json")
            save_key(centre / "board.pub", board_key.public_key())
            _write(centre / "pins.json", pin_hashes[label])
            _write(centre / "terminal-manifest.json", terminal_manifest)

            device_key, hub_key = generate_device_key(), Ed25519PrivateKey.generate()
            save_key(centre / "device.key", device_key)
            save_key(centre / "hub.key", hub_key)
            registry.add_hub(label, hub_key.public_key().public_bytes_raw())
            save_pair(centre / "tls", "hub", *issue_hub_certificate(ca_key, ca))
            copyfile(board / "tls" / "board-ca.pem", centre / "tls" / "board-ca.pem")
            for seat in range(1, candidates + 1):
                candidate, terminal_key = f"{label}-{seat:03}", Ed25519PrivateKey.generate()
                public_key = terminal_key.public_key()
                save_key(terminal_keys / f"{candidate}.key", terminal_key)
                save_key(centre / "terminals" / f"{candidate}.pub", public_key)
                registry.add_terminal(candidate, public_key.public_bytes_raw())

            for slot, path in ((MAIN_SLOT, centre), (CONTINGENCY_SLOT, centre / "contingency")):
                paper = papers_of[slot][number - 1]
                package, manifest = seal(
                    encode_paper(bank, paper["paper_id"], 1, paper["qids"]),
                    R=secrets[slot],
                    device_pub=device_key.public_key(),
                    exam=exam,
                    slot=slot,
                    centre=number,
                    version=1,
                    board_key=board_key,
                    share_hashes=share_hashes[slot],
                    translog=translog,
                )
                _write(path / "package.json", package)
                _write(path / "manifest.json", manifest)
        copyfile(translog.path, board / "translog.jsonl")
    registry.save(board / "keys.json")
    return pins


def setup(
    folder: Path, *, centres: int, candidates: int, starts_at: datetime, profile: Profile | None = None
) -> dict[str, Pins]:
    """Create `folder` with a complete exam, or leave nothing behind if any step fails."""
    if folder.exists():
        raise ValueError(f"{folder} already exists; choose a new folder")
    profile = profile if profile is not None else load_profile()
    folder.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder.parent, prefix=f".{folder.name}-") as temporary:
        staging = Path(temporary) / "exam"
        staging.mkdir()
        pins = build(staging, profile, centres, candidates, starts_at)
        staging.rename(folder)
    return pins


def setup_boot(folder: Path, pcr_digest: str, tpm_keys: Path) -> None:
    """Sign the approved boot digest and distribute TPM registrations by centre."""
    try:
        digest = bytes.fromhex(pcr_digest)
    except ValueError as exc:
        raise ValueError("PCR digest must be 64 hex digits") from exc
    if len(pcr_digest) != 64 or len(digest) != 32:
        raise ValueError("PCR digest must be 64 hex digits")

    board = folder / "board"
    registry = KeyRegistry.load(board / "keys.json")
    terminals = load_tpm_keys(tpm_keys)
    if not terminals:
        raise ValueError("no TPM keys to register")
    centres = {label: {} for label in registry.hubs}
    for candidate, terminal in terminals.items():
        label, _, _ = candidate.rpartition("-")
        if candidate not in registry.terminals or label not in centres:
            raise ValueError(f"unknown candidate {candidate}")
        centres[label][candidate] = terminal

    targets = [(board, terminals)]
    targets.extend((folder / "centres" / label, keys) for label, keys in centres.items())
    for target, _ in targets:
        if not target.is_dir():
            raise ValueError(f"missing exam folder: {target}")
        if (target / "boot").exists():
            raise ValueError(f"boot data already exists in {target}")
    approval = approve_boot(digest, load_board_key(board / "board.key"))
    with TemporaryDirectory(dir=folder, prefix=".boot-") as temporary:
        pending = []
        for number, (target, keys) in enumerate(targets):
            staging = Path(temporary) / str(number)
            (staging / "tpm").mkdir(parents=True)
            _write(staging / "approval.json", approval)
            for candidate, terminal in keys.items():
                (staging / "tpm" / f"{candidate}.der").write_bytes(terminal.der)
            pending.append((staging, target / "boot"))
        installed = []
        try:
            for staging, target in pending:
                staging.rename(target)
                installed.append((staging, target))
        except OSError:
            for staging, target in reversed(installed):
                target.rename(staging)
            raise


def boot_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m ghostpaper.setup boot", description=setup_boot.__doc__)
    parser.add_argument("folder", type=Path, help="existing exam folder")
    parser.add_argument("--pcr-digest", required=True, metavar="HEX")
    parser.add_argument("--tpm-keys", required=True, type=Path, metavar="DIR")
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        setup_boot(args.folder, args.pcr_digest, args.tpm_keys)
    except (OSError, ValueError) as exc:
        print(f"Boot setup failed: {exc}", file=sys.stderr)
        return 1
    return 0


def start_time(text: str) -> datetime:
    """Parse an ISO time. A time without an offset is local time."""
    return datetime.fromisoformat(text).astimezone()


def main() -> int:
    if sys.argv[1:2] == ["boot"]:
        return boot_main(sys.argv[2:])
    profile = load_profile()
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Use boot --help to add verified boot data to an existing exam.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("folder", type=Path, help="new folder for the exam")
    parser.add_argument("--centres", type=int, default=profile.centres.count, help="default: %(default)s")
    parser.add_argument("--candidates", type=int, default=2, help="per centre (default: %(default)s)")
    parser.add_argument(
        "--start",
        type=start_time,
        default=datetime.now().astimezone().replace(microsecond=0),
        metavar="TIME",
        help="when time services may release, such as 2026-12-20T10:00 (default: now)",
    )
    args = parser.parse_args()
    if not 1 <= args.centres <= profile.centres.count:
        parser.error(f"--centres must be from 1 to {profile.centres.count}")
    if not 1 <= args.candidates <= 999:
        parser.error("--candidates must be from 1 to 999")

    os.umask(0o077)  # every file is private to the person running setup
    try:
        pins = setup(args.folder, centres=args.centres, candidates=args.candidates, starts_at=args.start)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Setup failed: {exc}", file=sys.stderr)
        return 1
    print("PINs for the two officials at each centre. They are shown once and not stored.")
    for label, (first, second) in pins.items():
        print(f"  {label}  {first}  {second}")
    print(f"\n{profile.exam.id}: {args.centres} centres, each with its own sealed paper, in {args.folder}")
    print(f"Time services may release from {args.start.isoformat()}")
    print(
        "Next: give each holder and centre only its own files. "
        "Move each candidate key to its own exam PC. Then delete this copy."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
