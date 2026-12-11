| Role | Computer | What runs there | Guide link |
|---|---|---|---|
| Exam body | Offline setup computer, then board server | Paper setup, board upload checks and release desk | [Exam body](#exam-body) |
| Trustee | One computer per trustee | Local approval page for one trustee share | [Trustee](#trustee) |
| Time service | One computer per time-service holder | Local approval page with a start-time check | [Time service](#time-service) |
| Centre staff | One hub computer per centre | Staff controls and the local exam service | [Centre staff](#centre-staff) |
| Exam PC | One locked PC per seat | Approved boot image and full-screen exam | [Exam PC](#exam-pc) |
| Cloud host | Admin computer and one AWS server | Terraform on the admin computer, Docker Compose on the server | [Cloud host](#cloud-host) |
| Just try it | One Linux laptop | All roles on the same computer | [Just try it on one laptop](#just-try-it-on-one-laptop) |

Run the examples from the repository root unless a step changes directory. Use the same version of the repository and exam profile across roles. Install dependencies with `uv sync --locked` before disconnecting a computer. With dependencies staged, the examples use `uv run --offline`.

The one-laptop walkthrough and simulated TPM are for demonstrations. The local setup, board, release, approval and centre staff pages have no accounts. They are suitable for a supervised demo. Keep them on loopback and restrict access to the computers running them. See [testing and limits](testing.md).

## Exam body

**You need** an offline setup computer, a board server, an exam profile and a question bank. The setup computer can see every paper, key and share.

1. Create the exam on the offline computer. This example uses sample questions. Set the start time for the sitting with its UTC offset.

   ```sh
   uv run --offline python -m ghostpaper.setup exam --centres 5 \
     --profile profiles/sample.toml --questions samples/questions.csv \
     --start '2026-12-20T10:00:00+05:30'
   ```

2. Give each of the two officials at a centre only their own slip from `pin-slips/`, separately from the centre folder. Complete [exam PC approval](#exam-pc) before moving files. Transfer `exam/exam.json` and `exam/board/` to the board server. Give each holder only their own share file and a copy of the profile. Give each centre only its own locked folder and a copy of the profile. If using the file check for a demo, deliver each candidate key to its assigned PC and delete the setup copy. Publish the assignment root and tree size. [Exam folder and assignment commitment](formats.md#exam-folder) · [How to publish the commitment](formats.md#assignment-commitment)
3. Start the board and the release desk in separate shells on the board server.

   ```sh
   GHOSTPAPER_PROFILE=exam/board/profile.toml uv run --offline python -m ghostpaper.board exam
   GHOSTPAPER_PROFILE=exam/board/profile.toml uv run --offline python -m ghostpaper.release.desk exam
   ```

4. Use the board page at <http://127.0.0.1:8060> to check uploads. For remote centres, use a trusted HTTPS reverse proxy to forward uploads to the board service on loopback port 8000. Use the release desk at <http://127.0.0.1:8070> to read the release words. Give remote holders a protected route to the desk. Keep both staff pages local. [Board](formats.md#board) · [Release desk](formats.md#release-desk)

**You should see** one sealed folder per centre and the two local page addresses. The release desk shows 17 words after three trustees and two time services approve.

**Common problem** If uploads fail after enrollment, restart the board with the correct exam folder. The board reads the registered keys only at startup.

## Trustee

**You need** your share file, a copy of the exam profile and a protected route to the release desk. This example assumes a tunnel already forwards local port 18070 to the desk.

1. Start your approval page using the assigned share file. The examples assume you saved the supplied profile as `exam-profile.toml`.

   ```sh
   GHOSTPAPER_PROFILE=exam-profile.toml uv run --offline python -m ghostpaper.release.holder \
     trustee-1.json --desk http://127.0.0.1:18070
   ```

2. Open the printed local address. Check the exam and release, then select **Approve**. For a reserve release, check that the desk names the intended centre. [Release desk](formats.md#release-desk)

**You should see** your own share fingerprint and your approval on the selected release. Three trustee approvals are needed. Checkpoint co-signing has a separate rule that includes an external trustee. [Checkpoint rules](formats.md#transparency-log)

**Common problem** If the desk restarts, refresh and approve again. It keeps approval times but loses the shares held in memory.

## Time service

**You need** your time-service share file, a copy of the profile, the approved start time and a correctly set clock. You also need a protected route to the desk, as in the trustee example.

1. Start your approval page.

   ```sh
   GHOSTPAPER_PROFILE=exam-profile.toml uv run --offline python -m ghostpaper.release.holder \
     time-service-1.json --desk http://127.0.0.1:18070
   ```

2. Open the printed local address. Verify the schedule and select **Approve** once the sitting may start. A reserve release needs fresh approvals. [Release desk](formats.md#release-desk)

**You should see** the scheduled time and your approval after it passes. The desk needs two time-service approvals as well as the trustee approvals.

**Common problem** If approval is refused at the scheduled time, check the start time, UTC offset and clocks on both computers. The page and the desk each check their local clock.

## Centre staff

**You need** a hub computer, a local network for the exam PCs, the centre's locked folder and profile, two officers with separate PINs, and a phone that can reach the release desk. Arrange an HTTPS board address for later uploads.

1. Receive the locked folder before exam day, for example on a pen drive. Keep its centre label as the folder name. Copy it to the hub computer and start the hub. Replace `board.example.org` with the exam body's upload host.

   ```sh
   GHOSTPAPER_PROFILE=exam-profile.toml uv run --offline python -m ghostpaper.hub \
     --centre C001 --host 0.0.0.0 --check boot --board https://board.example.org
   ```

2. Open <http://127.0.0.1:8003> on the hub. At release, take the 17 words by phone or [another route](#ways-to-send-the-17-words). Enter the words and have each officer enter their PIN. Select **Unlock**, then **Start**. If the centre misses the start because the call cannot get through, wait for a separate release for the reserve paper and start late when the words arrive.
3. Run the exam over the local network. Staff check candidate identities. Select **Close** when the sitting ends. Once the hub is back online, select **Send** to submit the signed answers and close record. [Centre controls and recovery](centre-hub.md)

**You should see** the exam open on approved PCs. The hub saves the signed upload locally on close. After **Send**, check for an accepted reply from the board.

**Common problem** If the board is unreachable, keep `upload.json` in the centre folder and send again when the connection returns. Restrict access to the stored answers, which are unencrypted. [Centre limits](centre-hub.md#limits)

## Ways to send the 17 words

The locked paper reaches the centre days early. At the start, only the 23-byte release code has to arrive. It is the same for every centre in a sitting, and it opens nothing without that centre's locked folder and both PINs. That makes it safe to send over open channels, and one message can serve every centre at once.

| Route | How it works | Status |
|---|---|---|
| Internet | Staff paste the 92-byte release message, or type the words from the release desk | Pasting and typing are tested. Automatic delivery to centres is not built |
| Second internet connection | A router on another provider, or a fixed line, takes over if the main connection fails | Standard equipment for the centre to arrange. Not tested |
| Phone call | Someone reads the words and staff type them | Typing is tested. No calling service is part of the deployment |
| Recorded phone line | Centres dial in and hear the words | Planned |
| SMS or QR code | The code fits in one SMS or a small QR code | Planned |
| Radio, TV or other broadcast | The words are read out once for every centre | Planned |
| No contact at all | The centre starts late on its reserve paper, after a separate release | Late start is tested. Starting on time is not possible |

Use the internet when it is there. A second connection covers most ordinary failures. It may not help when the authorities suspend mobile internet in a whole area, as [Assam did during an exam in September 2024](https://pulse.internetsociety.org/en/shutdowns/internet-suspended-in-assam-india-15-september-2024/), so keep one route that needs no internet. The exam itself runs on the centre's local network and needs no internet.

## Exam PC

**You need** a UEFI exam PC with Secure Boot and a hardware TPM 2.0, a trusted reference boot, and an x86-64 Fedora build computer. Use the [build prerequisites](../os/README.md#build-and-run). The tested VM uses a simulated TPM.

1. For physical PCs, arrange Secure Boot trust for the signing certificate and configure the site network before the final build. The shipped image uses one fixed PC address and a fixed hub address for QEMU. A shared lab needs distinct PC addresses and a reachable hub. The repository supplies a VM walkthrough. Physical enrollment remains a site commissioning step. [Image network settings](../os/mkosi.extra/usr/lib/systemd/network/10-hub.network) · [Hub address in the screen image](../os/mkosi.profiles/screen/mkosi.extra/usr/lib/systemd/system/ghostpaper-terminal.service.d/screen.conf)
2. Build the full-screen image with the exam's board CA. Keep the CA private key on the board side. Generate an image signing key if the build computer has none.

   ```sh
   mkdir -p os/tls os/mkosi.cache os/mkosi.output
   cp exam/board/tls/board-ca.pem os/tls/board-ca.pem
   cd os
   mkosi genkey
   mkosi --profile screen -f build
   cd ..
   ```

3. On trusted hardware, collect the reference PCR digest from a quote for PCRs 4, 7, 11, 12 and 13. Enroll the TPM public key from each seat as `<candidate_id>.der`. The [TPM code](../ghostpaper/terminal/tpm.py) shows the key and quote format. Put the enrolled keys in `tpm-keys/` and set `PCR_DIGEST` to the 64-digit hexadecimal digest. Have the exam body approve it before distribution.

   ```sh
   uv run --offline python -m ghostpaper.setup boot exam \
     --pcr-digest "$PCR_DIGEST" --tpm-keys tpm-keys
   ```

4. Boot the approved image on each enrolled PC. Start the centre hub with `--check boot`. For the tested virtual setup, follow the [full-screen QEMU walkthrough](../os/README.md#exam-screen-separate-image).

**You should see** the full-screen exam after staff start the sitting. A PC with an unregistered key or changed measurement is refused.

**Common problem** If the PC is refused, check the enrolled seat key, the approved measurement and the image's board CA. Rebuild and approve the image again if its configuration or CA changes. [Verified boot and limits](../os/README.md#verified-boot-image)

## Cloud host

**You need** Terraform 1.5 or later, AWS credentials for the target account, and a default VPC and public default subnet. For a local check you need Docker and the Compose plugin. Use sample data for this public deployment.

1. From the repository root, start the local services and check their status. Follow the deployment guide to check HTTPS with the local CA.

   ```sh
   DOMAIN=localhost docker compose up -d --build
   docker compose ps
   ```

2. For AWS, copy the example variables and set `git_ref` to a branch or tag already available in the remote repository. Terraform starts one ARM server. That server builds and runs the board, hub and HTTPS proxy with Docker Compose.

   ```sh
   cd deploy/terraform
   cp terraform.tfvars.example terraform.tfvars
   terraform init
   terraform apply
   terraform output
   ```

3. From `deploy/terraform`, check both public health routes.

   ```sh
   curl -fsS "$(terraform output -raw board_url)/health"
   curl -fsS "$(terraform output -raw hub_url)/health"
   ```

**You should see** two HTTPS URLs and successful health responses. The Compose services expose the board and hub APIs. They do not open an exam folder or run the separate AWS key-release test.

**Common problem** The first boot takes time to build images and obtain certificates. If health checks still fail after a few minutes, read the EC2 console output. [Compose HTTPS, first-boot checks and clean-up](../deploy/README.md)

## Just try it on one laptop

**You need** a Linux laptop with `uv` and the repository. This demo shares one computer across all roles. The full walkthrough defaults to the file check and uses local pages without accounts.

1. Install the existing dependencies and start the sample web demo.

   ```sh
   uv sync --locked
   uv run --offline python -m ghostpaper.demo
   ```

2. Open <http://127.0.0.1:8090> and inspect the release, exam and log examples.
3. To act as each role and send your own signed answers, follow [Run one exam](../README.md#run-one-exam). For a scripted run with only loopback available, see the [network-off test](testing.md#where-it-has-run-and-how-it-was-tested).

**You should see** a working sample release and an accepted upload. On the Exam page, **Show edited upload** shows the rejection of an altered sheet.

**Common problem** If port 8090 is busy, run `uv run --offline python -m ghostpaper.demo --port 8091` and open <http://127.0.0.1:8091>. [Demo guide](demo.md)
