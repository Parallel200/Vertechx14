# Parallel200

Parallel200 addresses early exam-paper leaks and disputes over which answers a centre submitted. It generates balanced per-centre papers, seals them for release, and checks uploads against signed close records. Leak matching can identify a paper that fits the evidence. See the exam-day flow and threat model below.

## Start here

| Guide | What it covers |
|---|---|
| [Try it](#run-one-exam) | Run a sample exam on one laptop |
| [Deployment by role](docs/deployment.md) | Set up each computer and run a centre without internet |
| [Testing](docs/testing.md) | Environments, attack checks, benchmarks and limits |
| [Presentation](presentation/README.md) | Demo video, pitch and supporting documents |
| [Financial report](presentation/financial-report.md) | Assumed price, costs and payback |
| [Threat model](#threat-model) | Threats, defences and evidence |

## What you can check in five minutes

To use the system yourself, follow [Run one exam](#run-one-exam). For finished examples of each check, run `uv run python -m ghostpaper.demo` and open http://127.0.0.1:8090.

- Either share quorum falling short blocks reconstruction. See `/release`.
- Editing an answer after close fails the upload check even with a fresh terminal signature. See `/exam` and select **Show edited upload**.
- An unrelated leak sample gets “no reliable match.” See `/attribution`.
- Unbalanced papers can fail the expected-score spread check. See `/fairness`.
- The board’s checkpoint verifies with two internal trustees and one external trustee. See `/log`.
- A changed boot measurement is refused by the hub. See [the verified-boot walkthrough](os/README.md) and [boot tests](tests/test_boot_check.py).
- A separate terminal image shows only the exam page, full screen. In the QEMU demo, Alt+F4, Ctrl+Alt+F2 and right-click did not leave it. See [exam screen](os/README.md#exam-screen-separate-image).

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
4. Collect shares from both groups. The hub can use the share message, capped at 200 bytes by the profile, or a code carrying the reconstructed secret. The hub uses both PINs to decrypt its device key, then uses that key and the release secret to open the package. See `/release` and [release tests](tests/test_release.py).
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
| Swapped or rogue terminal | Someone replacing terminal hardware or software | Verified-boot mode checks a fresh TPM quote against the registered key and approved measurement, binding the sheet signing key. The board re-checks the quote when it receives the sheet. The terminal authenticates the hub over TLS using the board CA. | [Boot tests](tests/test_boot_check.py), [TLS tests](tests/test_tls.py) |
| Modified hub software (AWS only) | Someone who changes the hub image | AWS KMS releases the hub's device key only to a machine that booted the approved image. In the recorded run it refused the same image with one line added. The unlock step does not use this key yet. | [Recorded run](docs/kms-release.md) |
| Rewritten history or deleted log entries | Log operator | Witnesses retain checkpoint state and require a consistency proof before signing a successor. Auditors can compare against a saved authenticated head. | [Witness tests](tests/test_translog.py) |
| Fake leak used to frame a centre | Someone submitting fabricated or misleading evidence | Attribution can abstain. The claim check verifies the assignment proof and reports “fits committed paper X” on a fit. A fit gives a lead about the paper. | [Attribution guide](docs/attribution.md), [claim checks](tests/test_confidence.py#L185) |
| Network outage at release | Link failure or disruption | A centre with a prepositioned package can enter the 17-word code and unlock locally. The code carries the reconstructed secret. | `/release`, [release tests](tests/test_release.py#L150) |
| Uneven papers | Misconfigured or manipulated generation | The gate checks topic counts, a setter cap of 6, a main-paper pairwise overlap cap of 8, and a 0.5-mark expected-score spread limit at abilities −1, 0 and +1. | [Profile](profiles/vertechx14.toml#L21), `/fairness` |

## Trust assumptions

- The board protects plaintext papers and the release secret during generation and sealing. Release holders protect their shares. Before release, assume at most two colluding trustees and at most one compromised time-service holder. The schedule depends on holders withholding shares until release time. See [release tests](tests/test_release.py) and [sealing tests](tests/test_sealing.py).
- Assume at least one external trustee is honest. Witnesses protect their keys and saved state. Detecting a rewrite relies on an honest witness with prior state or an auditor comparing against a saved authenticated checkpoint. See [checkpoint format](docs/formats.md#transparency-log).
- Hubs remain physically and operationally trusted during the exam. The board CA, device and signing keys, reference boot and terminal enrollment are trusted. The cryptographic primitives, including Ed25519 and AES-GCM, are assumed secure. See [terminal OS assumptions](os/README.md#limits), [close record format](docs/formats.md#close-record), and [sealing tests](tests/test_sealing.py).

## Known limits

- The default bank is synthetic. The web demo uses the readable sample bank with five main papers per seed plus contingency papers. The evaluation uses simulated leaks. The fairness gate measures expected scores under the model. See [demo guide](docs/demo.md) and [evaluation limits](docs/evaluation/report.md#limits).
- Each held-out split had 7 false accusations in 440 simulated cases (1.6%, Wilson 95% interval 0.77%–3.25%). All were shared-question-only or setter-memory cases. A fit cannot establish who leaked a paper. See [evaluation results](docs/evaluation/report.md) and [attribution guide](docs/attribution.md).
- With the readable sample and the same matcher thresholds, false accusations rose to 16 of 440 (3.6%) in Test A and 17 of 440 (3.9%) in Test B. See the [sample evaluation](docs/evaluation/sample/report.md).
- If both external trustees are unavailable, valid checkpoints pause. Witnesses can detect a rewrite relative to retained history. A checkpoint covers recorded events only. See [checkpoint format](docs/formats.md#transparency-log).
- Boot checks cover what started. A runtime compromise can escape them. The file-check fallback trusts the terminal’s reported measurement and can be fooled by a terminal that controls its signing key. The terminal's verified-boot demo uses a software TPM. The AWS hub test used NitroTPM, but its instances are deleted and its key does not yet take part in unlocking. See [terminal OS limits](os/README.md#limits), [AWS run limits](docs/kms-release.md#what-this-does-not-show) and [file-check limits](os/README.md#file-check-fallback).
- Setup sees every paper, key, share and PIN, so run it on an offline machine and delete its copy after handing everything out. Give each holder and centre only its own files. Move each candidate key to its own exam PC and delete it from the setup machine.
- Both PINs encrypt the centre device key via Argon2id and AES-GCM. The hub slows repeated wrong attempts. Someone with a copy of the centre folder can still guess PINs offline.
- The board page, release desk and hub operator page have no accounts. Each opens only on its own computer.
- In the demo, holder pages and the release desk run on one laptop. In real use each holder runs their page on their own machine and the desk only receives approved shares. Holders approve again after a desk restart.
- The exam page has no timer and does not save answers before they are submitted. Staff check each candidate's identity.
- The full-screen terminal image was tested in QEMU, not on real hardware. Its browser engine is a larger attack surface than the image without a screen. See [exam screen limits](os/README.md#limits-of-the-exam-screen).
- The web demo builds its own scenario by default. It does not show data from a real exam run; the board page does. See [demo inputs](docs/demo.md#point-the-demo-at-a-run-directory) and [the runner](scripts/e2e.py#L290).

## Run it

### Run one exam

One laptop plays every role here, and no network is needed after `uv sync`. Run the commands from the repository root.

**1. Exam board: prepare.** This makes five balanced papers, the keys, the release shares and one folder per centre. Each centre's two PINs are written to `exam/pin-slips/`, one file per official, and never shown on screen. Recreate exam folders made before PIN-based device key encryption was introduced.

```bash
uv sync
uv run python -m ghostpaper.setup exam --centres 5 \
  --profile profiles/sample.toml --questions samples/questions.csv
```

Or run `uv run python -m ghostpaper.setup page --base-dir .` and open <http://127.0.0.1:8050>. Enter `exam`, choose **Sample**, set the centre count, candidates per centre and local start time, then select **Create exam**. Upload a CSV or JSONL to use your own questions. With no file selected, **Sample** uses the bundled questions and **Default** generates questions. The PINs for `C001` are in `exam/pin-slips/`. Stop the setup server once the folder is created.

**2. Board and release desk: start.** Run each in its own shell and open the printed addresses. Keep the release desk open for holder approvals in step 4.

```bash
GHOSTPAPER_PROFILE=exam/board/profile.toml uv run python -m ghostpaper.board exam  # board page: http://127.0.0.1:8060
GHOSTPAPER_PROFILE=exam/board/profile.toml uv run python -m ghostpaper.release.desk exam  # release desk: http://127.0.0.1:8070
```

**3. Centre: start the hub** in a third shell, then open the operator page at <http://127.0.0.1:8003>.

```bash
GHOSTPAPER_PROFILE=exam/board/profile.toml uv run python -m ghostpaper.hub --centre exam/centres/C001
```

For a locked exam PC, build the image with the exam’s `board/tls/board-ca.pem` in `os/tls/`. Before starting the board or hubs, enroll the TPM keys and approve the reference boot with `uv run python -m ghostpaper.setup boot exam --pcr-digest HEX --tpm-keys DIR`. Start the hub with `--check boot` and use the image for step 6. The file check is still the default. [Terminal OS build instructions](os/README.md)

**4. Trustees and time services: approve.** Start each holder page in its own shell with its own file. For example, run:

```bash
uv run python -m ghostpaper.release.holder exam/holders/trustee-1.json
```

Repeat with `trustee-2.json`, `trustee-3.json`, `time-service-1.json` and `time-service-2.json`. Open each printed address and press **Approve** for the main papers. Time services refuse before the start time. Refresh the desk to see the release message and the 17 words after three trustees and two time services approve.

**5. Centre: unlock.** On the operator page, type the 17 words or paste the message, enter both PINs and press **Unlock**, then **Start**.

**6. Candidate: answer.** Start the exam page in a separate shell, open <http://127.0.0.1:8002>, answer and submit.

```bash
uv run python -B -X pycache_prefix=/nonexistent -m ghostpaper.terminal.exam --hub 127.0.0.1:8001 \
  --id C001-001 --key exam/terminals/C001/C001-001.key --ca exam/centres/C001/tls/board-ca.pem
```

**7. Centre: finish.** On the operator page press **Close**, then **Send**. The board page lists the upload as accepted.

**8. Board: trace a leak.** Copy about ten questions from the exam page into the leak box on the board page. It names the paper they fit and the centre that held it. That is a lead about the paper, not proof of who leaked it.

If a centre misses the start, open a reserve release for it on the release desk. The holders refresh their pages and approve the reserve release, and the hub unlocks the centre's reserve paper in the same way.

Stop each program with Ctrl+C. For another exam, use a new folder name. Add `--start 2026-12-20T10:00` to setup to make time services refuse before that time. More detail: [exam folder](docs/formats.md#exam-folder), [centre hub](docs/centre-hub.md).

### Tests, demo and end-to-end script

Run from the repository root.

```bash
uv sync
uv run pytest
uv run python -m ghostpaper.demo
```

Run `scripts/e2e.sh` on Linux with `unshare`, `ip`, and permission to create user and network namespaces. It syncs dependencies before entering a loopback-only namespace. For a run on the current network, use `uv run python scripts/e2e.py`. The runner uses shares and the terminal file check, exercises the HTTPS hub link, rejects edited uploads, ranks a simulated leak, and checks a witnessed checkpoint and a rejected rewrite. See [wrapper](scripts/e2e.sh) and [runner](scripts/e2e.py).

### Docker Compose and AWS

- **Compose.** Run `DOMAIN=localhost docker compose up -d --build` from the repo root. See the deployment guide for the board and hub HTTPS health endpoints and local CA. [Deployment guide](deploy/README.md#run-locally)
- **AWS.** With Terraform 1.5 or later, AWS credentials, and a region with a default VPC and public default subnet, configure `deploy/terraform/terraform.tfvars` from the example. Set `git_ref` to a pushed branch or tag. Run `terraform init`, `terraform apply`, and `terraform output` from `deploy/terraform`. Check both HTTPS health endpoints. Run `terraform destroy` there after judging. [Deployment guide](deploy/README.md#deploy-on-aws)

## Layout

| Path | Role |
|---|---|
| `profiles/` | Exam profiles for centres, bank, paper rules, release thresholds and payload limit |
| `ghostpaper/profile.py` | Loads and validates a profile |
| `ghostpaper/setup.py`, `ghostpaper/exam_folder.py` | Prepare an exam folder and read it |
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
| `docs/` | [Deployment by role](docs/deployment.md), [testing](docs/testing.md), formats and evaluation |
| `presentation/` | [Demo video, pitch and financial report](presentation/README.md) |
| `scripts/` | End-to-end, demo and benchmark commands |
| `tests/` | Automated checks |

## Credits

- `ghostpaper/release/wordlist.txt`: BIP39 English word list, from trezor/python-mnemonic (MIT licence).
