"""Prepare one exam: papers, keys, sealed packages and release shares.

Run it on an offline machine, because it sees every paper, key and share. The result is described in
docs/formats.md under "Exam folder".
"""

import argparse
import base64
import json
import os
import re
import shlex
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from secrets import compare_digest, randbelow, randbits, token_urlsafe
from shutil import copyfile
from tempfile import TemporaryDirectory
from threading import Lock
from urllib.parse import parse_qsl

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from starlette.concurrency import run_in_threadpool

from ghostpaper.bank import Bank, load_questions, make_bank
from ghostpaper.bank.csvbank import SAMPLE_PROFILE, SAMPLE_QUESTIONS, validate_pools
from ghostpaper.board.keys import KeyRegistry
from ghostpaper.board.uploads import centre_label
from ghostpaper.boot import load_tpm_keys
from ghostpaper.exam_folder import CONTINGENCY_SLOT, MAIN_SLOT, SLOTS, ExamInfo, holder_name
from ghostpaper.exam_paper import encode_paper
from ghostpaper.generator import GenConfig, Generator, check
from ghostpaper.integrity.commitment import commit, save_commitment
from ghostpaper.integrity.translog import TransparencyLog
from ghostpaper.localweb import local_pages
from ghostpaper.profile import Profile, load_profile
from ghostpaper.release.shares import deal
from ghostpaper.sealing.keys import generate_board_key, generate_device_key, load_board_key, save_key
from ghostpaper.sealing.package import seal
from ghostpaper.sealing.pinwrap import seal_device_key
from ghostpaper.sealing.terminals import approve_boot, approve_terminal
from ghostpaper.sealing.tls import create_board_ca, issue_hub_certificate, save_pair
from ghostpaper.terminal.exam import DIRECTORY

BUILD_ATTEMPTS = 5
PIN_DIGITS = 6
MAX_QUESTION_BYTES = 2 * 1024 * 1024
MAX_FORM_BYTES = 4 * ((MAX_QUESTION_BYTES + 2) // 3) + 4096
UPLOAD_LIMIT = "Question file must be at most 2 MiB."
CSRF_COOKIE = "ghostpaper_setup_csrf"

type Pins = tuple[str, str]


def _write(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")


def write_pin_slips(folder: Path, pins: dict[str, Pins]) -> Path:
    """Write one slip per official, so no screen shows a PIN and nobody is handed both."""
    slips = folder / "pin-slips"
    slips.mkdir(mode=0o700)
    for label, pair in pins.items():
        for number, pin in enumerate(pair, start=1):
            slip = slips / f"{label}-official-{number}.txt"
            slip.touch(mode=0o600)
            slip.write_text(f"{label} official {number}\nPIN {pin}\n", encoding="utf-8")
    return slips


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
    failures = "\n".join(report["failures"])
    raise RuntimeError(f"no balanced paper set in {BUILD_ATTEMPTS} attempts:\n{failures}")


def make_pins() -> Pins:
    first, second = (f"{randbelow(10**PIN_DIGITS):0{PIN_DIGITS}}" for _ in range(2))
    return (first, second) if first != second else make_pins()


def build(
    folder: Path,
    profile: Profile,
    centres: int,
    candidates: int,
    starts_at: datetime,
    *,
    bank: Bank | None = None,
) -> dict[str, Pins]:
    """Write the exam into the empty `folder` and return each centre's two PINs."""
    exam = profile.exam.id
    info = ExamInfo(exam, centres, starts_at)
    info.save(folder / "exam.json")
    board = folder / "board"
    for path in (board / "tls", folder / "holders"):
        path.mkdir(parents=True)

    bank = bank if bank is not None else make_bank(0, profile)
    papers = build_papers(bank, profile, centres)
    reserve = [paper for paper in papers if paper["kind"] == "contingency"]
    if not reserve:
        raise ValueError("profile must provide enough reserve questions per topic for a contingency paper")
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

    def prepare_device(number: int, label: str):
        key = generate_device_key()
        return key.public_key(), seal_device_key(key, pins[label], number)

    with ThreadPoolExecutor(4) as pool:
        devices = list(pool.map(prepare_device, range(1, centres + 1), labels))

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
            _write(centre / "terminal-manifest.json", terminal_manifest)

            device_pub, sealed_device_key = devices[number - 1]
            _write(centre / "device-key.json", sealed_device_key)
            hub_key = Ed25519PrivateKey.generate()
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
                    device_pub=device_pub,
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
    folder: Path,
    *,
    centres: int,
    candidates: int,
    starts_at: datetime,
    profile: Profile | None = None,
    questions: Path | None = None,
) -> dict[str, Pins]:
    """Create `folder` with a complete exam, or leave nothing behind if any step fails."""
    if folder.exists() or folder.is_symlink():
        raise ValueError(f"{folder} already exists; choose a new folder")
    profile = profile if profile is not None else load_profile()
    if not 1 <= centres <= profile.centres.count:
        raise ValueError(f"centres must be from 1 to {profile.centres.count}")
    if not 1 <= candidates <= 999:
        raise ValueError("candidates per centre must be from 1 to 999")
    folder.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder.parent, prefix=f".{folder.name}-") as temporary:
        staging = Path(temporary) / "exam"
        staging.mkdir(mode=0o700)
        board = staging / "board"
        board.mkdir()
        bank = None
        if questions is not None:
            suffix = questions.suffix.lower()
            if suffix not in (".csv", ".jsonl"):
                raise ValueError("question file extension must be .csv or .jsonl")
            snapshot = board / f"questions{suffix}"
            copyfile(questions, snapshot)
            bank = load_questions(snapshot, profile)
            validate_pools(bank, profile, centres)
        profile_text = "\n".join(
            f"[{section}]\n"
            + "\n".join(f"{key} = {json.dumps(value, ensure_ascii=False)}" for key, value in fields.items())
            + "\n"
            for section, fields in asdict(profile).items()
        )
        (board / "profile.toml").write_text(profile_text, encoding="utf-8")
        pins = build(staging, profile, centres, candidates, starts_at, bank=bank)
        if folder.exists() or folder.is_symlink():
            raise ValueError(f"{folder} already exists; choose a new folder")
        write_pin_slips(staging, pins)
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


def create_setup_page(base_dir: Path = Path("exams")) -> FastAPI:
    """Serve the localhost exam setup form."""
    app = FastAPI(title="Parallel200 setup", docs_url=None, redoc_url=None, openapi_url=None)
    templates = local_pages(app, Path(__file__).with_name("board") / "templates")
    base_dir = base_dir.resolve()
    build_lock = Lock()

    @app.middleware("http")
    async def only_loopback(request: Request, call_next):
        if request.client is None or request.client.host != "127.0.0.1":
            return PlainTextResponse("Open this page on this computer.", status_code=403)
        return await call_next(request)

    def render(request: Request, status: int = 200, **context) -> HTMLResponse:
        token = token_urlsafe(32)
        response = templates.TemplateResponse(
            request,
            "setup.html",
            {
                "token": token,
                "start": datetime.now().astimezone().isoformat(timespec="minutes")[:16],
                "max_bytes": MAX_QUESTION_BYTES,
                **context,
            },
            status_code=status,
        )
        response.set_cookie(CSRF_COOKIE, token, httponly=True, samesite="strict")
        return response

    def create_exam(form: dict[str, str]) -> tuple[Path, list[dict], str]:
        name = form.get("folder", "")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name):
            raise ValueError("Use a simple exam folder name with letters, digits, underscores or hyphens.")
        folder = base_dir / name
        choice = form.get("profile", "default")
        if choice not in ("default", "sample"):
            raise ValueError("Choose the default or sample profile.")
        profile = load_profile(SAMPLE_PROFILE if choice == "sample" else None)
        try:
            centres = int(form.get("centres", ""))
            candidates = int(form.get("candidates", ""))
        except ValueError as exc:
            raise ValueError("Enter whole numbers for centres and candidates per centre.") from exc
        try:
            starts_at = start_time(form.get("start", ""))
        except ValueError as exc:
            raise ValueError("Enter a valid start date and time.") from exc
        with TemporaryDirectory() as directory:
            questions = SAMPLE_QUESTIONS if choice == "sample" else None
            suffix, encoded = form.get("extension", ""), form.get("questions", "")
            if suffix or encoded:
                if suffix.lower() not in (".csv", ".jsonl"):
                    raise ValueError("Question file extension must be .csv or .jsonl.")
                try:
                    contents = base64.b64decode(encoded, altchars=b"-_", validate=True)
                except ValueError as exc:
                    raise ValueError("Question upload is not valid base64.") from exc
                if len(contents) > MAX_QUESTION_BYTES:
                    raise ValueError(UPLOAD_LIMIT)
                questions = Path(directory) / f"questions{suffix.lower()}"
                questions.write_bytes(contents)
            with build_lock:
                setup(
                    folder,
                    centres=centres,
                    candidates=candidates,
                    starts_at=starts_at,
                    profile=profile,
                    questions=questions,
                )
        assignments = json.loads((folder / "board" / "assignments.json").read_text(encoding="utf-8"))
        return folder, assignments, profile.exam.id

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> HTMLResponse:
        return render(request)

    @app.post("/", response_class=HTMLResponse)
    async def submit(request: Request) -> HTMLResponse:
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_FORM_BYTES:
                return render(request, 413, error=UPLOAD_LIMIT)
            body.extend(chunk)
        try:
            form = dict(parse_qsl(body.decode("ascii"), keep_blank_values=True, max_num_fields=12))
        except ValueError:
            return render(request, 400, error="Invalid setup form.")
        token = request.cookies.get(CSRF_COOKIE, "")
        supplied = form.get("csrf_token", "")
        if not token or not compare_digest(supplied.encode(), token.encode()):
            return render(request, 403, error="Invalid setup token. Open the form again.")
        try:
            folder, assignments, exam = await run_in_threadpool(create_exam, form)
        except (OSError, RuntimeError, ValueError) as exc:
            reason = str(exc)
            if isinstance(exc, OSError):
                return render(
                    request, 400, error="Could not access the exam files.", error_details=reason, form=form
                )
            if reason.startswith("invalid exam profile "):
                return render(
                    request, 400, error="The exam profile could not be read.", error_details=reason, form=form
                )
            return render(request, 400, error=reason.replace(f"{base_dir}/", ""), form=form)
        return render(
            request,
            exam=exam,
            folder=folder,
            assignments=assignments,
            quoted_folder=shlex.quote(str(folder)),
            quoted_profile=shlex.quote(str(folder / "board" / "profile.toml")),
            quoted_centre=shlex.quote(str(folder / "centres" / "C001")),
        )

    return app


def page_main(argv: list[str]) -> int:
    import uvicorn

    parser = argparse.ArgumentParser(prog="python -m ghostpaper.setup page", description="Local setup page")
    parser.add_argument("--port", type=int, default=8050)
    parser.add_argument("--base-dir", type=Path, default=Path("exams"))
    args = parser.parse_args(argv)
    os.umask(0o077)
    uvicorn.run(create_setup_page(args.base_dir), host="127.0.0.1", port=args.port, proxy_headers=False)
    return 0


def main() -> int:
    if sys.argv[1:2] == ["boot"]:
        return boot_main(sys.argv[2:])
    if sys.argv[1:2] == ["page"]:
        return page_main(sys.argv[2:])
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Use boot --help to add verified boot data to an existing exam.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("folder", type=Path, help="new folder for the exam")
    parser.add_argument("--profile", type=Path, help="exam profile TOML")
    parser.add_argument("--questions", type=Path, help="question bank CSV or JSONL")
    parser.add_argument("--centres", type=int, help="default: profile centre count")
    parser.add_argument("--candidates", type=int, default=2, help="per centre (default: %(default)s)")
    parser.add_argument(
        "--start",
        type=start_time,
        default=datetime.now().astimezone().replace(microsecond=0),
        metavar="TIME",
        help="when time services may release, such as 2026-12-20T10:00 (default: now)",
    )
    args = parser.parse_args()

    os.umask(0o077)  # every file is private to the person running setup
    try:
        profile = load_profile(args.profile)
        centres = args.centres if args.centres is not None else profile.centres.count
        setup(
            args.folder,
            centres=centres,
            candidates=args.candidates,
            starts_at=args.start,
            profile=profile,
            questions=args.questions,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Setup failed: {exc}", file=sys.stderr)
        return 1
    print(f"{profile.exam.id}: {centres} centres, each with its own sealed paper, in {args.folder}")
    print(f"Time services may release from {args.start.isoformat()}")
    print(
        f"PINs are not shown. Give each official only their own slip from {args.folder / 'pin-slips'}.\n"
        "Next: give each holder and centre only its own files. "
        "Move each candidate key to its own exam PC. Then delete this copy."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
