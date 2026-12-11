# Where it has run and how it was tested

| Environment | What it showed | What remains untested there |
|---|---|---|
| One x86 Linux laptop | All 422 automated checks and the local exam flow passed. Separate synthetic benchmarks measured sealing, signed close records and centre load. [Tests](../tests/) · [Benchmark](benchmark.md) | Nationwide exam operation and load across real centre networks |
| QEMU virtual machine with Secure Boot and a simulated TPM | The approved image opened the exam and submitted a signed sheet. The hub refused a changed image. A separate screen run checked that common exit actions stayed inside the exam. [Verified boot](../os/README.md#verified-boot-image) · [Exam screen](../os/README.md#exam-screen-separate-image) | Physical PCs, hardware TPMs at exam seats and protection after boot |
| Live site on one AWS ARM server, `t4g.small`, with Docker, HTTPS and Terraform | The board and centre services were reachable over public HTTPS. [Deployment](../deploy/README.md#deploy-on-aws) | Full exam operation, availability across servers and attested key release |
| Two AWS x86 servers, `t8i.small`, with NitroTPM | On 10 December 2026, AWS KMS gave the approved hub its key. It refused the changed image and a request with no proof. [Recorded run](kms-release.md) | Runtime integrity and use of that key to unlock a paper |
| Network-off run on Linux via `scripts/e2e.sh` | With only loopback available, the run opened a paper from shares, submitted answers and checked signed records. A separate test opened the paper with the 17 words. [Wrapper](../scripts/e2e.sh) · [Runner](../scripts/e2e.py) · [Release code test](../tests/test_release.py#L149) | A phone handoff, a separate physical exam network and upload after an internet outage |

The live site and the attested hub were separate deployments. The live site may run an older commit than `main`. The two NitroTPM servers were removed after the recorded run.

The project has yet to be tested on physical exam PCs, in real centres, on separate computers for each role or with real students.

## Attacks and results

| Attempt | Result | Evidence |
|---|---|---|
| Open a locked package with another centre's key or altered ciphertext | Opening failed. | [Sealing tests](../tests/test_sealing.py) |
| Release early, without enough shares from either group, or with a changed or reused share | The time service refused early approval. The release checks rejected missing, changed and reused shares. | [Release desk tests](../tests/test_release_desk.py) · [Release tests](../tests/test_release.py) |
| Open with the wrong PIN, one PIN or words for a different sitting | Unlock failed. Repeated wrong PINs triggered a wait that survived a restart. | [Release tests](../tests/test_release.py) · [Centre tests](../tests/test_centre_hub.py) |
| Change an answer after close and sign the changed sheet | The board refused the upload because the sheet no longer matched the signed close record. | [End-to-end runner](../scripts/e2e.py) · [Upload tests](../tests/test_uploads.py) |
| Use a changed image, replay a quote or present another TPM key | The hub refused the boot proof. A changed disk block also failed the read-only filesystem check in QEMU. | [Boot tests](../tests/test_boot_check.py) · [Verified-boot run](../scripts/demo_verified_boot.py) |
| Leave the full-screen exam with Alt+F4, Ctrl+Alt+F2 or a right-click | The view stayed on the exam in QEMU. | [Exam screen run](../scripts/demo_exam_screen.py) |
| Impersonate the centre hub with an untrusted certificate | The exam PC client refused the connection. | [TLS tests](../tests/test_tls.py) |
| Request the AWS hub key from a changed image or without boot proof | KMS denied both requests. | [Key-release script](../scripts/demo_kms_release.py) · [Recorded run](kms-release.md) |
| Rewrite a saved log or co-sign a checkpoint with only internal trustees | The rewrite failed against the saved checkpoint. The all-internal co-signature set failed verification. | [Transparency log tests](../tests/test_translog.py) |
| Use unrelated leak text or a false assignment proof | The matcher or claim check returned “no reliable match” in the tested cases. Some ambiguous simulated leaks still led to false accusations. | [Confidence tests](../tests/test_confidence.py) · [Leak evaluation](evaluation/report.md#limits) |
| Submit papers with an excessive expected-score spread | The fairness gate rejected the set. | [Generator tests](../tests/test_generator.py) · [Generation benchmark](benchmark.md#generating-papers) |

## Benchmarks

- **Paper sealing.** 5,400 text papers sealed in 0.38 s with six processes and device keys already prepared. This timing covers sealing and excludes question generation. [Sealing results](benchmark.md#sealing-packages)
- **Signed close records.** 5,400 signed centre records covered 22.79 lakh synthetic answer sheets in 10.0 s. Verifying the record signatures and building one combined root took another 0.42 s. [Close results](benchmark.md#closing-the-exam)
- **One centre under load.** 1,000 simulated candidates started at once. All opened the exam in 2.2 s, with zero errors. Clients and hub ran on one laptop over loopback HTTP without TLS. [Centre load results](benchmark.md#one-hub-under-load)
- **Release, generation and matching.** The benchmark also covers the release message, PIN-based unlock, the fairness gate and synthetic leak matching. [Full report](benchmark.md) · [Raw results](benchmark.json) · [Benchmark script](../scripts/benchmark.py)

Run the automated checks with `uv run pytest`. Run the network-off test with `scripts/e2e.sh` on Linux with `unshare`, `ip` and permission to create user and network namespaces. See [test commands](../README.md#tests-demo-and-end-to-end-script).
