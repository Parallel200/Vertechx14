"""Build papers for multiple seeds and save the results of the fairness gate."""

from __future__ import annotations

import argparse
import json
import math
import random
import time
from pathlib import Path

from ghostpaper.bank import Bank, make_bank
from ghostpaper.profile import Profile, load_profile

from .gate import check
from .generator import GenConfig, Generator


def run(
    seed: int, n_papers: int, passes: int, noisy: float, out_dir: Path, bank: Bank, profile: Profile
) -> dict:
    b_used = None
    if noisy:
        rng = random.Random(1000 + seed)  # noqa: S311 - reproducible difficulty noise
        b_used = {q.qid: q.b + rng.gauss(0, noisy) for q in bank.questions}
    start = time.perf_counter()
    try:
        papers = Generator(bank, b_used, seed, GenConfig(n_papers=n_papers, passes=passes), profile).build()
    except RuntimeError as error:
        build_seconds = time.perf_counter() - start
        papers = None
        report = check([], bank, profile)
        report.update(passed=False, failures=[str(error)], n_failures=1)
    else:
        build_seconds = time.perf_counter() - start
        report = check(papers, bank, profile)

    report.update(seed=seed, passes=passes, noisy_sd=noisy, build_seconds=round(build_seconds, 2))
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = f"seed{seed}" + (f"-noisy{noisy}" if noisy else "")
    (out_dir / f"report-{tag}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    if papers is not None:
        assignments = [
            {"centre_id": f"C{i:03d}", "paper_id": paper["paper_id"], "version": 1}
            for i, paper in enumerate(papers[:n_papers], start=1)
        ]
        (out_dir / f"papers-{tag}.json").write_text(json.dumps(papers), encoding="utf-8")
        (out_dir / f"assignments-{tag}.json").write_text(json.dumps(assignments), encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build papers and run the fairness gate")
    parser.add_argument("--papers", type=int, help="number of main papers (default: profile centre count)")
    parser.add_argument("--seeds", type=int, default=5)
    parser.add_argument(
        "--passes",
        type=int,
        default=GenConfig.passes,
        help="balancing passes per paper (default: %(default)s; use 6 for 5,400 papers)",
    )
    parser.add_argument("--noisy", type=float, default=0.0, metavar="SD")
    parser.add_argument("--out", type=Path, default=Path("runs"))
    parser.add_argument("--profile", type=Path)
    args = parser.parse_args(argv)
    if args.papers is not None and args.papers < 1:
        parser.error("--papers must be positive")
    if args.seeds < 1:
        parser.error("--seeds must be positive")
    if args.passes < 1:
        parser.error("--passes must be positive")
    if not math.isfinite(args.noisy) or args.noisy < 0:
        parser.error("--noisy must be finite and non-negative")

    profile = load_profile(args.profile)
    bank = make_bank(seed=0, profile=profile)
    n_papers = args.papers if args.papers is not None else profile.centres.count
    all_passed = True
    for seed in range(args.seeds):
        report = run(seed, n_papers, args.passes, args.noisy, args.out, bank, profile)
        passed = report["passed"]
        all_passed &= passed
        print(
            f"seed {seed} {'PASS' if passed else 'FAIL'}  "
            f"spread {report['spread_marks']}  overlap max {report['overlap_max']}  "
            f"{report['build_seconds']} s"
        )
    print("GATE PASS" if all_passed else "GATE FAIL")
    return int(not all_passed)


if __name__ == "__main__":
    raise SystemExit(main())
