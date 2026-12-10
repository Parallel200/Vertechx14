# Leak matching

The matcher compares leaked questions with the question bank and ranks the supplied committed papers.

```sh
uv run python -m ghostpaper.attribution leak.txt --papers papers.json --bank-seed 0
```

Use the bank seed that generated the papers. The JSON file contains the generator's paper
records described in [Data formats](formats.md). A leak file takes one question per line or
numbered items that can wrap across lines. Multiple-choice option lines are skipped. Python
callers can also pass a list of question strings to `LeakMatcher.match_leak`.

| Verdict | Rule |
| --- | --- |
| Confirmed | Exactly one bank question matches after normalising case, Unicode, punctuation, numbering and whitespace. |
| Rephrased | The strongest candidate with the same fact numbers has cosine similarity ≥ 0.55. Fact order can change and repeats must agree. |
| Ambiguous | Several bank questions match exactly, or the top two with identical facts both score ≥ 0.55 and differ by at most 0.02. |
| Near-miss | The closest bank question scores ≥ 0.75 and has different fact numbers. The verdict reports that question's ID, even when all fact numbers changed. |
| Doubtful | Similarity ≥ 0.35 with some shared facts or an inconclusive same-facts candidate. Weak wording at the style floor can also be doubtful when the bank contains the same facts. |
| Fabricated | Similarity is ≥ 0.30 and < 0.75, no bank question has the same fact numbers, and the evidence for a doubtful match is insufficient. |
| Unmatched | The strongest similarity is below 0.30. |

Similarity uses character TF-IDF over the bank. A verdict includes its similarity,
numeric overlap (multiset intersection divided by multiset union), and up to three wording
candidates. Numbers are key facts in these template texts. Generated item labels, numeric
topic labels and unit exponents are ignored for fact comparison. A heavy paraphrase may be
doubtful or unmatched. A fabricated verdict describes a pattern in the supplied bank and
text, and by itself cannot establish how the leak was produced.

Each paper scores one point per distinct confirmed or rephrased question it contains.
Ranking breaks ties by paper ID. The report marks a leak mixed when the best paper covers
less than 80% of distinct matched questions and the runner-up contains at least two matches
missing from the best paper. `LeakMatcher.explain_top_papers(report)` gives the matched leak
positions for each of the top three papers.
