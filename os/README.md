# Terminal OS

A hub serves a paper only to a terminal that proves it runs approved software. There are two checks: a verified boot image (the main one) and a simpler file check that needs no special tools.

## Verified boot image

`mkosi.conf` builds a minimal Fedora image that contains the exam page and no remote-access tools or login prompt.

| Layer | What it does |
|---|---|
| Secure Boot | The firmware starts only a boot loader and unified kernel image signed with our key |
| dm-verity | The root file system is read-only. Its root hash is part of the signed kernel image, so a changed block fails to read |
| Measured boot | The firmware and boot loader record what they start in the TPM (PCRs 4, 7, 11, 12, 13) |
| Attestation | The hub sends a fresh 32-byte challenge. The TPM signs it together with the recorded measurements, and the hub compares them with the value the board approved and signed |

The TPM key is derived inside the TPM at every boot, so the image stores no secret. The key that signs the answer sheet is made in memory at each boot and covered by the same quote, so the hub accepts sheets only from a terminal that booted the approved image. In the demo the terminal's network reaches only the hub.

### Build and run

Needs x86-64 Fedora with KVM, about 3 GB of disk space and these packages:

```bash
sudo dnf install mkosi qemu-system-x86-core qemu-img swtpm swtpm-tools edk2-ovmf systemd-ukify \
  systemd-boot-unsigned sbsigntools erofs-utils veritysetup tpm2-tools socat
uv run python -m ghostpaper.sealing.tls os/tls
cd os
mkdir -p mkosi.cache mkosi.output
mkosi genkey                          # local demo signing key, never committed
mkosi -f build                        # approved image
mkosi --profile modified -f build     # same image with one line added to the client
cd ..
uv run python scripts/demo_verified_boot.py
```

The terminal images include `os/tls/board-ca.pem` to verify the hub's TLS certificate.
Rebuild both images if `os/tls` is recreated so they trust the new board CA.

The demo first boots the approved image once as a trusted reference, and the board signs its measurement. Then:

1. The approved image shows the exam page and its signed answer sheet is accepted.
2. A rebuilt image with one added line, signed with the same key, boots but the hub refuses it.
3. The approved image with one byte changed on disk is stopped by dm-verity and never reaches the hub.

The hub then closes the exam with exactly one signed sheet. The virtual machine has no screen, so the image's service runs with `--demo`: it opens the page itself, submits a blank sheet and powers off. To answer in a browser, use `uv run python -m ghostpaper.hub.exam_demo --serve`.

Rebuild both images after any change in `ghostpaper/terminal/`.

### Limits

- The TPM and firmware are software (swtpm and OVMF in QEMU). Real terminals need a hardware TPM.
- The checks cover what was booted. They do not detect an attack on a running terminal after boot.
- The reference boot and the registration of each terminal's TPM key must happen on a trusted machine.

## Hub key release on AWS

The `hub` profile builds the exam centre hub for an EC2 instance with NitroTPM. AWS KMS releases the hub's device key only to a machine that booted the approved image:

1. At start the hub makes an RSA key in memory. NitroTPM returns an attestation document, signed by AWS, that contains the public key and the boot measurements.
2. A laptop passes the document to KMS `Decrypt`. The KMS key policy allows decryption only if PCR 4 (the boot binary, whose command line holds the dm-verity root hash) and PCR 12 (command line overrides) match the approved image.
3. KMS encrypts its answer to the public key in the document, so only that hub can open it. The laptop never sees the device key, and the hub has no AWS credentials or IAM role.

```bash
os/nitro-tools.sh                                      # Amazon's attestation tools, checked by SHA-256
uv run python -m ghostpaper.sealing.tls os/tls
cd os
mkosi --profile hub -f build                           # approved hub
mkosi --profile hub --profile hub-modified -f build    # one line added to the hub code
cd ..
mkdir -p data
export AWS_PROFILE=...                                 # needs EC2, EBS and KMS rights, no IAM rights
uv run python scripts/nitro_aws.py deploy --cidr <your public IPv4>/32 --state data/release.json
uv run python scripts/demo_kms_release.py --state data/release.json
uv run python scripts/nitro_aws.py cleanup             # delete everything again
```

`deploy` creates one KMS key, one security group (port 8080 from your address only), two snapshots, two AMIs and two `t8i.small` instances in `ap-south-1`. Both instances with their public addresses cost about 0.064 USD per hour. `t3.small` boots the image but cannot attest: its NitroTPM stores at most 2048 bytes per entry and a document needs up to 8192. Everything is tagged `project=ghostpaper-18`, and `cleanup` deletes only what has that tag. Uploading takes several minutes per image. A hub accepts one key per boot. To repeat the demo, start a fresh one with `nitro_aws.py relaunch --hub ghostpaper-hub --state data/release.json`.

The output of a real run is in [docs/kms-release.md](../docs/kms-release.md).

**Limits:** KMS proves which image booted, not that the running machine was never attacked afterwards. Anyone who may change the key policy can weaken the rule, so in production a separate administrator must own the key. The unlock step does not use the released key yet.

## File check (fallback)

1. The board hashes every file of the terminal client and signs the list (the approved manifest).
2. The hub sends a registered terminal a fresh 32-byte challenge. It works once and expires after 60 seconds.
3. The terminal hashes its own files and signs the challenge together with that measurement, using its registered key.
4. The hub checks the challenge, the signature and the measurement, and refuses the paper if any of them is wrong.

```bash
uv run python scripts/demo_terminal_check.py
```

It shows an unmodified terminal receiving the paper, then three refusals: one changed byte, a replayed answer and an unregistered key.

**Limit:** the terminal reports its own measurement. This catches changed or added client files, but not an attacker who controls the terminal and its key and rewrites the client to report the approved value. The verified boot image closes that gap.
