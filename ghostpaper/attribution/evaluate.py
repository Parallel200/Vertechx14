"""Evaluate the frozen attribution pipeline on seeded synthetic leaks."""

import argparse
import json
from collections import Counter
from collections.abc import Iterable, Iterator
from math import sqrt
from pathlib import Path

from ghostpaper.bank import Bank, load_questions, make_bank
from ghostpaper.generator import GenConfig, Generator
from ghostpaper.integrity.commitment import Commitment, commit, to_public
from ghostpaper.profile import load_profile

from . import confidence, keys
from . import matcher as matching
from .claims import check_claim, make_claim_bundle
from .simulate import EXPECTED, MAX_DECOY_PERCENT, MAX_EDIT_PERCENT, Leak, LeakSimulator, centre_id

DEFAULT_PER_KIND = 40
BANK_SEED = 0
SPLITS = {
    "dev": ("Dev · reference only", 0, 0, 99),
    "test_a": ("Test A · new papers, new leaks", 1, 2000, 2499),
    "test_b": ("Test B · same papers, new leaks", 0, 1000, 1499),
}
OUTCOMES = ("correct", "partial", "abstained", "false_accusation")
THRESHOLDS = {
    module.__name__.rsplit(".", 1)[-1]: {name: getattr(module, name) for name in names.split()}
    for module, names in (
        (
            matching,
            "REPHRASED_SIM NEAR_SIM DOUBTFUL_SIM STYLE_SIM AMBIGUOUS_MARGIN MIXED_SHARE MIXED_MIN_EXTRA",
        ),
        (
            confidence,
            "SHORTLIST MAX_PAPERS EPS EXTRA_PAPER_PENALTY CONFIRMED_WEIGHT REPHRASED_WEIGHT "
            "CONTRADICTION_FACTOR CONFIDENT MIN_MATCHED MAX_UNEXPLAINED",
        ),
        (keys, "KEY_ALPHA KEY_MARGIN"),
    )
}


def classify(leak: Leak, status: str, papers: Iterable[str] = ()) -> str:
    """Assign one outcome based on the final status, ignoring suggestions on abstention.

    A fit with any paper outside truth is false. An exact fit is correct, and
    a nonempty proper subset is partial for mixed leaks. An abstention is
    correct for empty truth, adversarial near-misses and framing. For framing
    the status comes from the claim check and any fit is a false accusation.
    Other abstentions are unresolved and counted as abstained.
    """
    if status == "no reliable match":
        return (
            "correct" if not leak.truth or leak.kind in {"adversarial_near_miss", "framing"} else "abstained"
        )
    if status != "fits":
        raise ValueError(f"Unknown result status {status!r}")
    fitted = frozenset(papers)
    if leak.kind == "framing" or fitted - leak.truth:
        return "false_accusation"
    if fitted and fitted == leak.truth:
        return "correct"
    if fitted and leak.kind == "mixed":
        return "partial"
    raise ValueError("A paper fit must name a source")


def evaluate(
    leaks: Iterable[Leak],
    matcher: matching.LeakMatcher,
    bank: Bank,
    papers: list[dict],
    commitment: Commitment,
) -> dict:
    """Score each leak once and count all abstentions as a separate diagnostic."""
    papers_by_id = {paper["paper_id"]: paper for paper in papers}
    public = to_public(commitment)
    bundles = {}
    by_kind = {kind: Counter(dict.fromkeys(("n", *OUTCOMES, "total_abstentions"), 0)) for kind in EXPECTED}
    for leak in leaks:
        if leak.kind == "answer_key_only":
            result = keys.match_key_leak(keys.parse_key_leak(leak.text), bank, papers)
            status = result.status
            fitted = (result.best.paper_id,) if result.best else ()
        else:
            attribution = confidence.attribute_leak(matcher, leak.text)
            status, fitted = attribution.status, attribution.papers
            if leak.kind == "framing":
                if leak.claim is None:
                    raise ValueError("Framing leaks require a claimed centre")
                if leak.claim not in bundles:
                    bundles[leak.claim] = make_claim_bundle(commitment, leak.claim, papers_by_id)
                status = check_claim(attribution, leak.claim, public, bundles[leak.claim]).status
        counts = by_kind[leak.kind]
        counts["n"] += 1
        counts[classify(leak, status, fitted)] += 1
        counts["total_abstentions"] += status == "no reliable match"
    overall = {key: sum(counts[key] for counts in by_kind.values()) for key in by_kind["single"]}
    return {"by_kind": {kind: dict(counts) for kind, counts in by_kind.items()}, "overall": overall}


def wilson(k: int, n: int) -> tuple[float, float]:
    """Return the two-sided Wilson 95% interval for a binomial proportion."""
    if not n:
        return 0.0, 1.0
    z = 1.959963984540054
    p = k / n
    scale = 1 + z**2 / n
    centre = (p + z**2 / (2 * n)) / scale
    radius = z * sqrt((p * (1 - p) + z**2 / (4 * n)) / n) / scale
    return max(0.0, centre - radius), min(1.0, centre + radius)


def _leaks(
    bank: Bank, papers: list[dict], start: int, stop: int, per_kind: int, overlap_cap: int
) -> Iterator[Leak]:
    # When more samples are requested than seeds, draw repeatedly from each seed's stream.
    for offset in range(min(per_kind, stop - start + 1)):
        simulator = LeakSimulator(bank, papers, start + offset, overlap_cap=overlap_cap)
        for _ in range(offset, per_kind, stop - start + 1):
            for kind in EXPECTED:
                yield simulator.generate(kind)


def _rate(k: int, n: int) -> str:
    return f"{k} / {n} ({100 * k / n if n else 0:.1f}%)"


def write_report(results: dict, out: Path) -> None:
    """Write the split results and the frozen evaluation settings as Markdown."""
    settings = results["settings"]
    bank_description = (
        f"All splits use the question file `{settings['questions']}` and profile `{settings['profile']}`. "
        if "questions" in settings
        else f"All splits use bank seed {settings['bank_seed']}. "
    )
    lines = [
        "# Leak simulator and held-out evaluation",
        "",
        f"Each split samples {settings['per_kind']} leaks per kind against "
        f"{settings['main_papers']} main papers and {settings['contingency_papers']} contingency papers. "
        + bank_description
        + f"The default is {DEFAULT_PER_KIND} leaks per kind to keep the full-paper evaluation practical.",
        "",
        "A **correct** outcome fits the full source set or abstains when abstention is expected. "
        "A mixed leak is **partial** when the fit names a nonempty proper subset of its source papers. "
        "A **false accusation** is any fit naming a paper outside the truth set, including any fit "
        "when that set is empty. For framing, the verified centre claim is the decision and any "
        "claim fit is a false accusation. **Abstained** counts unresolved cases where a fit was expected. "
        "**All abstentions** includes both correct and unresolved abstentions. Every rate uses the number "
        "of leaks in its row as the denominator.",
        "",
        "![Attribution outcomes by leak type](outcomes.svg)",
        "",
        "![Overall false-accusation and abstention rates](false_accusations.svg)",
    ]
    if "questions" in settings:
        lines.extend(
            [
                "",
                "The simulator edits numeric facts and introduces OCR errors in the question stems, "
                "including stems without the generated bank's labels or wording.",
            ]
        )
    for split in ("test_a", "test_b", "dev"):
        data = results["splits"][split]
        start, stop = data["leak_seed_range"]
        used_start, used_stop = data["used_leak_seed_range"]
        lines.extend(
            [
                "",
                f"## {data['label']}",
                "",
                f"Paper seed {data['paper_seed']}. Leak seed window {start}–{stop}. "
                f"This run used {used_start}–{used_stop}.",
                "",
                "| Kind | n | Correct | Partial | Abstained | False accusations | All abstentions |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for kind, counts in [*data["by_kind"].items(), ("**Overall**", data["overall"])]:
            n = counts["n"]
            cells = [_rate(counts[key], n) for key in (*OUTCOMES, "total_abstentions")]
            lines.append("| " + " | ".join((kind, str(n), *cells)) + " |")
        overall = data["overall"]
        k, n = overall["false_accusation"], overall["n"]
        low, high = wilson(k, n)
        lines.extend(
            [
                "",
                f"Overall false-accusation rate **{_rate(k, n)}** (Wilson 95% interval "
                f"{100 * low:.2f}%–{100 * high:.2f}%).",
            ]
        )
    lines.extend(["", "## Expected outcomes", ""])
    lines.extend(f"- `{kind}` — {expected}" for kind, expected in EXPECTED.items())
    lines.extend(
        [
            "",
            "## Frozen pipeline",
            "",
            "The dev split reuses the paper seed and leak-seed window from threshold setting. "
            "Both held-out splits run the existing matcher, confidence scorer, answer-key matcher "
            "and claim check with the same constants. The evaluation uses neither held-out split for tuning.",
            "",
        ]
    )
    for module, constants in results["thresholds"].items():
        lines.append(f"- **{module}** — " + ", ".join(f"`{key}={value}`" for key, value in constants.items()))
    lines.extend(
        [
            "",
            "## Limits",
            "",
            "- These are synthetic leaks from one bank and profile. Test A changes the generated papers "
            "while keeping the bank fixed. Test B reuses the dev papers. The rates describe the simulated "
            "mix of leak types and depend on its sampling and corruption rules.",
            f"- Paraphrases affect up to {settings['max_edit_percent']}% of source questions and extra "
            f"decoys add up to {settings['max_decoy_percent']}% of the original leak size. "
            "The benign near-miss and answer-key scenarios model OCR and wrong letters, respectively. "
            "The adversarial near-miss scenario changes a fact number on each source question.",
            "- Outside-shortlist cases use bank items absent from every committed paper. Answer-key cases "
            "use standard question order. Framing measures the final centre claim check.",
            "- Wilson intervals describe binomial sampling uncertainty. Shared papers and questions can "
            "correlate outcomes, so the intervals are descriptive and do not establish "
            "real-world error bounds.",
        ]
    )
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_charts(results: dict, out: Path) -> None:
    """Render both SVG figures with deterministic IDs and no timestamp."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch
    from matplotlib.ticker import PercentFormatter

    colours = ("#0aac23", "#93d99c", "#9e9e9e", "#dc3c3d")
    labels = ("Correct", "Partial", "Abstained (unresolved)", "False accusation")
    splits = results["splits"]
    tests = [splits[key] for key in ("test_a", "test_b")]
    kinds = list(EXPECTED)

    def style_axis(ax) -> None:
        ax.xaxis.set_major_formatter(PercentFormatter(1))
        ax.set_axisbelow(True)
        ax.grid(axis="x", color="#e7e7e7", linewidth=0.6)
        ax.tick_params(axis="both", length=0)
        for name, spine in ax.spines.items():
            spine.set_visible(name == "bottom")
        ax.spines["bottom"].set_color("#c2c2c2")

    with matplotlib.rc_context(
        {
            "svg.hashsalt": "ghostpaper-evaluation",
            "svg.fonttype": "none",
            "font.size": 10,
            "text.color": "#0b0b0b",
            "xtick.color": "#0b0b0b",
            "ytick.color": "#0b0b0b",
        }
    ):
        fig, axes = plt.subplots(1, 2, sharey=True, figsize=(10, 6.5))
        rows = range(len(kinds))
        for ax, split in zip(axes, tests, strict=True):
            counts = [split["by_kind"][kind] for kind in kinds]
            left = [0.0] * len(kinds)
            for outcome, colour in zip(OUTCOMES, colours, strict=True):
                widths = [row[outcome] / row["n"] if row["n"] else 0 for row in counts]
                ax.barh(rows, widths, left=left, color=colour, edgecolor="white", linewidth=1.5)
                if outcome == "false_accusation":
                    for y, x, width, row in zip(rows, left, widths, counts, strict=True):
                        if width:
                            # Put labels for narrow segments above the bar to preserve legibility.
                            ax.text(
                                x + width / 2 if width >= 0.12 else x + width,
                                y if width >= 0.12 else y - 0.32,
                                f"{row[outcome]}/{row['n']}",
                                ha="center" if width >= 0.12 else "right",
                                va="center" if width >= 0.12 else "bottom",
                            )
                left = [x + width for x, width in zip(left, widths, strict=True)]
            ax.set_title(split["label"])
            ax.set_xlim(0, 1)
            ax.set_xticks([0, 0.25, 0.5, 0.75, 1])
            style_axis(ax)
        axes[0].set_yticks(
            rows, [f"{kind.replace('_', ' ')} (n={tests[0]['by_kind'][kind]['n']})" for kind in kinds]
        )
        axes[0].set_ylim(len(kinds) - 0.4, -0.65)
        fig.suptitle("Attribution outcome by leak type, held-out splits")
        fig.legend(
            handles=[Patch(color=colour, label=label) for colour, label in zip(colours, labels, strict=True)],
            loc="upper center",
            bbox_to_anchor=(0.5, 0.93),
            ncols=4,
            frameon=False,
        )
        totals = [split["overall"]["n"] for split in tests]
        fig.text(
            0.5,
            0.025,
            f"Test A: {totals[0]} leaks · Test B: {totals[1]} leaks · Synthetic leaks",
            ha="center",
        )
        fig.tight_layout(rect=(0, 0.06, 1, 0.86))
        fig.savefig(out / "outcomes.svg", metadata={"Date": None, "Creator": None})
        plt.close(fig)

        fig, ax = plt.subplots(figsize=(10, 4.5))
        fig.suptitle("Overall false accusations and abstentions by split")
        for index, split in enumerate([*tests, splits["dev"]]):
            overall = split["overall"]
            n = overall["n"]
            for offset, key, colour in (
                (-0.19, "false_accusation", colours[3]),
                (0.19, "total_abstentions", colours[2]),
            ):
                y = index + offset
                k = overall[key]
                rate = k / n if n else 0
                low, high = wilson(k, n)
                ax.barh(y, rate, height=0.29, color=colour)
                ax.errorbar(
                    rate,
                    y,
                    xerr=[[max(0, rate - low)], [max(0, high - rate)]],
                    fmt="o",
                    color="#0b0b0b",
                    markersize=3,
                    capsize=3,
                    linewidth=1,
                )
                ax.annotate(
                    f"{k} / {n}",
                    (high, y),
                    xytext=(6, 0),
                    textcoords="offset points",
                    va="center",
                    annotation_clip=False,
                )
        ax.set_yticks(range(3), [split["label"] for split in [*tests, splits["dev"]]])
        ax.invert_yaxis()
        ax.set_xlim(0, 1)
        ax.set_xticks([0, 0.25, 0.5, 0.75, 1])
        style_axis(ax)
        fig.legend(
            handles=[
                Patch(color=colours[3], label="False accusations"),
                Patch(color=colours[2], label="All abstentions"),
            ],
            loc="upper center",
            bbox_to_anchor=(0.5, 0.90),
            ncols=2,
            frameon=False,
        )
        fig.text(0.5, 0.04, "Wilson 95% intervals · Synthetic leaks", ha="center")
        fig.tight_layout(rect=(0, 0.08, 0.94, 0.80))
        fig.savefig(out / "false_accusations.svg", metadata={"Date": None, "Creator": None})
        plt.close(fig)


def run(
    per_kind: int,
    n_papers: int | None = None,
    *,
    profile_path: Path | None = None,
    questions: Path | None = None,
) -> dict:
    """Run both held-out splits and the development reference."""
    profile = load_profile(profile_path)
    main_count = profile.centres.count if n_papers is None else n_papers
    bank = load_questions(questions, profile) if questions is not None else make_bank(BANK_SEED, profile)
    results = {
        "settings": {
            "profile": profile.exam.id,
            **({"questions": str(questions)} if questions is not None else {"bank_seed": BANK_SEED}),
            "main_papers": main_count,
            "per_kind": per_kind,
            "overlap_cap": profile.paper.max_pairwise_overlap,
            "max_edit_percent": MAX_EDIT_PERCENT,
            "max_decoy_percent": MAX_DECOY_PERCENT,
        },
        "thresholds": THRESHOLDS,
        "splits": {},
    }
    for paper_seed in dict.fromkeys(split[1] for split in SPLITS.values()):
        papers = Generator(
            bank, seed=paper_seed, config=GenConfig(n_papers=main_count), profile=profile
        ).build()
        results["settings"]["contingency_papers"] = len(papers) - main_count
        assignments = [
            {"centre_id": centre_id(index), "paper_id": paper["paper_id"], "version": 1}
            for index, paper in enumerate(paper for paper in papers if paper["kind"] == "main")
        ]
        # Public deterministic salts are only for this synthetic commitment.
        commitment = commit(
            assignments, papers, salts=[index.to_bytes(32, "big") for index in range(len(papers))]
        )
        matcher = matching.LeakMatcher(bank, papers)
        for split, (label, seed, start, stop) in SPLITS.items():
            if seed != paper_seed:
                continue
            data = evaluate(
                _leaks(bank, papers, start, stop, per_kind, profile.paper.max_pairwise_overlap),
                matcher,
                bank,
                papers,
                commitment,
            )
            overall = data["overall"]
            results["splits"][split] = {
                "label": label,
                "paper_seed": seed,
                "leak_seed_range": [start, stop],
                "used_leak_seed_range": [start, min(stop, start + per_kind - 1)],
                "false_accusation_wilson_95": wilson(overall["false_accusation"], overall["n"]),
                "abstention_wilson_95": wilson(overall["total_abstentions"], overall["n"]),
                **data,
            }
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("docs/evaluation"))
    parser.add_argument("--per-kind", type=int, default=DEFAULT_PER_KIND)
    parser.add_argument("--papers", type=int, help="Override the profile's main-paper count (minimum 3)")
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--questions", type=Path)
    args = parser.parse_args()
    if args.per_kind < 1:
        parser.error("--per-kind must be positive")
    if args.papers is not None and args.papers < 3:
        parser.error("--papers must be at least 3")
    results = run(args.per_kind, args.papers, profile_path=args.profile, questions=args.questions)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "results.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    write_report(results, args.out)
    write_charts(results, args.out)


if __name__ == "__main__":
    main()
