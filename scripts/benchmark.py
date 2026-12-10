"""Measure the system at national exam size and record the results with the machine that ran them.

    uv run python scripts/benchmark.py seal release

Each part replaces its own section of docs/benchmark.json; docs/benchmark.md is rendered from that file.
"""

import argparse
import inspect
import json
import multiprocessing as mp
import os
import platform
import random
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import partial
from http.client import HTTPException
from multiprocessing.connection import Connection
from multiprocessing.pool import Pool
from pathlib import Path
from statistics import quantiles
from tempfile import TemporaryDirectory, TemporaryFile

from argon2 import PasswordHasher
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from ghostpaper.attribution import LeakMatcher
from ghostpaper.bank import make_bank
from ghostpaper.exam_paper import encode_paper
from ghostpaper.generator import GenConfig, Generator, check
from ghostpaper.hub.app import app as hub
from ghostpaper.hub.exam import ExamSession
from ghostpaper.hub.serve import serve
from ghostpaper.hub.terminals import TerminalGate
from ghostpaper.integrity import inclusion_proof, leaf_hash, merkle_root, verify_inclusion
from ghostpaper.integrity.close_record import CloseRecord, sheet_leaf, sign_record, verify_record
from ghostpaper.profile import load_profile
from ghostpaper.release.code import encode_code
from ghostpaper.release.shares import combine, deal, decode_shares, encode_shares, exam_tag
from ghostpaper.release.unlock import HubState, unlock, unlock_with_code
from ghostpaper.sealing.keys import generate_board_key, generate_device_key
from ghostpaper.sealing.package import open_package, seal
from ghostpaper.sealing.terminals import approve_terminal
from ghostpaper.terminal.client import answer, post
from ghostpaper.terminal.exam import DIRECTORY as TERMINAL_FILES
from ghostpaper.terminal.exam import sign_sheet

REQUIRED, NATIONAL, STRETCH = 500, 5_400, 54_000
REQUIRED_CANDIDATES, NATIONAL_CANDIDATES = 211_000, 2_279_000  # both about 422 a centre
SLOT = 1
CLOSED_AT = 1_800_000_000
PROCESSES = 6
SCANNED_PAPER_BYTES = 1_000_000
DOCS = Path(__file__).resolve().parent.parent / "docs"

type Row = dict[str, str | int | float]


class Exam:
    """Everything the workers need to seal and open papers. Worker processes inherit one copy."""

    def __init__(self) -> None:
        self.profile = load_profile()
        self.bank = make_bank(0, self.profile)
        self.pools = [self.bank.by_topic(topic) for topic in range(self.profile.bank.topics)]
        self.board_key = generate_board_key()
        self.hub_key = Ed25519PrivateKey.generate()
        self.id = self.profile.exam.id
        self.R, trustees, time_services, self.share_hashes = deal(self.profile, self.id, SLOT)
        release = self.profile.release
        quorum = trustees[: release.trustee_threshold] + time_services[: release.time_service_threshold]
        self.message = encode_shares(quorum, exam=self.id, slot=SLOT, profile=self.profile)
        self.code = encode_code(self.R, self.id, SLOT)
        self.scan = random.Random(0).randbytes(SCANNED_PAPER_BYTES)  # noqa: S311 - filler, not a secret

    def qids(self, centre: int) -> list[str]:
        """Questions of a random topic-balanced paper, the same on every run."""
        rng = random.Random(centre)  # noqa: S311 - reproducible synthetic papers
        return [q.qid for pool in self.pools for q in rng.sample(pool, self.profile.paper.per_topic)]

    def paper(self, centre: int) -> bytes:
        return encode_paper(self.bank, f"P{centre:04d}", 1, self.qids(centre))

    def seal(self, paper: bytes, centre: int, device_key: X25519PrivateKey):
        return seal(
            paper,
            R=self.R,
            device_pub=device_key.public_key(),
            exam=self.id,
            slot=SLOT,
            centre=centre,
            version=1,
            board_key=self.board_key,
            share_hashes=self.share_hashes,
        )


exam: Exam


def _start_worker(shared: Exam) -> None:
    global exam
    exam = shared


@contextmanager
def worker_pool(shared: Exam, processes: int) -> Iterator[Pool]:
    with mp.get_context("fork").Pool(processes, _start_worker, (shared,)) as pool:
        pool.map(abs, range(processes))  # wait for the workers to start
        yield pool


@contextmanager
def peak_memory() -> Iterator[dict[str, float]]:
    """Sample the memory of this process and its workers, counting shared pages once."""
    peak = {"MB": 0.0}
    done = threading.Event()

    def sample() -> None:
        while True:
            total = 0
            for pid in [os.getpid(), *(child.pid for child in mp.active_children())]:
                try:
                    lines = Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines()
                except OSError:  # the worker has just exited
                    continue
                total += sum(int(line.split()[1]) for line in lines if line.startswith("Pss:"))
            peak["MB"] = max(peak["MB"], round(total / 1000, 1))
            if done.wait(0.25):
                return

    thread = threading.Thread(target=sample)
    thread.start()
    try:
        yield peak
    finally:
        done.set()
        thread.join()


def latency(operation: Callable[[], object], runs: int) -> tuple[float, float]:
    """Return the p50 and p95 time in milliseconds."""
    times = []
    for _ in range(runs):
        start = time.perf_counter()
        operation()
        times.append((time.perf_counter() - start) * 1000)
    return percentiles(times)


def percentiles(times: list[float]) -> tuple[float, float]:
    """Return p50 and p95."""
    cuts = quantiles(times, n=20, method="inclusive")
    return round(cuts[9], 3), round(cuts[18], 3)


def _seal_one(task: tuple[int, bytes], scanned: bool) -> tuple[int, int]:
    centre, device_key = task
    paper = exam.scan if scanned else exam.paper(centre)
    package, manifest = exam.seal(paper, centre, X25519PrivateKey.from_private_bytes(device_key))
    return len(paper), len(json.dumps([package, manifest], separators=(",", ":")))


def benchmark_seal(required: int = REQUIRED, national: int = NATIONAL, stretch: int = STRETCH) -> list[Row]:
    """Assemble, encrypt, sign and serialise one package per centre.

    Packages are JSON with hex ciphertext, so each is about twice the size of its paper.
    The 1 MB scan is random filler. Hub device keys already exist when the timer starts.
    """
    shared = Exam()
    keys = [generate_device_key().private_bytes_raw() for _ in range(max(required, national, stretch))]
    cases = [
        ("text", required, 1),
        ("text", required, PROCESSES),
        ("text", national, PROCESSES),
        ("text", stretch, PROCESSES),
        ("1 MB scan", national, PROCESSES),
    ]
    rows = []
    for content, centres, processes in cases:
        work = partial(_seal_one, scanned=content != "text")
        with worker_pool(shared, processes) as pool, peak_memory() as peak:
            tasks = enumerate(keys[:centres], start=1)
            start = time.perf_counter()
            sizes = list(pool.imap_unordered(work, tasks, chunksize=16))
            seconds = time.perf_counter() - start
        total = sum(package for _, package in sizes)
        rows.append(
            {
                "Paper": content,
                "Centres": centres,
                "Processes": processes,
                "Seconds": round(seconds, 2),
                "Packages/s": round(centres / seconds),
                "Paper KB (mean)": round(sum(paper for paper, _ in sizes) / centres / 1000, 1),
                "Package KB (mean)": round(total / centres / 1000, 1),
                "All packages MB": round(total / 1e6, 1),
                "Peak memory MB": peak["MB"],
            }
        )
    return rows


def _release_one(task: tuple[int, bytes]) -> bool:
    """Open one centre's package from the shared release message, as its hub would (without PINs)."""
    centre, raw_key = task
    device_key = X25519PrivateKey.from_private_bytes(raw_key)
    paper = exam.paper(centre)
    package, manifest = exam.seal(paper, centre, device_key)
    shares = decode_shares(exam.message, exam=exam.id, slot=SLOT, profile=exam.profile)
    opened = open_package(
        package,
        manifest,
        manifest["signature"],
        R=combine(shares, manifest["share_hashes"], exam.id, SLOT, exam.profile),
        device_priv=device_key,
        board_pub=exam.board_key.public_key(),
        my_centre=centre,
    )
    return opened == paper


def benchmark_release(
    required: int = REQUIRED, national: int = NATIONAL, stretch: int = STRETCH
) -> list[Row]:
    """Send one release message to every centre, and count the centres whose own package it opens."""
    shared = Exam()
    rows = []
    for centres in (required, national, stretch):
        keys = [generate_device_key().private_bytes_raw() for _ in range(centres)]
        with worker_pool(shared, PROCESSES) as pool:
            opened = sum(pool.imap_unordered(_release_one, enumerate(keys, start=1), chunksize=16))
        rows.append(
            {
                "Centres": centres,
                "Share message bytes": len(shared.message),
                "Release code bytes": len(shared.code),
                "Centres that opened their paper": opened,
            }
        )
    return rows


def benchmark_unlock(combine_runs: int = 1000, unlock_runs: int = 100) -> list[Row]:
    """Time one hub's work at release. It does not depend on the number of centres."""
    shared = Exam()
    profile, device_key = shared.profile, generate_device_key()
    package, manifest = shared.seal(shared.paper(1), 1, device_key)
    pins = ("1379", "8264")
    hasher = PasswordHasher()
    hub = HubState(1, device_key, shared.board_key.public_key(), tuple(hasher.hash(pin) for pin in pins))

    def rebuild() -> bytes:
        shares = decode_shares(shared.message, exam=shared.id, slot=SLOT, profile=profile)
        return combine(shares, manifest["share_hashes"], shared.id, SLOT, profile)

    if rebuild() != shared.R:
        raise RuntimeError("the rebuilt release value is wrong")
    operations = [
        ("Verify shares and rebuild R", rebuild, combine_runs),
        (
            "Full unlock from shares, with two PINs",
            lambda: unlock(package, manifest, [shared.message], profile=profile, hub=hub, pins=pins),
            unlock_runs,
        ),
        (
            "Full unlock from the release code, with two PINs",
            lambda: unlock_with_code(package, manifest, shared.code, hub=hub, pins=pins),
            unlock_runs,
        ),
    ]
    rows = []
    for name, operation, runs in operations:
        p50, p95 = latency(operation, runs)
        rows.append({"Hub operation": name, "Runs": runs, "p50 ms": p50, "p95 ms": p95})
    return rows


def _build_papers(task: tuple[int, int, int]) -> tuple[list[dict], float]:
    count, passes, seed = task
    profile = load_profile()
    start = time.perf_counter()
    config = GenConfig(n_papers=count, passes=passes)
    papers = Generator(make_bank(0, profile), seed=seed, config=config, profile=profile).build()
    return papers, time.perf_counter() - start


def benchmark_papers(required: int = REQUIRED, national: int = NATIONAL, seeds: int = 5) -> list[Row]:
    """Generate one paper per centre from the profile's question bank, then run the full fairness gate.

    Each build uses one process, because each paper is checked against all earlier ones; builds for
    different seeds ran side by side. Three balancing passes is the generator's default.
    National size uses six: `python -m ghostpaper.generator --papers 5400 --passes 6`.
    """
    profile = load_profile()
    bank = make_bank(0, profile)
    cases = [(required, 3), (national, 3), (national, 6)]
    tasks = [(count, passes, seed) for count, passes in cases for seed in range(seeds)]
    with mp.get_context("fork").Pool(min(PROCESSES, seeds)) as pool:
        builds = pool.map(_build_papers, tasks, chunksize=1)
    rows = []
    for (_, passes, seed), (papers, build_seconds) in zip(tasks, builds, strict=True):
        with peak_memory() as peak:
            start = time.perf_counter()
            report = check(papers, bank, profile)
            gate_seconds = time.perf_counter() - start
        rows.append(
            {
                "Centre papers": report["n_main"],
                "Balancing passes": passes,
                "Seed": seed,
                "Gate": "pass" if report["passed"] else "FAIL",
                f"Max overlap (limit {report['overlap_cap']})": report["overlap_max"],
                f"Max score spread (limit {report['spread_limit']})": max(report["spread_marks"].values()),
                "Build seconds": round(build_seconds, 1),
                "Gate seconds": round(gate_seconds, 1),
                "Gate memory MB": peak["MB"],
            }
        )
    return rows


def _centre_leaves(centre: int, candidates: int) -> tuple[list[bytes], int]:
    """Write one centre's final answer sheets. Returns their Merkle leaves and total size."""
    rng = random.Random(centre)  # noqa: S311 - reproducible synthetic answers
    context = {"exam": exam.id, "slot": SLOT, "centre": centre, "paper_id": f"P{centre:04d}", "version": 1}
    qids = exam.qids(centre)
    leaves, size = [], 0
    for number in range(1, candidates + 1):
        candidate_id = f"C{centre:04d}-{number:04d}"
        answers = dict(zip(qids, rng.choices("ABCD", k=len(qids)), strict=True))
        fields = {**context, "candidate_id": candidate_id, "answers": answers}
        sheet = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()
        leaves.append(sheet_leaf(exam.id, SLOT, centre, candidate_id, sheet))
        size += len(sheet)
    return leaves, size


def _close_centre(task: tuple[int, int]) -> tuple[bytes, int]:
    centre, candidates = task
    leaves, size = _centre_leaves(centre, candidates)
    record = CloseRecord(exam_tag(exam.id), SLOT, centre, len(leaves), merkle_root(leaves), CLOSED_AT)
    return sign_record(record, exam.hub_key), size


def _prove_candidate(centre: int, candidates: int, records: list[bytes], national_root: bytes) -> int:
    """Link one candidate's sheet to the national root, as an auditor would. Returns the proof's bytes."""
    leaves, _ = _centre_leaves(centre, candidates)
    record = verify_record(records[centre - 1], exam.hub_key.public_key())
    sheet_index, record_index = candidates // 2, centre - 1
    sheet_proof = inclusion_proof(leaves, sheet_index)
    record_proof = inclusion_proof(records, record_index)
    if not (
        verify_inclusion(leaf_hash(leaves[sheet_index]), sheet_index, record.count, sheet_proof, record.root)
        and verify_inclusion(
            leaf_hash(records[record_index]), record_index, len(records), record_proof, national_root
        )
    ):
        raise RuntimeError("the candidate's proof does not verify")
    return sum(map(len, sheet_proof + record_proof)) + len(records[record_index])


def benchmark_records(
    required: tuple[int, int] = (REQUIRED, REQUIRED_CANDIDATES),
    national: tuple[int, int] = (NATIONAL, NATIONAL_CANDIDATES),
) -> list[Row]:
    """Close every centre, then combine the signed close records into one national Merkle root.

    Closing includes writing the synthetic answer sheets, and here one laptop does it for all centres.
    The board then verifies every record's signature and builds the root in one process. The proof links
    one candidate's sheet to the national root; it includes the centre's close record.
    """
    shared = Exam()
    _start_worker(shared)
    rows = []
    for centres, candidates in (required, national):
        each, extra = divmod(candidates, centres)
        tasks = [(centre, each + (centre <= extra)) for centre in range(1, centres + 1)]
        with worker_pool(shared, PROCESSES) as pool, peak_memory() as peak:
            start = time.perf_counter()
            closed = pool.map(_close_centre, tasks, chunksize=8)
            close_seconds = time.perf_counter() - start
            records = [record for record, _ in closed]
            start = time.perf_counter()
            counted = sum(verify_record(record, shared.hub_key.public_key()).count for record in records)
            root = merkle_root(records)
            root_seconds = time.perf_counter() - start
        if counted != candidates:
            raise RuntimeError("the close records do not cover every answer sheet")
        rows.append(
            {
                "Centres": centres,
                "Answer sheets": counted,
                "Sheets MB": round(sum(size for _, size in closed) / 1e6),
                "Processes": PROCESSES,
                "Close all centres, seconds": round(close_seconds, 1),
                "Sheets/s": round(counted / close_seconds),
                "Verify records and build root, seconds": round(root_seconds, 2),
                "Proof bytes for one candidate": _prove_candidate(*tasks[centres // 2], records, root),
                "Peak memory MB": peak["MB"],
            }
        )
    return rows


def _run_hub(pipe: Connection, database: Path, terminal_keys: dict[str, bytes]) -> None:
    """Serve one exam from the real hub app until told to stop, then close it and return the record."""
    keys = {name: Ed25519PublicKey.from_public_bytes(key) for name, key in terminal_keys.items()}
    hub.state.exam = ExamSession(
        database, exam=exam.id, slot=SLOT, centre=1, paper=exam.paper(1), terminals=keys, hub_key=exam.hub_key
    )
    approval = approve_terminal(TERMINAL_FILES, exam.board_key)
    hub.state.terminal_gate = TerminalGate(exam.board_key.public_key(), approval, keys)
    with serve(hub) as address:
        pipe.send(address)
        pipe.recv()
    pipe.send(hub.state.exam.close())


def _open_exam(address: str, name: str, key: Ed25519PrivateKey, _: None) -> tuple[int, dict]:
    status, reply = post(address, "/terminal/challenge", {"terminal_id": name})
    if status == 200:
        proof = answer(name, key, bytes.fromhex(reply["nonce"]), TERMINAL_FILES)
        status, reply = post(address, "/terminal/paper", proof)
    return status, reply


def _submit(address: str, name: str, key: Ed25519PrivateKey, paper: str) -> tuple[int, dict]:
    fields = json.loads(paper)
    answers = {question["qid"]: "A" for question in fields["questions"]}
    return post(address, "/exam/submit", sign_sheet(fields, answers, key))


def _candidates(
    task: tuple[Callable, str, list[tuple], float],
) -> list[tuple[str, float, float, dict | None]]:
    """Act for a group of candidates, one thread each, at their arrival times."""
    action, address, people, start_at = task

    def act(person: tuple[str, bytes, str | None, float]) -> tuple[str, float, float, dict | None]:
        name, raw_key, paper, delay = person
        key = Ed25519PrivateKey.from_private_bytes(raw_key)
        time.sleep(max(0, start_at + delay - time.time()))
        start = time.perf_counter()
        try:
            status, reply = action(address, name, key, paper)
        except (OSError, HTTPException, ValueError):  # timed out, dropped or not JSON
            status, reply = 0, {}
        milliseconds = (time.perf_counter() - start) * 1000
        return name, milliseconds, time.time() - start_at, reply if status == 200 else None

    with ThreadPoolExecutor(len(people)) as threads:
        return list(threads.map(act, people))


def _disk_sync(folder: Path) -> float:
    """Return the p95 time in milliseconds to write 4 KB to this disk and wait until it is stored."""
    with TemporaryFile(dir=folder) as file:

        def write() -> None:
            file.write(bytes(4096))
            file.flush()
            os.fsync(file.fileno())

        return latency(write, 50)[1]


def benchmark_hub(
    sizes: tuple[int, ...] = (500, 1000),
    windows: tuple[float, ...] = (0, 30),
    clients: int = 4,
    disk: Path = DOCS.parent,
) -> list[Row]:
    """Serve one centre's whole exam from a single hub process over loopback HTTP.

    Every candidate passes the terminal check, fetches a shuffled paper and submits a signed sheet, either
    all at the same moment or spread evenly over a window. A failed request is not retried, and the terminal
    gives up after 10 s. Latency covers successful operations, with the simulated terminals on the same
    machine. Every accepted sheet is in the signed close record. The answer database is on disk, and
    the disk sync time just before each run shows how busy that disk was.
    """
    shared = Exam()
    _start_worker(shared)
    fork = mp.get_context("fork")
    rows = []
    for count, window in [(count, window) for count in sizes for window in windows]:
        keys = {f"C0001-{number:04d}": Ed25519PrivateKey.generate() for number in range(1, count + 1)}
        public = {name: key.public_key().public_bytes_raw() for name, key in keys.items()}
        with TemporaryDirectory(dir=disk) as folder:
            sync = round(_disk_sync(Path(folder)), 1)
            pipe, hub_pipe = fork.Pipe()
            server = fork.Process(target=_run_hub, args=(hub_pipe, Path(folder) / "hub.sqlite", public))
            server.start()
            if not pipe.poll(30):
                raise RuntimeError("the hub did not start")
            address = pipe.recv()
            papers: dict[str, str | None] = dict.fromkeys(keys)
            with fork.Pool(clients) as pool:
                for label, action in (("Open the exam", _open_exam), ("Submit answers", _submit)):
                    people = [
                        (name, keys[name].private_bytes_raw(), paper, window * index / count)
                        for index, (name, paper) in enumerate(papers.items())
                    ]
                    start_at = time.time() + 2  # time for every client thread to start
                    groups = [(action, address, people[i::clients], start_at) for i in range(clients)]
                    results = [result for group in pool.map(_candidates, groups) for result in group]
                    accepted = {name: reply for name, _, _, reply in results if reply is not None}
                    times = [milliseconds for name, milliseconds, _, _ in results if name in accepted]
                    p50, p95 = percentiles(times) if len(times) > 1 else (0.0, 0.0)
                    rows.append(
                        {
                            "Candidates": count,
                            "Arrival": f"over {window:g} s" if window else "all at once",
                            "Operation": label,
                            "Attempts": len(results),
                            "Errors": len(results) - len(accepted),
                            "p50 ms": round(p50),
                            "p95 ms": round(p95),
                            "Slowest ms": round(max(times, default=0)),
                            "All finished after, seconds": round(max(done for _, _, done, _ in results), 1),
                            "Disk sync p95 ms": sync,
                        }
                    )
                    if action is _open_exam:
                        papers = {name: reply["paper"] for name, reply in accepted.items()}
            pipe.send("stop")
            record = verify_record(pipe.recv(), shared.hub_key.public_key())
            server.join()
        if record.count < len(accepted):
            raise RuntimeError("the hub lost an accepted answer sheet")
    return rows


def _reword(text: str) -> str:
    """Change the opening words and drop the topic and item labels, as someone retyping a question might."""
    body = text.split("] ", 1)[1].rsplit(" (item", 1)[0]
    return "Work out the " + body.split(" the ", 1)[1]


def benchmark_leaks(
    required: int = REQUIRED, national: int = NATIONAL, sizes: tuple[int, ...] = (5, 20, 90), leaks: int = 100
) -> list[Row]:
    """Match leaks made from random questions of one centre paper against every paper, one process.

    A leak counts as traced when the right paper explains more of its questions than any other paper.
    It is tied when several papers explain it equally well, and wrong when another paper explains more.
    Reworded leaks have a new opening and no topic or item label, but keep the numbers.
    """
    profile = load_profile()
    bank = make_bank(0, profile)
    with mp.get_context("fork").Pool(2) as pool:
        builds = pool.map(_build_papers, [(required, 3, 0), (national, 6, 0)], chunksize=1)
    rows = []
    for papers, _ in builds:
        start = time.perf_counter()
        matcher = LeakMatcher(bank, papers)
        setup = time.perf_counter() - start
        centre_papers = [paper for paper in papers if paper["kind"] == "main"]
        for wording, rewrite in (("exact", str), ("reworded", _reword)):
            for size in sizes:
                rng = random.Random(size)  # noqa: S311 - reproducible synthetic leaks
                times, traced, wrong = [], 0, 0
                for _ in range(leaks):
                    paper = rng.choice(centre_papers)
                    leak = [rewrite(bank.get(qid).text) for qid in rng.sample(paper["qids"], size)]
                    start = time.perf_counter()
                    report = matcher.match_leak(leak)
                    times.append((time.perf_counter() - start) * 1000)
                    if report.best_count > report.next_best_count:
                        traced += report.best == paper["paper_id"]
                        wrong += report.best != paper["paper_id"]
                p50, p95 = percentiles(times)
                rows.append(
                    {
                        "Centre papers": len(centre_papers),
                        "Wording": wording,
                        "Questions leaked": size,
                        "Leaks": leaks,
                        "Traced": traced,
                        "Tied": leaks - traced - wrong,
                        "Wrong": wrong,
                        "p50 ms": round(p50, 1),
                        "p95 ms": round(p95, 1),
                        "Setup seconds": round(setup, 2),
                    }
                )
    return rows


PARTS: dict[str, tuple[str, Callable[[], list[Row]]]] = {
    "seal": ("Sealing packages", benchmark_seal),
    "release": ("One release message for every centre", benchmark_release),
    "unlock": ("Unlocking at one hub", benchmark_unlock),
    "papers": ("Generating papers", benchmark_papers),
    "records": ("Closing the exam", benchmark_records),
    "hub": ("One hub under load", benchmark_hub),
    "leaks": ("Tracing leaks", benchmark_leaks),
}


def machine() -> dict[str, str | int | float]:
    """Describe the machine and its current load, without identifying it."""
    cpu = next(
        line.split(":", 1)[1].strip()
        for line in Path("/proc/cpuinfo").read_text().splitlines()
        if line.startswith("model name")
    )
    return {
        "cpu": cpu,
        "threads": os.cpu_count() or 0,
        "ram_gb": round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1e9, 1),
        "os": f"{platform.system()} {platform.release()}",
        "python": platform.python_version(),
        "load_before": round(os.getloadavg()[0], 1),
    }


def _commit() -> str:
    command = ["git", "describe", "--always", "--dirty", "--exclude=*"]
    return subprocess.run(command, cwd=DOCS, capture_output=True, text=True, check=True).stdout.strip()  # noqa: S603


def render(results: dict) -> str:
    lines = [
        "# Scale benchmark",
        "",
        "Generated by `uv run python scripts/benchmark.py`; raw results are in `benchmark.json`. "
        "Every value was measured unless its column says calculated. Papers are synthetic.",
    ]
    for part, (title, function) in PARTS.items():
        if part not in results:
            continue
        result = results[part]
        rows, host = result["rows"], result["machine"]
        columns = list(rows[0])
        lines += ["", f"## {title}", "", inspect.cleandoc(function.__doc__ or ""), ""]
        lines.append("| " + " | ".join(columns) + " |")
        lines.append("|" + "---|" * len(columns))
        for row in rows:
            cells = (f"{v:,}" if isinstance(v, int | float) else v for v in row.values())
            lines.append("| " + " | ".join(cells) + " |")
        lines += [
            "",
            f"{host['cpu']}, {host['threads']} threads, {host['ram_gb']} GB RAM, {host['os']}, "
            f"Python {host['python']}; load {host['load_before']} before the run; "
            f"commit {result['commit']}, {result['measured_at']}.",
        ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("parts", nargs="+", choices=PARTS)
    parser.add_argument("--out", type=Path, default=DOCS, help="folder for benchmark.json and benchmark.md")
    args = parser.parse_args(argv)
    path = args.out / "benchmark.json"
    commit = _commit()  # before this run changes the results file
    for part in args.parts:
        entry = {
            "measured_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
            "commit": commit,
            "machine": machine(),
            "rows": PARTS[part][1](),
        }
        results = json.loads(path.read_text()) if path.exists() else {}
        results[part] = entry
        path.write_text(json.dumps(results, indent=2) + "\n")
        (args.out / "benchmark.md").write_text(render(results))
        print(render({part: entry}).split("## ", 1)[1])


if __name__ == "__main__":
    main()
