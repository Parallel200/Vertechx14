# Data formats

Shared formats every component uses. Filled in by #2; change only via PR.

Counts come from `profiles/vertechx14.toml`.

## Question id

A stable string in the form `T{topic:02d}-Q{k:04d}`, with zero-based topic
and within-topic item indices.

```json
"T00-Q0000"
```

## Question record

Each UTF-8 JSON Lines record contains one question. The integer fields
`topic` and `setter` are zero-based. The number `b` is the Rasch (1PL)
difficulty in logits rounded to four decimal places. The `options` array has
four strings and `answer` is the zero-based index of the correct option.
`facts` contains key facts from `text`. The boolean `reserve` flags items
held for contingency papers.

```json
{"qid":"T00-Q0000","topic":0,"setter":12,"b":-0.3412,"text":"[Physics] Calculate the mass of a sample given 18 kg and 5 kg (item 0).","options":["23 kg","31 kg","19 kg","46 kg"],"answer":0,"facts":["18 kg","5 kg"],"reserve":false}
```

## Paper

A paper has a string `paper_id`, a `kind` of `main` or `contingency`,
and a `qids` array of 90 question IDs in ascending topic order, with
nine questions per topic.

```json
{
  "paper_id": "P0001",
  "kind": "main",
  "qids": [
    "T00-Q0000", "T00-Q0001", "T00-Q0002", "T00-Q0003", "T00-Q0004", "T00-Q0005", "T00-Q0006", "T00-Q0007", "T00-Q0008",
    "T01-Q0000", "T01-Q0001", "T01-Q0002", "T01-Q0003", "T01-Q0004", "T01-Q0005", "T01-Q0006", "T01-Q0007", "T01-Q0008",
    "T02-Q0000", "T02-Q0001", "T02-Q0002", "T02-Q0003", "T02-Q0004", "T02-Q0005", "T02-Q0006", "T02-Q0007", "T02-Q0008",
    "T03-Q0000", "T03-Q0001", "T03-Q0002", "T03-Q0003", "T03-Q0004", "T03-Q0005", "T03-Q0006", "T03-Q0007", "T03-Q0008",
    "T04-Q0000", "T04-Q0001", "T04-Q0002", "T04-Q0003", "T04-Q0004", "T04-Q0005", "T04-Q0006", "T04-Q0007", "T04-Q0008",
    "T05-Q0000", "T05-Q0001", "T05-Q0002", "T05-Q0003", "T05-Q0004", "T05-Q0005", "T05-Q0006", "T05-Q0007", "T05-Q0008",
    "T06-Q0000", "T06-Q0001", "T06-Q0002", "T06-Q0003", "T06-Q0004", "T06-Q0005", "T06-Q0006", "T06-Q0007", "T06-Q0008",
    "T07-Q0000", "T07-Q0001", "T07-Q0002", "T07-Q0003", "T07-Q0004", "T07-Q0005", "T07-Q0006", "T07-Q0007", "T07-Q0008",
    "T08-Q0000", "T08-Q0001", "T08-Q0002", "T08-Q0003", "T08-Q0004", "T08-Q0005", "T08-Q0006", "T08-Q0007", "T08-Q0008",
    "T09-Q0000", "T09-Q0001", "T09-Q0002", "T09-Q0003", "T09-Q0004", "T09-Q0005", "T09-Q0006", "T09-Q0007", "T09-Q0008"
  ]
}
```

## Assignment

An assignment maps a string `centre_id` to a string `paper_id`. The
integer `version` starts at 1 for each centre and increases by one on every
reassignment, including after a leak.

```json
{"centre_id":"C001","paper_id":"P0001","version":1}
```

## Answer key

Each candidate's shuffled copy has an answer key tied to its `paper_id`
and assignment `version`. The `candidate_id` identifies the copy.
The `qids` array gives the displayed question order. Each entry in
`option_permutations` lists the four original option indices in displayed
A–D order. The corresponding entry in `answers` is the displayed letter
whose original index equals the bank record's `answer`. All three arrays
have one entry per paper question.

The example shows the first question of a shuffled copy.

```json
{
  "candidate_id": "C001-001",
  "paper_id": "P0001",
  "version": 1,
  "qids": ["T00-Q0000"],
  "option_permutations": [[2, 0, 3, 1]],
  "answers": ["B"]
}
```

## Assignment commitment

Publish the Merkle root and tree size before exam day. Each centre
assignment contributes one leaf in ascending `centre_id` order.
Contingency papers follow in ascending `paper_id` order, with labels
`contingency-{paper_id}` and version 1.

Each entry contains these fields in order.

| Field | Encoding |
| --- | --- |
| Label length | Unsigned 2-byte big-endian count of UTF-8 bytes |
| Label | UTF-8 centre ID or contingency label |
| Paper hash | 32-byte SHA-256 digest of the entire paper as canonical JSON |
| Assignment version | Unsigned 4-byte big-endian integer |
| Salt | 32 random bytes, generated separately for each leaf |

Canonical JSON uses sorted keys, compact separators, and UTF-8 encoding
with non-ASCII characters preserved. For example, the assignment for
`C001` at version 1 begins with the hex bytes `0004 43303031`,
followed by the paper hash, `00000001`, and the salt.

Leaves use `SHA-256(0x00 || entry)` and internal nodes use
`SHA-256(0x01 || left_hash || right_hash)`. The distinct prefixes
separate the two hash domains. Following
[RFC 9162 §2.1](https://www.rfc-editor.org/rfc/rfc9162.html#section-2.1),
the empty tree hashes the empty byte string, a one-entry tree uses its
leaf hash, and a larger tree splits at the largest power of two strictly
smaller than its size. Inclusion proofs list sibling hashes from the
leaf towards the root, and leaf indices start at zero. Verify proofs
against both the root and the size from the published record.

The public JSON contains the hex root and integer size. For example, the
empty tree has this public record.

```json
{"root":"e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855","size":0}
```

The private JSON also stores `labels` and a parallel `leaves` array.
Each leaf record contains `paper_id`, hex `paper_hash`, integer `version`,
and hex `salt`. Keep this file private. The secret salts prevent someone
from brute-forcing which centre got which paper from the public root.
