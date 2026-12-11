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

## Sealed exam paper

The bytes the board seals for a centre are UTF-8 JSON with the question text
and options in stored order. They never contain answers.
`ghostpaper.exam_paper.encode_paper` builds them. The example shortens the
question list.

```json
{"paper_id":"P0042","version":1,"questions":[{"qid":"T00-Q0000","text":"...","options":["23 kg","31 kg","19 kg","46 kg"]}]}
```

## Hub link

The terminal connects to the hub using TLS 1.3 and verifies the name
`hub.ghostpaper` against a certificate signed by the board CA. TLS protects
exam papers, candidate IDs and submitted sheets from reading or tampering
in transit. The terminal trusts any hub with a board-signed certificate
for `hub.ghostpaper`.

## Final sheet

One JSON object per candidate, signed once by the terminal with Ed25519. The
hub stores, hashes and exports exactly the bytes that were signed. `answers`
has one entry per paper question. Each value is the original option letter
(`A` is index 0 in the bank record), or `null` if unanswered, so a sheet does
not depend on the candidate's shuffle.

```json
{"exam":"VTX14","slot":1,"centre":42,"candidate_id":"C042-001","paper_id":"P0042","version":1,"answers":{"T00-Q0000":"B"}}
```

## Close record

108 bytes, big-endian. The hub's Ed25519 key signs the context string
`b"ghostpaper/close-record/v1\x00"` followed by the first 44 bytes. The
context binds the signature to the close record message type and format version.

| Offset | Size | Field |
| --- | --- | --- |
| 0 | 3 | Exam tag: first 3 bytes of SHA-256 of the exam id |
| 3 | 1 | Slot |
| 4 | 2 | Centre number |
| 6 | 2 | Number of final sheets |
| 8 | 32 | Merkle root over the final sheets |
| 40 | 4 | Close time, Unix seconds |
| 44 | 64 | Ed25519 signature |

The tree follows the same RFC 9162 rules as the assignment commitment. It has
one entry per final sheet, in ascending `candidate_id` order:

| Offset | Size | Field |
| --- | --- | --- |
| 0 | 3 | Exam tag |
| 3 | 1 | Slot |
| 4 | 2 | Centre number |
| 6 | 32 | SHA-256 of the signed sheet bytes |
| 38 | Rest | `candidate_id` in UTF-8 |

To check an upload against the record:

1. `verify_record(record, hub_public_key)` checks the length and signature and
   returns the fields. Compare its exam tag, slot and centre with the expected
   ones, and its count with the number of uploaded sheets.
2. Build one entry per sheet with
   `sheet_leaf(exam, slot, centre, candidate_id, sheet)`, using the decoded
   sheet bytes exactly as uploaded.
3. `ghostpaper.integrity.merkle_root(entries)` must equal the record's root.

`verify_record` and `sheet_leaf` are in `ghostpaper.integrity.close_record`.
Each sheet's own signature verifies with the candidate's registered terminal
key.

## PIN attempts

A hub counts wrong PIN attempts in a local database, so a restart does not
reset them. The third wrong attempt in a row starts a wait of 5 seconds, which
doubles up to 60 seconds. Attempts made during the wait are refused without
checking the PINs and do not extend it. Correct PINs reset the count. The hub's
private log gets one `pin_attempt` event per attempt with `centre`, `result`
(`accepted`, `wrong` or `refused`), `failures` and `retry_after_seconds` where
they apply, and never a PIN.

## Answer upload

The hub exports the close record and all sheets in leaf order. The close record,
sheet and sheet signature are base64.

```json
{"close_record":"...","sheets":[{"candidate_id":"C042-001","sheet":"...","signature":"..."}]}
```

The board's `POST /uploads` accepts this object. The board decodes the record,
looks up the hub key registered to its centre, verifies the signature, and
checks the exam tag and slot. It then validates the sheets, checks candidate
IDs for duplicates, and checks the centre. It verifies each signature over the
exact decoded sheet bytes. A file-checked sheet uses the candidate's registered
Ed25519 key. A boot-checked sheet carries a `boot` object in its entry.

```json
{"terminal_id":"...","nonce":"...","quote":"...","signature":"...","signing_key":"..."}
```

All five values are hex. The terminal ID is the first 16 hex digits of the
SHA-256 hash of the TPM key's DER bytes. The nonce and Ed25519 public signing
key are 32 bytes each. The quote is the raw TPM `TPMS_ATTEST` value and its
signature is DER ECDSA. The board uses the TPM key registered for the candidate
to verify the quote. It checks that the quote binds the nonce and signing key
to the approved PCR digest on that PC, then verifies the sheet signature with
that signing key. The hub checks nonce freshness when the terminal fetches the
paper. The board has no challenge state and cannot check freshness. The hub
keeps the proof for the key that signed the stored sheet, even if the PC boots
again. File-checked and boot-checked sheets may share an upload, and each must
pass its own check. A seat with a registered TPM key must carry boot evidence: its file-check key
alone is not accepted.

The board then checks the count and compares the
recomputed Merkle root. The response has `accepted`, `reason`, `centre_id`,
`count` and `root`, with status 200 for accepted uploads and 422 for validation failures.
The first accepted close record wins for each exam, slot and centre.
An identical close record may be uploaded again with its matching sheets.
Uploads larger than 8 MiB receive status 413.
After 20 rejected uploads in a minute, a client receives status 429 with a
`Retry-After` header until the minute ends. Accepted uploads are not counted.

## Key registry

At startup, the board reads the JSON file at `GHOSTPAPER_KEYS`, defaulting
to `data/keys.json`, if present. Both maps store base64-encoded raw 32-byte
Ed25519 public keys.

```json
{"hubs":{"C042":"..."},"terminals":{"C042-001":"..."}}
```

Hub labels use `C` followed by the centre number (1–65535), padded to at
least three digits. Terminal keys use candidate IDs. With an empty `terminals`
map and without boot configuration, the board rejects every upload.

```sh
python -m ghostpaper.board.keys --registry PATH hub CENTRE_LABEL KEYFILE
python -m ghostpaper.board.keys --registry PATH terminal CANDIDATE KEYFILE
```

`KEYFILE` contains the raw 32-byte public key.

## Audit event

When a log is configured, each upload check appends one canonical JSON
object followed by a newline and syncs it to disk. An event has the
following fields.

| Field | Value |
| --- | --- |
| `time` | UTC timestamp in ISO 8601 |
| `event` | `upload_check` |
| `accepted` | Boolean decision |
| `reason` | Human-readable reason |
| `centre_id` | Centre label from the parsed record, or null |
| `count` | Candidate count from the parsed record, or null |
| `root` | Hex Merkle root from the parsed record, or null |
| `record_sha256` | Hex SHA-256 digest of the submitted record bytes, or null if unavailable |

## Transparency log

The transparency log stores one canonical JSON object per line with fields `seq`,
`time`, `type`, and `data`. Sequence numbers start at zero, `time` is a UTC ISO
8601 timestamp, and `data` is a JSON object. Event types are `package_sealed`,
`assignment_root`, `device_key_registered`, `package_received`, `shares_published`,
`r_accepted`, `unlock`, `attestation_result`, `contingency_release`,
`answers_committed`, `upload_accepted`, and `upload_rejected`.

| Event | Data fields |
|---|---|
| `package_sealed` | `exam`, `slot`, `centre`, `version`, `package_hash` |
| `assignment_root` | `root`, `size` |
| `shares_published` | `exam`, `slot`, `trustees`, `time_services`, `message_sha256` |
| `contingency_release` | `exam`, `slot`, `trustees`, `time_services`, `message_sha256`, `centre` |
| `r_accepted` | `exam`, `slot`, `centre`, `release_hash` |
| `unlock` | `exam`, `slot`, `centre`, `version`, `package_hash` |
| `attestation_result` | `exam`, `slot`, `centre`, `check`, `accepted`, `reason` |
| `answers_committed` | `exam`, `slot`, `centre`, `count`, `root`, `record_sha256` |
| `upload_accepted`, `upload_rejected` | `centre`, `count`, `root`, `record_sha256`, `reason` |

The board logs to `data/translog.jsonl` unless `GHOSTPAPER_TRANSLOG` names another JSON
Lines path. A hub started without a centre folder logs only when that variable is set. Unavailable values are JSON null. An attestation without a session uses the
profile's exam ID and null for `slot` and `centre`. Its `check` is `files` or `boot`.
`trustees` and `time_services` are share counts. `r_accepted` records the hub's own
centre as soon as the release secret matches, before the PIN check.

The seal, assignment, release, unlock, attestation, and close events exclude
candidate IDs, terminal IDs, release secrets, share values, PINs, paper text,
answers, salts, and paper IDs. Board upload reasons leave out candidate IDs too; the
board's private audit log keeps the full reason. `release_hash` and `message_sha256`
cover at least 128 bits of random secret material from the release or shares.

`answers_committed` is written after the database commits the first close. If the
append fails, the exam stays closed and the event must be added by hand.

Leaves are SHA-256 of byte `0x00` followed by the canonical entry bytes, excluding
the line feed. Inner nodes are SHA-256 of byte `0x01` followed by the left and
right hashes. The empty root is SHA-256 of the empty byte string. Tree construction
and proofs follow [RFC 9162 §2.1](https://www.rfc-editor.org/rfc/rfc9162.html#section-2.1).

The board and trustees sign the same Ed25519 message:

```text
b"ghostpaper/checkpoint/v1\x00" || uint16_be(log_id UTF-8 byte length) ||
log_id UTF-8 bytes || uint64_be(size) || 32-byte Merkle root
```

Checkpoint JSON has `log_id`, `size`, a hexadecimal `root`, a base64
`board_signature`, and a `cosignatures` object mapping trustee IDs to base64
signatures. A valid checkpoint has the board signature and at least three
valid co-signatures from the five distinct trustees in the exam roster,
including at least one trustee with role `external`.

A witness verifies the board signature first. After its first co-signature,
it checks the log ID and verifies a consistency proof from its saved size and
root before signing again. It atomically saves the new log ID, size, and root
before releasing the co-signature. An equal-size checkpoint requires the same
root and an empty proof. Trustees keep their witness state independently of
the board. Auditors compare new heads against previously saved, authenticated
checkpoints to detect rewrites.

Roster JSON associates each trustee ID with a base64 raw 32-byte Ed25519 public key
and role `internal` or `external`:

```json
{"trustees":{"X1":{"key":"<base64 raw public key>","role":"external"}}}
```

The exam roster has three internal trustees and two external trustees (outsiders).
Either outsider can supply the required external co-signature if the other
is unavailable.

On exam morning, check whether the available trustees can co-sign a checkpoint.
Pass their roster IDs as a comma-separated list.

```sh
python -m ghostpaper.integrity.translog readiness --roster roster.json --available T1,T2,X1
```

The command prints a readiness message and exits with status 0 when at least
three trustees are available, including at least one outsider. It exits with
status 1 if the available trustees fall short or the roster is invalid.

## Exam folder

`python -m ghostpaper.setup exam/` writes this folder. `ghostpaper/exam_folder.py` reads it with
`load_board(exam)`, `load_holders(exam)` and `load_centre(exam / "centres" / "C042")`. Setup sees every paper,
key, share and PIN, so run it on an offline machine. Give each holder and centre only its own files. Move each
candidate key to its own exam PC, then delete the setup copy. Recreate exam folders made before
PIN-based device key encryption was introduced.

```
exam/exam.json                exam id, number of centres, starts_at (ISO 8601 with a UTC offset)
exam/board/                   board.key board.pub papers.json assignments.json contingency.json
                              commitment.json share-hashes.json keys.json translog.jsonl tls/board-ca.{pem,key}
exam/holders/                 trustee-1..5.json  time-service-1..3.json
exam/terminals/C042/          C042-001.key
exam/pin-slips/               C042-official-1.txt C042-official-2.txt
exam/centres/C042/            exam.json board.pub device-key.json hub.key terminal-manifest.json
                              package.json manifest.json contingency/{package,manifest}.json
                              tls/{board-ca.pem,hub.pem,hub.key} terminals/C042-001.pub
```

| File | Content |
|---|---|
| `*.key`, `*.pub` outside `tls/` | Raw 32-byte Ed25519 keys |
| `tls/` | Keys and certificates in PEM format |
| `holders/*.json` | `group` (0 trustee, 1 time service), `index`, and `shares`: slot number to share in hex |
| `device-key.json` | Version, Argon2id parameters, and hex-encoded salt, nonce and ciphertext. Both PINs derive the AES-GCM key that encrypts the X25519 private key, with the centre number and format version authenticated. Setup never shows the PINs |
| `pin-slips/*.txt` | One PIN per official. Hand each official only their own slip, then delete the setup copy |
| `share-hashes.json` | Slot number to the holder hashes that are also in every signed manifest |
| `package.json`, `manifest.json` | Output of `seal`. The centre's main paper is slot 1 |
| `contingency/` | The centre's reserve paper, slot 2. It needs its own release |
| `contingency.json` | Reserve paper id to the centres that hold it. Several centres share one |
| `commitment.json` | Private: contains the salts. See [Assignment commitment](#assignment-commitment) |

To add verified boot, run `python -m ghostpaper.setup boot exam --pcr-digest HEX --tpm-keys DIR`
before distributing the folders. Use the 32-byte PCR digest from a trusted reference boot and name each
registered TPM public key `<candidate_id>.der`. Each TPM key belongs to one seat. Setup rejects duplicate
keys and unknown seats.

| Optional file | Content |
|---|---|
| `board/boot/approval.json` | Board-signed `BootApproval` with the approved `pcr_digest` and its Ed25519 `signature`, both hex |
| `board/boot/tpm/<candidate_id>.der` | Seat's P-256 TPM attestation key in DER SubjectPublicKeyInfo form, as exported by `terminal.tpm.load_key` |
| `centres/<centre>/boot/` | Copy of the approval and only that centre's registered TPM keys |

Run the hub with `--check boot` to use these registrations. The image addresses the challenge and paper
requests by TPM ID, and the hub looks up the seat using its registered DER key. The returned paper gives
the image the candidate ID it uses to sign and submit the sheet. Without `--check boot`, the hub uses
the file check and the terminal sends the candidate ID from the start.

The hub adds `answers.sqlite`, its own `translog.jsonl`, `pin-attempts.sqlite` and its private `audit.jsonl` to
its centre folder. See [PIN attempts](#pin-attempts).

## Release desk

```sh
python -m ghostpaper.release.desk exam/
```

The desk runs on `127.0.0.1:8070` and reads the published share hashes from the board folder. Start a
separate local page for each holder:

```sh
python -m ghostpaper.release.holder exam/holders/trustee-1.json
```

Each holder page reads its own file, fetches the exam schedule and open releases from `GET /status`, and
shows its share fingerprint. **Approve** sends `{"release": key, "share": hex}` to `POST /approve`, where
`hex` is the existing release encoding with a single share for that slot. Both the holder and the desk
check the start time for time services. After three trustees and two time services approve, the desk shows
the 92-byte message and the 17 words, and logs `shares_published` in `exam/board/translog.jsonl`. A
reserve release needs fresh approvals for a named centre and is logged as `contingency_release`.

`exam/release.json` keeps holder names and approval times. Approved shares live in desk memory, so holders
approve again after a desk restart. The desk continues to show the recorded names.

Limits:

- The demo runs the desk and holder pages on one laptop. In real use, each holder runs their page on
  their own machine. The desk listens on loopback, so a remote holder needs a route such as a tunnel to
  the desk, with `--desk` pointing to that address.
- Time checks use each program's local clock.
- All reserve packages share one release secret. A reserve release also fits the other centres' reserve
  packages, which still need their own device key and PINs.

## Board

```sh
python -m ghostpaper.board exam/
```

Hubs send uploads to `127.0.0.1:8000/uploads`; `--host` changes the address. The board accepts the main paper
(slot 1) and the reserve paper (slot 2), and writes `audit.jsonl`, `accepted.sqlite` and `translog.jsonl` in
`exam/board/`.

The board page is on `127.0.0.1:8060`. It lists accepted and rejected uploads and the latest log entries. Paste
leaked questions to see which paper they fit, which centre held it, and whether that matches the assignment
commitment. A reserve paper can belong to several centres, so the page lists them all.

**Download answers** saves every accepted answer as `answers.csv` with the columns `centre`, `slot`, `candidate_id`,
`paper_id`, `version`, `question_id` and `answer`. An empty `answer` means the candidate left it blank. The board stores
accepted sheets with their signatures in `accepted.sqlite`. It does not mark them.

Limits: the page has no accounts, so anyone using this computer can open it and download the answers. The board reads the registered keys
once, when it starts.

## Question file (CSV)

Use UTF-8 CSV with the header below in this exact order. A UTF-8 BOM is accepted. Quote fields that contain commas, quotes or line breaks using standard CSV quoting. Setup also accepts the existing JSONL question bank format.

| Column | Value |
| --- | --- |
| `topic` | Integer from 0 through the profile's topic count minus 1. In the sample, topics 0–4 cover arithmetic and percentages, units and measurement, basic physics, geometry, and data and probability. |
| `setter` | Integer from 0 through the profile's setter count minus 1. |
| `difficulty` | Finite Rasch difficulty in logits, typically −3 to +3. |
| `question` | Non-empty question text. |
| `option_a`, `option_b`, `option_c`, `option_d` | Four distinct, non-empty choices. |
| `answer` | Correct letter A–D, case-insensitive. |
| `facts` | Key facts or numbers separated by semicolons. May be empty. |
| `reserve` | `yes`, `true` or `1` for contingency use. `no`, `false`, `0` or blank for the main pool. |

```csv
topic,setter,difficulty,question,option_a,option_b,option_c,option_d,answer,facts,reserve
0,1,0.5,"A shop has 4 boxes, each with 3 books. How many books are there?",9,12,15,18,B,4;3,no
```

CSV IDs have the form `T{topic:02d}-Q{k:04d}`, where `k` counts from zero in file order within each topic across both pools. Setup saves the question file and the effective profile in the private `board/` folder. The board uses that bank to trace leaks. Setup checks topic and setter capacity, generates the papers, and publishes the folder only after the fairness gate passes.

Regenerate the [readable sample](../samples/questions.csv) with `uv run python scripts/make_sample_questions.py`.
