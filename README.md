# Ghost Paper

Ghost Paper addresses early exam-paper leaks and disputes over which answers a centre submitted. It generates balanced per-centre papers, seals them for release, and checks uploads against signed close records. Leak matching can identify a paper that fits the evidence. See the exam-day flow and threat model below.

## What you can check in five minutes

Run the web demo below and open http://127.0.0.1:8090.

- Either share quorum falling short blocks reconstruction. See `/release`.
- Editing an answer after close fails the upload check even with a fresh terminal signature. See `/exam` and select **Show edited upload**.
- An unrelated leak sample gets “no reliable match.” See `/attribution`.
- Unbalanced papers can fail the expected-score spread check. See `/fairness`.
- The board’s checkpoint verifies with two internal trustees and one external trustee. See `/log`.
- A changed boot measurement is refused by the hub. See [the verified-boot walkthrough](os/README.md) and [boot tests](tests/test_boot_check.py).

## Architecture

```mermaid
flowchart LR
    B["Board (exam authority)<br/>Generate, gate, commit assignments"] --> S["Seal for centre"]
    S -->|Encrypted package and signed manifest| H["Centre hub"]
    T["Trustees"] --> R["Release: both share quorums"]
    C["Time service"] --> R
    R -->|Shares or offline 17-word code| H
    H <-->|TLS with board CA| E["Exam terminals<br/>Verified-boot OS"]
    H -->|Signed close record and sheets| U["Board upload check"]
    B --> L["Transparency log"]
    H --> L
    U --> L
    L --> W["Checkpoint witnesses"]
    B -->|Assignment commitment| A["Attribution claim check"]
    X["Leak sample"] --> A
```

See [data formats](docs/formats.md), the [terminal OS](os/README.md), and the [attribution checks](docs/attribution.md). The [layout table](#layout) maps components to paths.

## Exam-day flow

1. Generate per-centre papers and run the fairness gate. See `/fairness`.
2. Publish the assignment Merkle root and tree size before exam day. See [assignment commitment](docs/formats.md#assignment-commitment).
3. Seal the paper to the centre hub’s device key and sign the manifest. See [sealing tests](tests/test_sealing.py).
4. Collect shares from both groups. The hub can use the share message, capped at 200 bytes by the profile, or a code carrying the reconstructed secret. Opening the package also requires the hub’s device key and both PINs. See `/release` and [release tests](tests/test_release.py).
5. Check the terminal before serving the paper over TLS. The terminal signs the final sheet. See [the terminal OS](os/README.md) and [hub link and final sheet formats](docs/formats.md#hub-link).
6. Close the exam. The hub signs a 108-byte record containing the Merkle root of the final sheets. See `/exam` and [close record format](docs/formats.md#close-record).
7. Verify the upload at the board. The board logs every check. Witnesses co-sign log checkpoints and check consistency from their saved heads. See `/exam`, `/log`, and [log configuration and proofs](docs/formats.md#transparency-log).
8. If a paper leaks, compare the evidence with the papers and verify the claimed assignment against the commitment. See [claim checks](tests/test_confidence.py#L185).

## Threat model

| Threat | Attacker | Defence | Where to see it |
|---|---|---|---|
| Paper leak before the exam | Someone who obtains a sealed package | AES-GCM encryption binds opening to the release secret and centre device key. | [Sealing tests](tests/test_sealing.py), `/release` |
| Early release | Insiders with some release shares | Reconstruction needs 3 of 5 trustee shares and 2 of 3 time-service shares. Time-service holders must enforce the release schedule. | [Profile](profiles/vertechx14.toml#L29), [release tests](tests/test_release.py), `/release` |
| Board or insider collusion on checkpoints | Board acting alone or with internal trustees | Checkpoints require the board signature and at least 3 trustee co-signatures, including at least 1 external trustee. The roster has 3 internal and 2 external trustees. | [Checkpoint format](docs/formats.md#transparency-log), `/log` |
| Answers changed after close | Someone who edits the upload | Board verifies the hub signature and recomputes the sheet root. It also verifies every terminal signature and rejects uploads when no terminal keys are registered. | [Upload format](docs/formats.md#answer-upload), `/exam` |
| Swapped or rogue terminal | Someone replacing terminal hardware or software | Verified-boot mode checks a fresh TPM quote against the registered key and approved measurement, binding the sheet signing key. The terminal authenticates the hub over TLS using the board CA. | [Boot tests](tests/test_boot_check.py), [TLS tests](tests/test_tls.py) |
| Rewritten history or deleted log entries | Log operator | Witnesses retain checkpoint state and require a consistency proof before signing a successor. Auditors can compare against a saved authenticated head. | [Witness tests](tests/test_translog.py) |
| Fake leak used to frame a centre | Someone submitting fabricated or misleading evidence | Attribution can abstain. The claim check verifies the assignment proof and reports “fits committed paper X” on a fit. A fit gives a lead about the paper. | [Attribution notes](docs/attribution.md), [claim checks](tests/test_confidence.py#L185) |
| Network outage at release | Link failure or disruption | A centre with a prepositioned package can enter the 17-word code and unlock locally. The code carries the reconstructed secret. | `/release`, [release tests](tests/test_release.py#L150) |
| Uneven papers | Misconfigured or manipulated generation | The gate checks topic counts, a setter cap of 6, a main-paper pairwise overlap cap of 8, and a 0.5-mark expected-score spread limit at abilities −1, 0 and +1. | [Profile](profiles/vertechx14.toml#L21), `/fairness` |

## Trust assumptions

- The board protects plaintext papers and the release secret during generation and sealing. Release holders protect their shares. Before release, assume at most two colluding trustees and at most one compromised time-service holder. The schedule depends on holders withholding shares until release time. See [release tests](tests/test_release.py) and [sealing tests](tests/test_sealing.py).
- Assume at least one external trustee is honest. Witnesses protect their keys and saved state. Detecting a rewrite relies on an honest witness with prior state or an auditor comparing against a saved authenticated checkpoint. See [checkpoint format](docs/formats.md#transparency-log).
- Hubs remain physically and operationally trusted during the exam. The board CA, device and signing keys, reference boot and terminal enrollment are trusted. The cryptographic primitives, including Ed25519 and AES-GCM, are assumed secure. See [terminal OS assumptions](os/README.md#limits), [close record format](docs/formats.md#close-record), and [sealing tests](tests/test_sealing.py).

## Known limits

- The bank and leaks are synthetic. The web demo uses 60 main papers per seed plus contingency papers. The fairness gate measures expected scores under the model. See [demo notes](docs/demo.md) and [evaluation limits](docs/evaluation/report.md#limits).
- Each held-out split had 7 false accusations in 440 simulated cases (1.6%, Wilson 95% interval 0.77%–3.25%). All were shared-question-only or setter-memory cases. A fit cannot establish who leaked a paper. See [evaluation results](docs/evaluation/report.md) and [attribution notes](docs/attribution.md).
- If both external trustees are unavailable, valid checkpoints pause. Witnesses can detect a rewrite relative to retained history. A checkpoint covers recorded events only. See [checkpoint format](docs/formats.md#transparency-log).
- Boot checks cover what started. A runtime compromise can escape them. The file-check fallback trusts the terminal’s reported measurement and can be fooled by a terminal that controls its signing key. The verified-boot demo uses a software TPM. See [terminal OS limits](os/README.md#limits) and [file-check limits](os/README.md#file-check-fallback).
- The web demo builds its own scenario by default. Feeding the network-off run into those pages via `scenario.json` is pending #10 snapshot integration. See [demo inputs](docs/demo.md#point-the-demo-at-a-run-directory) and [the runner](scripts/e2e.py#L288).

## Run it

### Local

Run from the repository root.

```bash
uv sync
uv run pytest
uv run python -m ghostpaper.demo
```

Run `scripts/e2e.sh` on Linux with `unshare`, `ip`, and permission to create user and network namespaces. It syncs dependencies before entering a loopback-only namespace. For a run on the current network, use `uv run python scripts/e2e.py`. The runner uses shares and the terminal file check, exercises the HTTPS hub link, rejects edited uploads, ranks a simulated leak, and checks a witnessed checkpoint and a rejected rewrite. See [wrapper](scripts/e2e.sh) and [runner](scripts/e2e.py).

Start the board and hub in separate shells. The standalone hub starts without an exam session. Use the runner above for a provisioned session. For a local terminal, pass `--ca os/tls/board-ca.pem`. See [hub link format](docs/formats.md#hub-link).

```bash
uv run uvicorn ghostpaper.board.app:app --port 8000
uv run python -m ghostpaper.sealing.tls os/tls
uv run uvicorn ghostpaper.hub.app:app --port 8001 \
  --ssl-certfile os/tls/hub.pem --ssl-keyfile os/tls/hub.key
```

### Docker Compose and AWS

- **Compose.** Run `DOMAIN=localhost docker compose up -d --build` from the repo root. See the deployment guide for the board and hub HTTPS health endpoints and local CA. [Deployment guide](deploy/README.md#run-locally)
- **AWS.** With Terraform 1.5 or later, AWS credentials, and a region with a default VPC and public default subnet, configure `deploy/terraform/terraform.tfvars` from the example. Set `git_ref` to a pushed branch or tag. Run `terraform init`, `terraform apply`, and `terraform output` from `deploy/terraform`. Check both HTTPS health endpoints. Run `terraform destroy` there after judging. [Deployment guide](deploy/README.md#deploy-on-aws)

## Layout

| Path | Role |
|---|---|
| `profiles/` | Exam profiles for centres, bank, paper rules, release thresholds and payload limit |
| `ghostpaper/profile.py` | Loads and validates a profile |
| `ghostpaper/bank/` | Synthetic question bank |
| `ghostpaper/generator/` | Per-centre paper generation and fairness gate |
| `ghostpaper/integrity/` | Merkle trees, assignment commitments, close records and transparency log |
| `ghostpaper/sealing/` | Package encryption, signed manifests and hub device keys |
| `ghostpaper/release/` | Dual-quorum release, offline payload formats and hub unlock |
| `ghostpaper/attribution/` | Leak matching, confidence, abstention and leak simulation |
| `ghostpaper/board/` | Board web app and upload checks |
| `ghostpaper/hub/` | Centre web app, terminal checks and exam sessions |
| `ghostpaper/terminal/` | Answers integrity challenges, shows the paper and signs the final sheet |
| `ghostpaper/demo/` | Web demo pages |
| `deploy/`, `compose.yaml` | Docker Compose and Terraform deployment |
| `os/` | Terminal OS image |
| `docs/` | Formats, demo, attribution, evaluation and [benchmark results](docs/benchmark.md) |
| `scripts/` | Demo and benchmark scripts |

## Credits

- `ghostpaper/release/wordlist.txt`: BIP39 English word list, from trezor/python-mnemonic (MIT licence).
