# Leak matching

The matcher compares leaked questions with the question bank and ranks the supplied committed papers.

```sh
uv run python -m ghostpaper.attribution leak.txt --papers papers.json --bank-seed 0
```

Use the bank seed that generated the papers. The JSON file contains the generator's paper
records described in [Data formats](formats.md). A leak file takes one question per line or
numbered items that can wrap across lines. The matcher retains labelled multiple-choice options for fact checking. Python callers
can also pass a list of question strings to `LeakMatcher.match_leak`.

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

## Confidence model

The CLI prints the attribution result before the coverage ranking and per-question
verdicts. In Python, use `attribute(report)` or `attribute_leak(matcher, leak)`. The
result includes the best combination, its posterior, any abstention reasons, and up
to three alternatives with their posteriors.

The model scores every combination of one to three papers among the top
`SHORTLIST = 10` by coverage. For a combination S, let U be the union of its
question IDs and B be the bank size. The log score is

```text
sum over matched questions q:
    weight(q) * log((1 - EPS) * indicator(q in U) / |U| + EPS / B)
minus EXTRA_PAPER_PENALTY * (|S| - 1)
```

`EPS = 0.05` represents uniform noise from the bank. The base prior is uniform
over combinations, with `EXTRA_PAPER_PENALTY = 5.0` log units per additional paper.
Confirmed and rephrased questions have weights of 1.0 and 0.8, respectively. A
key-fact contradiction halves the weight. Repeated references to a bank question
contribute only its strongest weight to the likelihood. A log-sum-exp softmax
normalizes scores across the tested combinations. The best combination's posterior
is the reported confidence, conditional on the shortlist and model.

The result says **no reliable match** if any of these rules apply.

- **Close** when confidence is below `CONFIDENT = 0.9`.
- **Weak** when the combination explains fewer than `MIN_MATCHED = 4` distinct bank questions.
- **Unexplained** when the share of leak positions left unexplained exceeds
  `MAX_UNEXPLAINED = 0.4`. This counts every position without a confirmed or rephrased
  match in the combination, including unmatched lines.

## Key-fact check

The matcher checks the original text of confirmed and rephrased questions for
changed units, flipped signs, unexpected comparators, and altered option values.
It recognizes decimal values, signs such as `-` and `minus`, and comparators such
as `>=` and `at least`. It compares labelled options by value as a set so that
reordering them is allowed. The per-question report and CLI list any contradictions,
and the confidence model downweights the affected matches.

## Claim check against the commitment

Use `check_claim(result_or_report, centre_id, commitment_public, proof_bundle)`
with the published root and tree size. The bundle contains the label, paper,
assignment version, salt, leaf index, and Merkle proof. The salt and proof hashes
are hex strings. For tests or a demo, `make_claim_bundle(commitment, centre_id,
papers_by_id)` builds a bundle from the private commitment.

A valid proof must bind the claimed label to the fitted paper under the published
root. Results from the matcher also check the hash of the fitted paper against the
proved paper. A failed proof, abstention, mixed fit, or fit for another paper yields
**no reliable match** for a claim about one centre's assignment.

## Answer-key matching

Use `--key` for numbered answer letters such as `12-C`, `12 C`, `Q12: c`, or
`12) C`. Every supplied paper is tested in its standard question and option order.
When supplied, candidate keys are also tested in displayed order. Pass exported
[answer-key records](formats.md#answer-key) to `match_key_leak`, or derive them with
`candidate_keys_from_hub_db` using the hub's read-only SQLite shuffle records. The
hub uses true randomness for those shuffles, so matching a displayed key requires
the recorded shuffle or its exported key.

```sh
uv run python -m ghostpaper.attribution answers.txt --papers papers.json --key \
  --hub-db centre.sqlite:P0217:1
```

Repeat `--hub-db PATH:PAPER_ID:VERSION` for additional hubs. The CLI checks the
question IDs in each shuffle against the named paper. For each key, the score is
the number of matching letters out of all supplied positions. Positions outside a
key's length count as misses. The chance probability is the exact binomial tail
for a per-position match probability of 0.25, multiplied by the number of tested
keys and capped at 1. A fit requires a corrected probability below
`KEY_ALPHA = 1e-6` and at least `KEY_MARGIN = 2` more matching positions than
the runner-up. A tie yields **no reliable match**.

## Output wording

A fit identifies the evidence it matches, for example **fits committed paper
P0217**. A verified claim can name the centre assigned that paper, and a shuffled
answer-key fit can identify the candidate copy. These statements describe paper or
copy compatibility. They do not attribute the disclosure to a centre or person.

See the [held-out leak evaluation](evaluation/report.md) for measured attribution outcomes.
