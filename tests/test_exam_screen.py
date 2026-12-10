"""Check the exam screen's window rules and image settings without starting the image."""

import importlib.util
import socket
from configparser import ConfigParser
from pathlib import Path

import pytest

OS = Path(__file__).resolve().parents[1] / "os"
PROFILE = OS / "mkosi.profiles/screen"
EXTRA = PROFILE / "mkosi.extra"
SYSTEM = EXTRA / "usr/lib/systemd/system"

STATUS = "CapEff: 00000000\nCapBnd: 00000000\nNoNewPrivs: 1\n"


@pytest.fixture(scope="module")
def screen():
    spec = importlib.util.spec_from_file_location("screen", EXTRA / "usr/lib/ghostpaper/screen.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # the display libraries load only when the window opens
    return module


@pytest.mark.parametrize(
    "uri",
    [
        b"file:///etc/passwd",
        b"https://127.0.0.1:8002/",
        b"http://127.0.0.1:8003/",
        b"http://10.0.2.100:8001/",
        b"http://127.0.0.1:8002/submit",
        None,
    ],
)
def test_only_the_exam_page_opens(screen, uri):
    new_window = 1
    page = screen.PAGE.encode()
    assert screen.allowed(screen.NAVIGATION, page)
    assert not screen.allowed(new_window, page)
    assert not screen.allowed(screen.NAVIGATION, uri)


def test_window_check(screen, tmp_path):
    tpm = tmp_path / "tpm0"
    tpm.touch()
    status_path = tmp_path / "status"
    status_path.write_text(STATUS)
    status = "CapEff: 1\nCapBnd: f\nNoNewPrivs: 0\n"
    with socket.socket() as hub:
        hub.bind(("127.0.0.1", 0))
        address = hub.getsockname()
        assert (
            screen.problems(uid=1000, status_path=status_path, tpm_paths=(tmp_path / "missing",), hub=address)
            == []
        )
        hub.listen()
        issues = screen.problems(uid=0, status=status, tpm_paths=(tpm,), hub=address)
    assert issues == [
        "running as root",
        "unexpected CapEff",
        "unexpected CapBnd",
        "unexpected NoNewPrivs",
        f"can open {tpm}",
        f"can reach hub {address[0]}:{address[1]}",
    ]


def config(path):
    parsed = ConfigParser(interpolation=None, strict=False)
    parsed.optionxform = str
    with path.open() as source:
        parsed.read_file(source)
    return parsed


def test_image_config(screen):
    svc = config(SYSTEM / "ghostpaper-screen.service")
    assert svc["Unit"]["Wants"].split() == ["systemd-logind.service", "dbus.socket"]
    assert svc["Unit"]["Conflicts"] == "getty@tty1.service"
    assert set(svc["Unit"]["After"].split()) == {
        "systemd-logind.service",
        "dbus.socket",
        "systemd-user-sessions.service",
        "ghostpaper-terminal.service",
        "getty@tty1.service",
    }
    assert svc["Install"]["WantedBy"] == "multi-user.target"
    service = svc["Service"]
    assert dict(service) == {
        "User": "exam",
        "PAMName": "ghostpaper-screen",
        "TTYPath": "/dev/tty1",
        "TTYReset": "yes",
        "TTYVHangup": "yes",
        "TTYVTDisallocate": "yes",
        "StandardInput": "tty-fail",
        "StandardOutput": "journal+console",
        "StandardError": "journal+console",
        "UtmpIdentifier": "tty1",
        "UtmpMode": "user",
        "Restart": "always",
        "RestartSec": "1",
        "WorkingDirectory": "/usr/lib/ghostpaper",
        "CapabilityBoundingSet": "",
        "AmbientCapabilities": "",
        "NoNewPrivileges": "yes",
        "ProtectSystem": "strict",
        "ProtectHome": "yes",
        "PrivateTmp": "yes",
        "InaccessiblePaths": "-/dev/tpm0 -/dev/tpmrm0",
        "RuntimeDirectory": "ghostpaper-screen",
        "RuntimeDirectoryMode": "0700",
        "Environment": "WLR_RENDERER=pixman LIBGL_ALWAYS_SOFTWARE=1 GSK_RENDERER=cairo "
        "WEBKIT_DISABLE_DMABUF_RENDERER=1 GTK_A11Y=none",
        "ExecStart": "/usr/bin/env XDG_RUNTIME_DIR=/run/ghostpaper-screen HOME=/run/ghostpaper-screen "
        "/usr/bin/cage -- /usr/bin/python3 -B /usr/lib/ghostpaper/screen.py",
    }
    assert dict(config(SYSTEM / "user-.slice.d/50-ghostpaper.conf")["Slice"]) == {
        "IPAddressDeny": "any",
        "IPAddressAllow": "localhost",
    }
    terminal_path = OS / "mkosi.extra/usr/lib/systemd/system/ghostpaper-terminal.service"
    command = config(terminal_path)["Service"]["ExecStart"]
    assert command.split()[-2] == f"{screen.HUB[0]}:{screen.HUB[1]}"
    override = config(SYSTEM / "ghostpaper-terminal.service.d/screen.conf")
    assert dict(override["Unit"]) == {"SuccessAction": "none", "FailureAction": "none"}
    assert dict(override["Service"]) == {
        "Type": "exec",
        "ExecStart": command.removesuffix(" --demo"),
        "Restart": "on-failure",
        "RestartSec": "1",
    }
    preset = EXTRA / "usr/lib/systemd/system-preset/00-ghostpaper-screen.preset"
    assert preset.name < "00-ghostpaper.preset"
    assert preset.read_text().splitlines() == [
        "enable ghostpaper-screen.service",
        "enable dbus-broker.service",
        "enable dbus.socket",
    ]
    assert (EXTRA / "etc/systemd/system/ctrl-alt-del.target").readlink() == Path("/dev/null")


def test_profile_is_opt_in():
    profile = config(PROFILE / "mkosi.conf")
    assert profile["Output"]["ImageId"] == "ghostpaper-terminal-screen"
    assert profile["Build"]["CacheKey"] == "&d~&r~&a~&I~screen"
    packages = {"cage", "webkitgtk6.0", "python3-gobject", "dejavu-sans-fonts", "systemd-pam"}
    assert set(profile["Content"]["Packages"].split()) == packages
    for other in (OS, OS / "mkosi.profiles/modified"):
        settings = config(other / "mkosi.conf")
        assert not packages.intersection(settings.get("Content", "Packages", fallback="").split())
        assert "screen" not in (other / "mkosi.conf").read_text()
        assert not list((other / "mkosi.extra").rglob("*screen*"))
