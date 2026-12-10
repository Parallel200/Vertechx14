"""Prove a verified boot to the hub with a TPM quote. Needs tpm2-tools."""

import subprocess
from hashlib import sha256
from pathlib import Path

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


def quote(work: Path, data: bytes) -> tuple[bytes, bytes]:
    """Return the TPM's signed statement of the boot measurements and `data`, and its signature."""
    pcrs = "sha256:" + ",".join(map(str, PCRS))
    _tpm2(
        work,
        "quote",
        *("-c", "key.ctx", "-l", pcrs, "-q", data.hex(), "-g", "sha256"),
        *("-m", "quote.msg", "-s", "quote.sig", "-f", "plain"),
    )
    return (work / "quote.msg").read_bytes(), (work / "quote.sig").read_bytes()


def quoted_data(nonce: bytes, signing_key: bytes) -> bytes:
    """Tie the answer sheet key made at this boot to the hub's challenge."""
    return sha256(nonce + signing_key).digest()
