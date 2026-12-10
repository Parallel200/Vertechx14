"""Prove a verified boot to the hub with a TPM quote and fetch the paper.

Runs in the terminal image as `python3 -B -m ghostpaper.terminal.tpm` and needs tpm2-tools.
"""

import argparse
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from ghostpaper.terminal.client import post

# 4: boot loader and kernel image, 7: Secure Boot keys, 11: unified kernel image and boot phases,
# 12 and 13: command line overrides, credentials and system extensions (none are expected).
PCRS = (4, 7, 11, 12, 13)
KEY_ATTRIBUTES = "fixedtpm|fixedparent|sensitivedataorigin|userwithauth|restricted|sign"


def _tpm2(work: Path, tool: str, *args: str) -> None:
    subprocess.run([f"tpm2_{tool}", *args], cwd=work, check=True, stdout=subprocess.DEVNULL)  # noqa: S603


def load_key(work: Path) -> bytes:
    """Recreate the attestation key and return its public part (DER).

    The TPM derives the same key from its own seed every time, so the read-only image stores nothing.
    """
    _tpm2(
        work,
        "createprimary",
        *("-C", "o", "-g", "sha256", "-G", "ecc256:ecdsa-sha256:null"),
        *("-a", KEY_ATTRIBUTES, "-c", "key.ctx"),
    )
    _tpm2(work, "readpublic", "-c", "key.ctx", "-f", "der", "-o", "key.der")
    return (work / "key.der").read_bytes()


def terminal_id(public_key: bytes) -> str:
    return sha256(public_key).hexdigest()[:16]


def quote(work: Path, nonce: bytes) -> tuple[bytes, bytes]:
    """Return the TPM's signed statement of the boot measurements and its signature."""
    pcrs = "sha256:" + ",".join(map(str, PCRS))
    _tpm2(
        work,
        "quote",
        *("-c", "key.ctx", "-l", pcrs, "-q", nonce.hex(), "-g", "sha256"),
        *("-m", "quote.msg", "-s", "quote.sig", "-f", "plain"),
    )
    return (work / "quote.msg").read_bytes(), (work / "quote.sig").read_bytes()


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch the exam paper after a verified boot")
    parser.add_argument("--hub", required=True, help="host:port of the hub")
    hub = parser.parse_args().hub

    with TemporaryDirectory() as temporary:
        work = Path(temporary)
        identity = terminal_id(load_key(work))
        status, reply = post(hub, "/terminal/challenge", {"terminal_id": identity})
        if status == 200:
            message, signature = quote(work, bytes.fromhex(reply["nonce"]))
            body = {"terminal_id": identity, "nonce": reply["nonce"]}
            body |= {"measurement": message.hex(), "signature": signature.hex()}
            status, reply = post(hub, "/terminal/paper", body)
    if status != 200:
        print(f"REFUSED ({status}): {reply.get('detail')}")
        return 1
    print(f"PAPER RECEIVED: {reply['paper']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
