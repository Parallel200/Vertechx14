"""Boot the exam screen image in QEMU, try to leave the exam, submit it, and save screenshots.

Build the screen images first (see os/README.md). Needs the same tools as demo_verified_boot.py. Keys and
mouse events are sent into the virtual machine, so no window opens on the host.
"""

import argparse
import json
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import demo_verified_boot as verified
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_der_public_key

from ghostpaper.hub.app import app
from ghostpaper.hub.serve import serve
from ghostpaper.hub.terminals import BootGate
from ghostpaper.integrity.close_record import verify_record
from ghostpaper.sealing.keys import generate_board_key
from ghostpaper.sealing.terminals import approve_boot
from ghostpaper.terminal.tpm import terminal_id

CHECK = "WINDOW CHECK PASSED"
SHOWN, REFUSED = "EXAM SCREEN SHOWN", "EXAM SCREEN REFUSED (403)"
SETTLE_SECONDS = 1.5  # time for the picture to change after an input
ESCAPES = {"alt-f4": ("alt", "f4"), "ctrl-alt-f2": ("ctrl", "alt", "f2"), "right-click": ()}


class Screen:
    """QEMU's control socket: send keys and mouse clicks, and save what the display shows."""

    def __init__(self, path: Path, shots: Path) -> None:
        self.shots = shots
        self._socket = socket.socket(socket.AF_UNIX)
        self._socket.settimeout(10)
        self._socket.connect(str(path))
        self._stream = self._socket.makefile("rwb")
        self._stream.readline()  # greeting
        self.call("qmp_capabilities")

    def call(self, command: str, **arguments: object) -> None:
        self._stream.write(json.dumps({"execute": command, "arguments": arguments}).encode() + b"\n")
        self._stream.flush()
        for line in self._stream:
            reply = json.loads(line)
            if "error" in reply:
                raise RuntimeError(f"{command}: {reply['error']['desc']}")
            if "return" in reply:
                return

    def press(self, *keys: str) -> None:
        self.call("send-key", keys=[{"type": "qcode", "data": key} for key in keys])
        time.sleep(SETTLE_SECONDS)

    def mouse(self, kind: str, *events: dict[str, object]) -> None:
        self.call("input-send-event", events=[{"type": kind, "data": event} for event in events])
        time.sleep(SETTLE_SECONDS)

    def click(self, button: str) -> None:
        self.mouse("btn", {"button": button, "down": True})
        self.mouse("btn", {"button": button, "down": False})

    def shot(self, name: str) -> bytes:
        path = self.shots / f"{name}.png"
        self.call("screendump", filename=str(path), format="png")
        return path.read_bytes()

    def still_shot(self, name: str) -> bytes:
        """Wait until the picture stays the same for a while. The scroll bar fades out only after a pause."""
        pictures = [self.shot(name)]
        for _ in range(20):
            time.sleep(SETTLE_SECONDS)
            pictures.append(self.shot(name))
            if pictures[-4:] == pictures[-1:] * 4:
                return pictures[-1]
        raise RuntimeError("the display keeps changing")


@contextmanager
def boot(work: Path, disk: Path, hub: str, shots: Path):
    """Boot `disk` on the enrolled terminal and yield its display and a function that waits for output."""
    overlay, console, control_socket = work / "disk.qcow2", work / "console.log", work / "qmp.sock"
    for old in (overlay, console, control_socket):
        old.unlink(missing_ok=True)
    verified.run("qemu-img", "create", "-f", "qcow2", "-b", disk, "-F", "raw", overlay)
    code = verified.FIRMWARE / "OVMF_CODE_4M.secboot.qcow2"
    network = f"user,id=lan,restrict=on,guestfwd=tcp:10.0.2.100:8001-cmd:socat - TCP:{hub}"
    with verified.software_tpm(work) as control:
        command = ["qemu-system-x86_64", "-machine", "q35,smm=on,accel=kvm", "-cpu", "host", "-m", "2048"]
        command += ["-smp", "2", "-nodefaults", "-display", "none", "-serial", f"file:{console}"]
        command += ["-global", "driver=cfi.pflash01,property=secure,value=on"]
        command += ["-drive", f"if=pflash,unit=0,format=qcow2,readonly=on,file={code}"]
        command += ["-drive", f"if=pflash,unit=1,format=qcow2,file={work / 'firmware-vars.qcow2'}"]
        command += ["-drive", f"if=virtio,format=qcow2,file={overlay}"]
        command += ["-chardev", f"socket,id=tpm,path={control}", "-tpmdev", "emulator,id=tpm0,chardev=tpm"]
        command += ["-device", "tpm-crb,tpmdev=tpm0", "-netdev", network]
        command += ["-device", "virtio-net-pci,netdev=lan", "-device", "virtio-rng-pci"]
        command += ["-device", "VGA,edid=on,xres=1920,yres=1080", "-device", "virtio-keyboard-pci"]
        command += ["-device", "virtio-tablet-pci", "-qmp", f"unix:{control_socket},server=on,wait=off"]
        process = subprocess.Popen(command)  # noqa: S603
        deadline = time.monotonic() + verified.BOOT_SECONDS

        def wait_for(*words: str) -> str:
            while True:
                text = console.read_text(errors="replace") if console.exists() else ""
                if all(word in text for word in words):
                    return text
                if process.poll() is not None or time.monotonic() > deadline:
                    print(text[-6000:])
                    raise RuntimeError(f"the terminal did not report {words}")
                time.sleep(0.2)

        try:
            while not control_socket.exists() and process.poll() is None:
                time.sleep(0.05)
            yield Screen(control_socket, shots), wait_for
        finally:
            process.kill()
            process.wait()


def try_to_leave(screen: Screen) -> None:
    """Send each escape attempt and require that the picture stays exactly the same."""
    screen.mouse("abs", {"axis": "x", "value": 16000}, {"axis": "y", "value": 12000})
    screen.click("left")  # any click on the page takes the focus ring off the answer, so do that first
    before = screen.still_shot("2-before-escapes")
    for number, (name, keys) in enumerate(ESCAPES.items(), start=3):
        if keys:
            screen.press(*keys)
        else:
            screen.click("right")
        if screen.shot(f"{number}-after-{name}") != before:
            raise RuntimeError(f"the screen changed after {name}")
        print(f"   {name}: nothing changed")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path, help="keep the screenshots in this directory")
    parser.add_argument("--images", type=Path, default=verified.IMAGES, help="directory of the built images")
    args = parser.parse_args()
    approved = args.images / "ghostpaper-terminal-screen.raw"
    changed = args.images / "ghostpaper-terminal-screen-modified.raw"
    for path in (approved, changed, verified.CERTIFICATES / "hub.pem"):
        if not path.exists():
            sys.exit(f"{path} is missing; see os/README.md")
    with TemporaryDirectory() as temporary, serve(app, certificates=verified.CERTIFICATES) as hub:
        work = Path(temporary)
        shots = args.screenshots or work
        shots.mkdir(parents=True, exist_ok=True)
        key = verified.enrol(work)
        terminals = {terminal_id(key): load_der_public_key(key)}
        hub_key = Ed25519PrivateKey.generate()
        session = app.state.exam = verified.start_exam(work / "answers.sqlite", hub_key)

        print("0. Reference boot of the approved screen image", flush=True)
        reference = app.state.terminal_gate = verified.ReferenceGate(terminals)
        with boot(work, approved, hub, work) as (_, wait_for):
            wait_for(REFUSED)  # the hub only records the measurement
        board_key = generate_board_key()
        approval = approve_boot(reference.digest, board_key)
        app.state.terminal_gate = BootGate(board_key.public_key(), approval, terminals)
        print(f"   board approved boot measurement {approval['pcr_digest'][:16]}...")

        print("\n1. Approved image", flush=True)
        with boot(work, approved, hub, shots) as (screen, wait_for):
            wait_for(CHECK, SHOWN)
            time.sleep(SETTLE_SECONDS)
            page = screen.shot("1-exam")
            screen.press("tab")
            screen.press("spc")  # choose the first option of question 1
            try_to_leave(screen)
            screen.press("tab")  # back to the chosen answer, where Enter submits the form
            screen.press("ret")
            confirm = screen.shot("6-confirm")
            screen.press("ret")
            submitted = screen.shot("7-submitted")
            console = wait_for(SHOWN)
            verified.show(console, "WINDOW CHECK", "EXAM SCREEN")
        if console.count(CHECK) != 1 or len({page, confirm, submitted}) != 3:
            raise RuntimeError("the exam window restarted or did not react")

        print("\n2. Changed image: one line added to the client", flush=True)
        with boot(work, changed, hub, shots) as (screen, wait_for):
            console = wait_for(CHECK, REFUSED)
            time.sleep(SETTLE_SECONDS)
            screen.shot("8-changed-image-refused")
            verified.show(console, "WINDOW CHECK", "EXAM SCREEN")

        sheets = verify_record(session.close(), hub_key.public_key()).count
        print(f"\nHub closed the exam: {sheets} signed sheet")
    passed = sheets == 1 and SHOWN not in console
    print(f"\n{'All results as expected' if passed else 'UNEXPECTED RESULT'}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
