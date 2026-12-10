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
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import partial
from multiprocessing.pool import Pool
from pathlib import Path
from statistics import quantiles

from argon2 import PasswordHasher
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from ghostpaper.bank import make_bank
from ghostpaper.generator import GenConfig, Generator, check
from ghostpaper.profile import load_profile
from ghostpaper.release.code import encode_code
from ghostpaper.release.shares import combine, deal, decode_shares, encode_shares
from ghostpaper.release.unlock import HubState, unlock, unlock_with_code
from ghostpaper.sealing.keys import generate_board_key, generate_device_key
from ghostpaper.sealing.package import open_package, seal

REQUIRED, NATIONAL, STRETCH = 500, 5_400, 54_000
SLOT = 1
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
        self.id = self.profile.exam.id
        self.R, trustees, time_services, self.share_hashes = deal(self.profile, self.id, SLOT)
        release = self.profile.release
        quorum = trustees[: release.trustee_threshold] + time_services[: release.time_service_threshold]
        self.message = encode_shares(quorum, exam=self.id, slot=SLOT, profile=self.profile)
        self.code = encode_code(self.R, self.id, SLOT)
        self.scan = random.Random(0).randbytes(SCANNED_PAPER_BYTES)  # noqa: S311 - filler, not a secret

    def paper(self, centre: int) -> bytes:
        """Question text and options for a random topic-balanced paper, the same on every run."""
        rng = random.Random(centre)  # noqa: S311 - reproducible synthetic papers
        questions = [q for pool in self.pools for q in rng.sample(pool, self.profile.paper.per_topic)]
        content = [{"qid": q.qid, "text": q.text, "options": q.options} for q in questions]
        return json.dumps(content, separators=(",", ":")).encode()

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


PARTS: dict[str, tuple[str, Callable[[], list[Row]]]] = {
    "seal": ("Sealing packages", benchmark_seal),
    "release": ("One release message for every centre", benchmark_release),
    "unlock": ("Unlocking at one hub", benchmark_unlock),
    "papers": ("Generating papers", benchmark_papers),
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
