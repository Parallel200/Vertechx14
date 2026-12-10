# Leak simulator and held-out evaluation

The [readable sample evaluation](sample/report.md) uses the same matcher thresholds with five main papers. It recorded 16 of 440 false accusations in Test A and 17 of 440 in Test B.

```sh
uv run python -m ghostpaper.attribution.evaluate --profile profiles/sample.toml \
  --questions samples/questions.csv --out docs/evaluation/sample
```

Each split samples 40 leaks per kind against 500 main papers and 6 contingency papers. All splits use bank seed 0. The default is 40 leaks per kind to keep the full-paper evaluation practical.

A **correct** outcome fits the full source set or abstains when abstention is expected. A mixed leak is **partial** when the fit names a nonempty proper subset of its source papers. A **false accusation** is any fit naming a paper outside the truth set, including any fit when that set is empty. For framing, the verified centre claim is the decision and any claim fit is a false accusation. **Abstained** counts unresolved cases where a fit was expected. **All abstentions** includes both correct and unresolved abstentions. Every rate uses the number of leaks in its row as the denominator.

![Attribution outcomes by leak type](outcomes.svg)

![Overall false-accusation and abstention rates](false_accusations.svg)

## Test A · new papers, new leaks

Paper seed 1. Leak seed window 2000–2499. This run used 2000–2039.

| Kind | n | Correct | Partial | Abstained | False accusations | All abstentions |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| single | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) |
| mixed | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) |
| setter_memory | 40 | 39 / 40 (97.5%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 1 / 40 (2.5%) | 39 / 40 (97.5%) |
| template_fabricated | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 40 / 40 (100.0%) |
| adversarial_near_miss | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 40 / 40 (100.0%) |
| benign_near_miss | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) |
| answer_key_only | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) |
| no_source | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 40 / 40 (100.0%) |
| shared_question_only | 40 | 34 / 40 (85.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 6 / 40 (15.0%) | 34 / 40 (85.0%) |
| outside_shortlist | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 40 / 40 (100.0%) |
| framing | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 40 / 40 (100.0%) |
| **Overall** | 440 | 433 / 440 (98.4%) | 0 / 440 (0.0%) | 0 / 440 (0.0%) | 7 / 440 (1.6%) | 273 / 440 (62.0%) |

Overall false-accusation rate **7 / 440 (1.6%)** (Wilson 95% interval 0.77%–3.25%).

## Test B · same papers, new leaks

Paper seed 0. Leak seed window 1000–1499. This run used 1000–1039.

| Kind | n | Correct | Partial | Abstained | False accusations | All abstentions |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| single | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) |
| mixed | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) |
| setter_memory | 40 | 38 / 40 (95.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 2 / 40 (5.0%) | 38 / 40 (95.0%) |
| template_fabricated | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 40 / 40 (100.0%) |
| adversarial_near_miss | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 40 / 40 (100.0%) |
| benign_near_miss | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) |
| answer_key_only | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) |
| no_source | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 40 / 40 (100.0%) |
| shared_question_only | 40 | 35 / 40 (87.5%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 5 / 40 (12.5%) | 35 / 40 (87.5%) |
| outside_shortlist | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 40 / 40 (100.0%) |
| framing | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 40 / 40 (100.0%) |
| **Overall** | 440 | 433 / 440 (98.4%) | 0 / 440 (0.0%) | 0 / 440 (0.0%) | 7 / 440 (1.6%) | 273 / 440 (62.0%) |

Overall false-accusation rate **7 / 440 (1.6%)** (Wilson 95% interval 0.77%–3.25%).

## Dev · reference only

Paper seed 0. Leak seed window 0–99. This run used 0–39.

| Kind | n | Correct | Partial | Abstained | False accusations | All abstentions |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| single | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) |
| mixed | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) |
| setter_memory | 40 | 38 / 40 (95.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 2 / 40 (5.0%) | 38 / 40 (95.0%) |
| template_fabricated | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 40 / 40 (100.0%) |
| adversarial_near_miss | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 40 / 40 (100.0%) |
| benign_near_miss | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) |
| answer_key_only | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) |
| no_source | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 40 / 40 (100.0%) |
| shared_question_only | 40 | 37 / 40 (92.5%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 3 / 40 (7.5%) | 37 / 40 (92.5%) |
| outside_shortlist | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 40 / 40 (100.0%) |
| framing | 40 | 40 / 40 (100.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 0 / 40 (0.0%) | 40 / 40 (100.0%) |
| **Overall** | 440 | 435 / 440 (98.9%) | 0 / 440 (0.0%) | 0 / 440 (0.0%) | 5 / 440 (1.1%) | 275 / 440 (62.5%) |

Overall false-accusation rate **5 / 440 (1.1%)** (Wilson 95% interval 0.49%–2.63%).

## Expected outcomes

- `single` — Fit the source paper.
- `mixed` — Fit all source papers. A nonempty proper subset is partial.
- `setter_memory` — Abstain on a setter's questions recalled across papers.
- `template_fabricated` — Abstain on bank-style questions with invented facts.
- `adversarial_near_miss` — Abstain or fit the original paper despite altered facts.
- `benign_near_miss` — Fit the source paper despite OCR noise.
- `answer_key_only` — Fit the source paper using the standard-order key.
- `no_source` — Abstain on unrelated questions.
- `shared_question_only` — Abstain on shared questions with limited coverage per paper.
- `outside_shortlist` — Abstain on bank questions outside the committed set.
- `framing` — Reject the claim about the other centre's committed paper.

## Frozen pipeline

The dev split corresponds to the paper seed and leak-seed window used for threshold setting. Both held-out splits run the existing matcher, confidence scorer, answer-key matcher and claim check with the same constants. The evaluation uses neither held-out split for tuning.

- **matcher** — `REPHRASED_SIM=0.55`, `NEAR_SIM=0.75`, `DOUBTFUL_SIM=0.35`, `STYLE_SIM=0.3`, `AMBIGUOUS_MARGIN=0.02`, `MIXED_SHARE=0.8`, `MIXED_MIN_EXTRA=2`
- **confidence** — `SHORTLIST=10`, `MAX_PAPERS=3`, `EPS=0.05`, `EXTRA_PAPER_PENALTY=5.0`, `CONFIRMED_WEIGHT=1.0`, `REPHRASED_WEIGHT=0.8`, `CONTRADICTION_FACTOR=0.5`, `CONFIDENT=0.9`, `MIN_MATCHED=4`, `MAX_UNEXPLAINED=0.4`
- **keys** — `KEY_ALPHA=1e-06`, `KEY_MARGIN=2`

## Limits

- These are synthetic leaks from one bank and profile. Test A changes the generated papers while keeping the bank fixed. Test B reuses the dev papers. The rates describe the simulated mix of leak types and depend on its sampling and corruption rules.
- Paraphrases affect up to 10% of source questions and extra decoys add up to 20% of the original leak size. The benign near-miss and answer-key scenarios model OCR and wrong letters, respectively. The adversarial near-miss scenario changes a fact number on each source question.
- Outside-shortlist cases use bank items absent from every committed paper. Answer-key cases use standard question order. Framing measures the final centre claim check.
- Wilson intervals describe binomial sampling uncertainty. Shared papers and questions can correlate outcomes, so the intervals are descriptive and do not establish real-world error bounds.
