"""Set up a small exam, then use only its files, as each holder, centre and the board would."""

import json
import subprocess
import sys
from datetime import UTC, datetime
from shutil import copytree

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostpaper.board.keys import KeyRegistry
from ghostpaper.exam_folder import CONTINGENCY_SLOT, MAIN_SLOT, load_board, load_centre, load_holders
from ghostpaper.hub.terminals import TerminalGate
from ghostpaper.integrity.commitment import prove, verify_assignment
from ghostpaper.integrity.translog import TransparencyLog
from ghostpaper.profile import load_profile
from ghostpaper.release.code import encode_code
from ghostpaper.release.shares import combine, encode_shares
from ghostpaper.release.unlock import unlock, unlock_with_code
from ghostpaper.sealing.pinwrap import open_device_key
from ghostpaper.setup import setup

STARTS_AT = datetime(2026, 12, 20, 10, tzinfo=UTC)


@pytest.fixture(scope="module")
def exam(tmp_path_factory):
    folder = tmp_path_factory.mktemp("setup") / "exam"
    return folder, setup(folder, centres=3, candidates=2, starts_at=STARTS_AT)


def quorum(folder, slot, trustees=3):
    holders = load_holders(folder)
    assert [holder.name for holder in holders][::5] == ["trustee-1", "time-service-1"]
    return [holder.shares[slot] for holder in holders[:trustees] + holders[5:7]]


def test_candidate_private_keys_are_outside_centre_folders(exam):
    folder, _ = exam
    centres = folder / "centres"
    private_keys = {path: path.read_bytes() for path in (folder / "terminals").rglob("*.key")}
    assert len(private_keys) == 6
    public_keys = {}
    for path, raw in private_keys.items():
        public_path = centres / path.parent.name / "terminals" / path.with_suffix(".pub").name
        public_keys[public_path] = Ed25519PrivateKey.from_private_bytes(raw).public_key().public_bytes_raw()
    assert {path: path.read_bytes() for path in centres.glob("*/terminals/*.pub")} == public_keys
    for path in centres.rglob("*"):
        if path.is_file():
            contents = path.read_bytes()
            assert all(raw not in contents for raw in private_keys.values()), path


def test_reloaded_centre_still_waits_after_wrong_pins(exam, tmp_path):
    folder, pins = exam
    copy = copytree(folder / "centres" / "C001", tmp_path / "C001")
    message = encode_shares(quorum(folder, MAIN_SLOT), exam="VTX14", slot=MAIN_SLOT, profile=load_profile())

    def attempt():
        centre = load_centre(copy)
        package, manifest = centre.packages[MAIN_SLOT], centre.manifests[MAIN_SLOT]
        unlock(package, manifest, [message], profile=load_profile(), hub=centre.hub, pins=pins["C001"][::-1])

    for _ in range(3):
        with pytest.raises(ValueError, match="PIN verification failed"):
            attempt()
    with pytest.raises(ValueError, match="try again in"):
        attempt()


@pytest.mark.parametrize("slot", [MAIN_SLOT, CONTINGENCY_SLOT])
def test_released_shares_open_each_centres_own_paper(exam, slot):
    folder, pins = exam
    profile, board = load_profile(), load_board(folder)
    shares = quorum(folder, slot)
    message = encode_shares(shares, exam=board.info.exam, slot=slot, profile=profile)
    code = encode_code(
        combine(shares, board.share_hashes[slot], board.info.exam, slot, profile), board.info.exam, slot
    )
    assert (len(message), len(code)) == (92, 23)
    opened = []
    for label in ("C001", "C002", "C003"):
        centre = load_centre(folder / "centres" / label)
        package, manifest = centre.packages[slot], centre.manifests[slot]
        paper = unlock(package, manifest, [message], profile=profile, hub=centre.hub, pins=pins[label])
        assert unlock_with_code(package, manifest, code, hub=centre.hub, pins=pins[label]) == paper
        opened.append(json.loads(paper)["paper_id"])
        with pytest.raises(ValueError, match="PIN"):
            unlock(package, manifest, [message], profile=profile, hub=centre.hub, pins=pins[label][::-1])
    if slot == MAIN_SLOT:
        assert opened == [row["paper_id"] for row in board.assignments]
    else:
        assert all(label in board.contingency[paper] for label, paper in zip(pins, opened, strict=True))


def test_two_trustees_are_not_enough(exam):
    folder, _ = exam
    board = load_board(folder)
    with pytest.raises(ValueError, match="need at least 3 trustee"):
        combine(
            quorum(folder, MAIN_SLOT, trustees=2),
            board.share_hashes[MAIN_SLOT],
            board.info.exam,
            MAIN_SLOT,
            load_profile(),
        )


def test_board_files_match_the_centres(exam):
    folder, _ = exam
    board, registry = load_board(folder), KeyRegistry.load(folder / "board" / "keys.json")
    assert board.info == load_centre(folder / "centres" / "C002").info
    assert board.info.starts_at == STARTS_AT
    for label in ("C001", "C002", "C003"):
        centre = load_centre(folder / "centres" / label)
        assert registry.hubs[label] == centre.hub_key.public_key()
        assert list(centre.terminals) == [f"{label}-001", f"{label}-002"]
        assert all(registry.terminals[name] == key for name, key in centre.terminals.items())
        TerminalGate(centre.hub.board_pub, centre.terminal_manifest, centre.terminals)
    index, proof = prove(board.commitment, "C002")
    paper = next(p for p in board.papers if p["paper_id"] == board.assignments[1]["paper_id"])
    salt = board.commitment.leaves[index][3]
    assert verify_assignment(
        board.commitment.root, board.commitment.size, "C002", paper, 1, salt, index, proof
    )
    assert TransparencyLog(board.translog).size == 1 + 2 * 3


def test_pins_and_answers_are_not_stored(exam):
    folder, pins = exam
    for path in folder.rglob("*"):
        if path.is_file() and path.suffix in {".json", ".jsonl"}:
            text = path.read_text()
            assert not any(f'"{pin}"' in text for pair in pins.values() for pin in pair)
    centre_files = [path for path in (folder / "centres").rglob("*.json") if path.name != "keys.json"]
    assert not any(
        '"answer"' in path.read_text() or '"questions"' in path.read_text() for path in centre_files
    )


def test_centre_stores_only_the_sealed_device_key(exam):
    folder, pins = exam
    for label, pair in pins.items():
        centre = load_centre(folder / "centres" / label)
        assert not (centre.path / "device.key").exists()
        assert not (centre.path / "pins.json").exists()
        key = open_device_key(centre.hub.sealed_device_key, pair, centre.hub.centre)
        assert key.private_bytes_raw().hex() not in (centre.path / "device-key.json").read_text()


def test_two_exams_have_different_papers(exam, tmp_path):
    setup(tmp_path / "other", centres=3, candidates=1, starts_at=STARTS_AT)
    assert load_board(tmp_path / "other").papers != load_board(exam[0]).papers


def test_existing_or_failed_setup_leaves_files_alone(exam, tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="already exists"):
        setup(exam[0], centres=1, candidates=1, starts_at=STARTS_AT)

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("ghostpaper.setup.seal", fail)
    with pytest.raises(OSError, match="disk full"):
        setup(tmp_path / "exam", centres=1, candidates=1, starts_at=STARTS_AT)
    assert list(tmp_path.iterdir()) == []


def test_command(tmp_path):
    command = [sys.executable, "-m", "ghostpaper.setup", tmp_path / "exam", "--centres", "1"]
    run = subprocess.run([*command, "--start", "2026-12-20T10:00+05:30"], capture_output=True, text=True)  # noqa: S603
    assert run.returncode == 0, run.stderr
    assert "pin-slips" in run.stdout and "2026-12-20" in run.stdout
    for slip in (tmp_path / "exam" / "pin-slips").iterdir():
        assert slip.read_text().split("PIN ")[1].strip() not in run.stdout
    assert (tmp_path / "exam" / "board" / "board.key").stat().st_mode & 0o077 == 0
    assert subprocess.run(command, capture_output=True).returncode == 1  # noqa: S603
