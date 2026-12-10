"""Boot the terminal image in QEMU and let the hub decide from its TPM quote.

Build both images first (see os/README.md). Needs KVM, QEMU, OVMF, swtpm, tpm2-tools and socat.
"""

import mmap
import os
import subprocess
import sys
import time
from collections.abc import Mapping
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePublicKey
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_der_public_key

from ghostpaper.bank import make_bank
from ghostpaper.exam_paper import encode_paper
from ghostpaper.hub.app import app
from ghostpaper.hub.exam import ExamSession
from ghostpaper.hub.quotes import verify_quote
from ghostpaper.hub.serve import serve
from ghostpaper.hub.terminals import BootGate, ChallengeGate
from ghostpaper.integrity.close_record import verify_record
from ghostpaper.profile import load_profile
from ghostpaper.sealing.keys import generate_board_key
from ghostpaper.sealing.terminals import approve_boot
from ghostpaper.terminal.tpm import load_key, quoted_data, terminal_id

OS = Path(__file__).resolve().parent.parent / "os"
CERTIFICATES = OS / "tls"
IMAGES = OS / "mkosi.output"
APPROVED = IMAGES / "ghostpaper-terminal.raw"
MODIFIED = IMAGES / "ghostpaper-terminal-modified.raw"
FIRMWARE = Path("/usr/share/edk2/ovmf")
BOOT_SECONDS = 180
SLOT, CENTRE = 1, 42


class ReferenceGate(BootGate):
    """Record the boot measurements of the first, trusted boot. Never serves a paper."""

    digest = b""

    def __init__(self, terminals: Mapping[str, EllipticCurvePublicKey]) -> None:
        ChallengeGate.__init__(self, terminals)  # there is no approved boot yet

    def check(
        self, terminal_id: str, nonce: bytes, measurement: bytes, signature: bytes, signing_key: bytes
    ) -> None:
        key = self.use_challenge(terminal_id, nonce)
        self.digest = verify_quote(key, quoted_data(nonce, signing_key), measurement, signature)
        raise ValueError("reference boot recorded")


def run(*command: object) -> None:
    subprocess.run([str(part) for part in command], check=True, capture_output=True)  # noqa: S603


@contextmanager
def software_tpm(work: Path, *options: str):
    """Run the terminal's software TPM. Its state, and so its key, survives between boots."""
    control = work / "tpm.sock.ctrl"  # tpm2-tools expects "<socket>.ctrl"
    command = ["swtpm", "socket", "--tpm2", "--tpmstate", f"dir={work / 'tpm'}"]
    command += ["--ctrl", f"type=unixio,path={control}", *options]
    with (work / "swtpm.log").open("a") as log:
        process = subprocess.Popen(command, stdout=log, stderr=log)  # noqa: S603
    try:
        deadline = time.monotonic() + 10
        while not control.exists():
            if process.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("swtpm did not start")
            time.sleep(0.05)
        yield control
    finally:
        process.terminate()
        process.wait()
        control.unlink(missing_ok=True)


def enrol(work: Path) -> bytes:
    """Create the terminal's TPM and firmware state and return its public attestation key."""
    (work / "tpm").mkdir()
    run("swtpm_setup", "--tpm2", "--tpmstate", work / "tpm", "--pcr-banks", "sha256")
    run("cp", FIRMWARE / "OVMF_VARS_4M.qcow2", work / "firmware-vars.qcow2")
    server = work / "tpm.sock"
    with software_tpm(work, "--server", f"type=unixio,path={server}", "--flags", "startup-clear"):
        os.environ["TPM2TOOLS_TCTI"] = f"swtpm:path={server}"
        return load_key(work)


def boot(work: Path, disk: Path, hub: str) -> str:
    """Boot `disk` on the enrolled terminal until it powers off and return its console output."""
    overlay, console = work / "disk.qcow2", work / "console.log"
    overlay.unlink(missing_ok=True)
    disk_format = "qcow2" if disk.suffix == ".qcow2" else "raw"
    run("qemu-img", "create", "-f", "qcow2", "-b", disk, "-F", disk_format, overlay)
    code = FIRMWARE / "OVMF_CODE_4M.secboot.qcow2"
    # restrict=on cuts the terminal off from everything except the one forwarded hub address.
    network = f"user,id=lan,restrict=on,guestfwd=tcp:10.0.2.100:8001-cmd:socat - TCP:{hub}"
    with software_tpm(work) as control:
        command = ["qemu-system-x86_64", "-machine", "q35,smm=on,accel=kvm", "-cpu", "host", "-m", "2048"]
        command += ["-smp", "2", "-nodefaults", "-display", "none", "-serial", f"file:{console}"]
        command += ["-global", "driver=cfi.pflash01,property=secure,value=on"]
        command += ["-drive", f"if=pflash,unit=0,format=qcow2,readonly=on,file={code}"]
        command += ["-drive", f"if=pflash,unit=1,format=qcow2,file={work / 'firmware-vars.qcow2'}"]
        command += ["-drive", f"if=virtio,format=qcow2,file={overlay}"]
        command += ["-chardev", f"socket,id=tpm,path={control}", "-tpmdev", "emulator,id=tpm0,chardev=tpm"]
        command += ["-device", "tpm-crb,tpmdev=tpm0", "-netdev", network]
        command += ["-device", "virtio-net-pci,netdev=lan", "-device", "virtio-rng-pci"]
        try:
            subprocess.run(command, check=True, timeout=BOOT_SECONDS)  # noqa: S603
        except subprocess.TimeoutExpired:
            print(f"   (stopped after {BOOT_SECONDS} seconds)")
    return console.read_text(errors="replace")


def show(console: str, *words: str) -> None:
    for line in dict.fromkeys(line.strip() for line in console.splitlines()):
        if any(word in line for word in words):
            print(f"   {line}")


def change_one_byte(work: Path) -> Path:
    """Copy-on-write copy of the approved disk with one byte of the terminal client changed."""
    disk = work / "changed.qcow2"
    with APPROVED.open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as content:
        position = content.find(b"Prove a verified boot to the hub")
    if position < 0:
        raise RuntimeError("terminal client not found in the image")
    run("qemu-img", "create", "-f", "qcow2", "-b", APPROVED, "-F", "raw", disk)
    run("qemu-io", "-f", "qcow2", "-c", f"write -P 0x70 {position} 1", disk)
    return disk


def start_exam(database: Path, hub_key: Ed25519PrivateKey) -> ExamSession:
    """Open the exam with no terminal registered; only a verified boot registers one."""
    profile = load_profile()
    bank = make_bank(0, profile)
    topics = range(profile.bank.topics)
    qids = [q.qid for topic in topics for q in bank.by_topic(topic)[: profile.paper.per_topic]]
    paper = encode_paper(bank, "P0042", 1, qids)
    return ExamSession(
        database, exam=profile.exam.id, slot=SLOT, centre=CENTRE, paper=paper, terminals={}, hub_key=hub_key
    )


def main() -> int:
    for name in ("board-ca.pem", "hub.pem", "hub.key"):
        if not (CERTIFICATES / name).is_file():
            sys.exit(
                f"os/tls/{name} is missing. See os/README.md to create certificates and build the images."
            )
    for image in (APPROVED, MODIFIED):
        if not image.exists():
            sys.exit(f"{image} is missing; build it first (see os/README.md)")
    with TemporaryDirectory() as temporary, serve(app, certificates=CERTIFICATES) as hub:
        work = Path(temporary)
        key = enrol(work)
        terminals = {terminal_id(key): load_der_public_key(key)}
        hub_key = Ed25519PrivateKey.generate()
        session = app.state.exam = start_exam(work / "answers.sqlite", hub_key)

        print("0. Reference boot of the approved image")
        reference = app.state.terminal_gate = ReferenceGate(terminals)
        console = boot(work, APPROVED, hub)
        if not reference.digest:
            print(console[-6000:])
            sys.exit("the reference boot did not produce a quote")
        board_key = generate_board_key()
        approval = approve_boot(reference.digest, board_key)
        app.state.terminal_gate = BootGate(board_key.public_key(), approval, terminals)
        print(f"   board approved boot measurement {approval['pcr_digest'][:16]}...")

        results = []
        for title, disk in (
            ("1. Approved image", APPROVED),
            ("2. Same terminal, rebuilt image with one line added to the client", MODIFIED),
            ("3. Approved image with one byte changed on the disk", change_one_byte(work)),
        ):
            print(f"\n{title}", flush=True)
            console = boot(work, disk, hub)
            show(console, "EXAM PAGE", "SHEET", "REFUSED", "data block", "Secure boot")
            results.append(("SHEET ACCEPTED" in console, "REFUSED (403)" in console, "corrupted" in console))
        sheets = verify_record(session.close(), hub_key.public_key()).count
        print(f"\nHub closed the exam: {sheets} signed sheet")

    expected = [(True, False, False), (False, True, False), (False, False, True)]
    passed = results == expected and sheets == 1
    print(f"\n{'All three results as expected' if passed else f'UNEXPECTED RESULT: {results}'}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
