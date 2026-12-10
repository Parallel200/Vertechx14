"""Report which committed papers fit a leak file."""

import argparse
import json
from pathlib import Path

from ghostpaper.bank import make_bank

from .matcher import LeakMatcher


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("leak_file", type=Path, metavar="LEAK_FILE")
    parser.add_argument("--papers", type=Path, required=True, metavar="PAPERS_JSON")
    parser.add_argument("--bank-seed", type=int, default=0)
    args = parser.parse_args(argv)
    try:
        leak = args.leak_file.read_text(encoding="utf-8")
        papers = json.loads(args.papers.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        parser.error(str(error))

    report = LeakMatcher(make_bank(args.bank_seed), papers).match_leak(leak)
    print(report.summary)
    print("Paper ranking")
    for paper_id, count in report.ranking[:5]:
        print(f"{paper_id}  {count}")
    print("Questions")
    for question in report.verdicts:
        print(f"{question.position}  {question.verdict}  {question.qid or '-'}  {question.similarity:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
