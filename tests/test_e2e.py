"""The end-to-end script must pass, with the network off wherever the system allows it."""

import shutil
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def can_disable_network():
    unshare = shutil.which("unshare")
    command = [unshare, "--user", "--map-root-user", "--net", "ip", "link", "set", "lo", "up"]
    return bool(unshare) and subprocess.run(command, capture_output=True).returncode == 0  # noqa: S603


def test_end_to_end():
    command = [SCRIPTS / "e2e.sh"] if can_disable_network() else [sys.executable, SCRIPTS / "e2e.py"]
    result = subprocess.run(command, capture_output=True, text=True, timeout=120)  # noqa: S603
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.endswith("All steps passed.\n")
