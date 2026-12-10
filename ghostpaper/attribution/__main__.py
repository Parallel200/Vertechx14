"""Report which committed papers fit a leak file."""

import argparse
import json
import sqlite3
from pathlib import Path

from ghostpaper.bank import make_bank

from .confidence import attribute
from .keys import candidate_keys_from_hub_db, match_key_leak
from .matcher import LeakMatcher


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("leak_file", type=Path, metavar="LEAK_FILE")
    parser.add_argument("--papers", type=Path, required=True, metavar="PAPERS_JSON")
    parser.add_argument("--bank-seed", type=int, default=0)
    parser.add_argument("--key", action="store_true", help="match a numbered answer-key leak")
    parser.add_argument("--hub-db", action="append", default=[], metavar="PATH:PAPER_ID:VERSION")
    args = parser.parse_args(argv)
    if args.hub_db and not args.key:
        parser.error("--hub-db requires --key")
    try:
        leak = args.leak_file.read_text(encoding="utf-8")
        papers = json.loads(args.papers.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        parser.error(str(error))

    bank = make_bank(args.bank_seed)
    if args.key:
        papers_by_id = {paper["paper_id"]: paper for paper in papers}
        candidate_keys = []
        try:
            for spec in args.hub_db:
                path, paper_id, version = spec.rsplit(":", 2)
                expected = sorted(papers_by_id[paper_id]["qids"])
                for key in candidate_keys_from_hub_db(path, bank, paper_id, int(version)):
                    if sorted(key["qids"]) != expected:
                        raise ValueError(f"Shuffle in {path} does not match paper {paper_id}")
                    candidate_keys.append(key)
            result = match_key_leak(leak, bank, papers, candidate_keys)
        except (OSError, KeyError, ValueError, sqlite3.Error) as error:
            parser.error(str(error))
        print(result.wording)
        return 0

    report = LeakMatcher(bank, papers).match_leak(leak)
    print(attribute(report).wording)
    print("Paper ranking")
    for paper_id, count in report.ranking[:5]:
        print(f"{paper_id}  {count}")
    print("Questions")
    for question in report.verdicts:
        print(f"{question.position}  {question.verdict}  {question.qid or '-'}  {question.similarity:.3f}")
        for contradiction in question.contradictions:
            print(f"   {contradiction}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
