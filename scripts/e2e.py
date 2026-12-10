"""Run the exam loop end to end, from paper generation to a witnessed transparency checkpoint."""

import argparse
import json
import random
import shutil
import socket
import sys
from base64 import b64decode, b64encode
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory

from argon2 import PasswordHasher
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostpaper.attribution import LeakMatcher
from ghostpaper.bank import make_bank
from ghostpaper.board.app import app as board_app
from ghostpaper.exam_paper import encode_paper
from ghostpaper.generator import Generator, check
from ghostpaper.hub.app import app as hub_app
from ghostpaper.hub.exam import ExamSession
from ghostpaper.hub.serve import serve
from ghostpaper.hub.terminals import TerminalGate
from ghostpaper.integrity import canonical_json, commit, prove, verify_assignment
from ghostpaper.integrity.audit import AuditLog, read_events
from ghostpaper.integrity.close_record import verify_record
from ghostpaper.integrity.translog import (
    CheckpointPolicy,
    TransparencyLog,
    TrusteeRoster,
    Witness,
    sign_checkpoint,
    validate_roster,
    verify_checkpoint,
)
from ghostpaper.profile import load_profile
from ghostpaper.release.attempts import PinAttempts
from ghostpaper.release.shares import deal, encode_shares, publish_shares
from ghostpaper.release.unlock import HubState, unlock
from ghostpaper.sealing.keys import generate_board_key, generate_device_key
from ghostpaper.sealing.package import seal
from ghostpaper.sealing.terminals import approve_terminal
from ghostpaper.sealing.tls import write_certificates
from ghostpaper.terminal.client import hub_sender, post
from ghostpaper.terminal.exam import DIRECTORY, create_app

CENTRE, OTHER_CENTRE = 42, 43
SLOT = 1
CANDIDATE = "C042-001"
LEAKED_QUESTIONS = 14
PINS = ("1379", "8264")


def step(number: int, title: str) -> None:
    print(f"\n{number}. {title}")


def note(text: str) -> None:
    print(f"   {text}")


def refused(action: Callable[[], object], reason: str) -> None:
    """Require `action` to fail for the expected reason."""
    try:
        action()
    except ValueError as exc:
        if reason not in str(exc):
            raise
        note(f"refused: {exc}")
    else:
        raise AssertionError(f"expected a refusal: {reason}")


def run(work: Path) -> None:
    profile = load_profile()
    exam, release = profile.exam.id, profile.release
    translog = TransparencyLog(work / "translog.jsonl")
    hub_app.state.translog = board_app.state.translog = translog

    step(1, "Generate papers")
    bank = make_bank(0, profile)
    papers = Generator(bank, profile=profile).build()
    report = check(papers, bank, profile)
    assert report["passed"], report["failures"]
    note(f"{report['n_main']} main and {report['n_contingency']} contingency papers")
    note(f"fairness gate passed: score spread {max(report['spread_marks'].values())} marks")

    step(2, "Commit to the assignments")
    centres = range(1, profile.centres.count + 1)
    paper_of = dict(zip(centres, papers, strict=False))
    assignments = [
        {"centre_id": f"C{centre:03d}", "paper_id": paper["paper_id"], "version": 1}
        for centre, paper in paper_of.items()
    ]
    commitment = commit(assignments, papers, translog=translog)
    label = f"C{CENTRE:03d}"
    index, proof = prove(commitment, label)
    salt = commitment.leaves[index][3]

    def committed(paper: dict) -> bool:
        return verify_assignment(commitment.root, commitment.size, label, paper, 1, salt, index, proof)

    assert committed(paper_of[CENTRE])
    assert not committed(paper_of[OTHER_CENTRE])
    note(f"published root {commitment.root.hex()[:16]}... over {commitment.size} papers")
    note(f"proved centre {CENTRE} has {paper_of[CENTRE]['paper_id']}; another paper does not verify")

    step(3, "Seal one package per centre")
    board_key = generate_board_key()
    R, trustees, time_services, share_hashes = deal(profile, exam, SLOT)
    hasher = PasswordHasher()
    pin_hashes = (hasher.hash(PINS[0]), hasher.hash(PINS[1]))
    hubs, sealed = {}, {}
    for centre in (CENTRE, OTHER_CENTRE):
        device_key = generate_device_key()
        attempts = PinAttempts(work / f"pins-{centre}.sqlite", AuditLog(work / f"hub-{centre}.jsonl"))
        hubs[centre] = HubState(centre, device_key, board_key.public_key(), pin_hashes, attempts)
        sealed[centre] = seal(
            encode_paper(bank, paper_of[centre]["paper_id"], 1, paper_of[centre]["qids"]),
            R=R,
            device_pub=device_key.public_key(),
            exam=exam,
            slot=SLOT,
            centre=centre,
            version=1,
            board_key=board_key,
            share_hashes=share_hashes,
            translog=translog,
        )
    note(f"sealed for centres {', '.join(map(str, sealed))}")

    def open_at(hub: int, package_for: int, message: bytes) -> bytes:
        package, manifest = sealed[package_for]
        return unlock(
            package, manifest, [message], profile=profile, hub=hubs[hub], pins=PINS, translog=translog
        )

    threshold = release.trustee_threshold
    step(4, f"Release: {threshold} trustees and {release.time_service_threshold} time services")
    note(f"with {threshold - 1} trustees:")
    times = time_services[: release.time_service_threshold]
    short = encode_shares(trustees[: threshold - 1] + times, exam=exam, slot=SLOT, profile=profile)
    refused(lambda: open_at(CENTRE, CENTRE, short), f"at least {threshold} trustee")
    message = publish_shares(
        trustees[:threshold] + times, exam=exam, slot=SLOT, profile=profile, translog=translog
    )
    note(f"full quorum fits in one {len(message)}-byte message")

    step(5, "Unlock at the centre")
    note(f"centre {OTHER_CENTRE} tries centre {CENTRE}'s package:")
    refused(lambda: open_at(OTHER_CENTRE, CENTRE, message), "centre")
    paper = open_at(CENTRE, CENTRE, message)
    note(f"centre {CENTRE} opened its own paper ({len(paper)} bytes)")

    step(6, "Answer on a terminal")
    write_certificates(work)
    send = hub_sender(work / "board-ca.pem")
    terminal_key, hub_key = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    terminals = {CANDIDATE: terminal_key.public_key()}
    session = ExamSession(
        work / "answers.sqlite",
        exam=exam,
        slot=SLOT,
        centre=CENTRE,
        paper=paper,
        terminals=terminals,
        hub_key=hub_key,
        translog=translog,
    )
    manifest = approve_terminal(DIRECTORY, board_key)
    hub_app.state.terminal_gate = TerminalGate(board_key.public_key(), manifest, terminals)
    hub_app.state.exam = session
    modified = work / "terminal"
    shutil.copytree(DIRECTORY, modified)
    with (modified / "client.py").open("a") as file:
        file.write("# changed\n")
    answers = {"answers": dict.fromkeys(paper_of[CENTRE]["qids"], "A")}
    with serve(hub_app, certificates=work) as hub:
        with serve(create_app(CANDIDATE, terminal_key, hub, send=send, directory=modified)) as terminal:
            status, reply = post(terminal, "/submit", answers)
            assert (status, "approved manifest" in reply["detail"]) == (403, True), reply
            note(f"modified terminal refused: {reply['detail']}")
        with serve(create_app(CANDIDATE, terminal_key, hub, send=send)) as terminal:
            status, reply = post(terminal, "/submit", answers)
            assert status == 200, reply
            note(f"approved terminal submitted signed sheet {reply['sheet_hash'][:16]}...")
    note("The hub link uses TLS 1.3 and the terminal trusts only the board's CA certificate.")

    step(7, "Close the exam")
    record = session.close()
    fields = verify_record(record, hub_key.public_key())
    assert (len(record), fields.count) == (108, 1)
    note(f"signed close record: {len(record)} bytes, {fields.count} sheet")

    step(8, "Check the upload at the board")
    board_app.state.hub_keys = {label: hub_key.public_key()}
    board_app.state.terminal_keys = terminals
    board_app.state.slots = {SLOT}
    board_app.state.audit.path = work / "audit.jsonl"
    board_app.state.accepted.path = work / "accepted.sqlite"
    upload = session.export_upload()
    with serve(board_app) as board:
        status, reply = post(board, "/uploads", upload)
        assert (status, reply["accepted"]) == (200, True), reply
        note(f"accepted: {reply['reason']}")

        # The same upload with one answer changed, then changed and signed again after the close.
        entry = upload["sheets"][0]
        sheet = json.loads(b64decode(entry["sheet"]))
        edited_qid = paper_of[CENTRE]["qids"][0]
        sheet["answers"][edited_qid] = "B"
        edited = json.dumps(sheet, sort_keys=True, separators=(",", ":")).encode()
        signatures = {
            "one answer edited": entry["signature"],
            "edited and re-signed by the terminal": b64encode(terminal_key.sign(edited)).decode(),
        }
        entry["sheet"] = b64encode(edited).decode()
        for (change, signature), reason in zip(
            signatures.items(), ("invalid terminal signature", "Merkle root mismatch"), strict=True
        ):
            entry["signature"] = signature
            status, reply = post(board, "/uploads", upload)
            assert (status, reason in reply["reason"]) == (422, True), reply
            note(f"{change}:")
            note(f"refused: {reply['reason']}")
    events = read_events(work / "audit.jsonl")
    assert [event["accepted"] for event in events] == [True, False, False]
    note(f"{len(events)} events in the board's audit log")

    step(9, "Trace a leak")
    rng = random.Random(0)  # noqa: S311 - a reproducible leak, not a secret
    leaked = rng.sample(paper_of[CENTRE]["qids"], LEAKED_QUESTIONS)
    leak = "\n".join(f"{number}. {bank.get(qid).text}" for number, qid in enumerate(leaked, start=1))
    report = LeakMatcher(bank, papers).match_leak(leak)
    assert report.best == paper_of[CENTRE]["paper_id"], report.summary
    assert report.best_count == LEAKED_QUESTIONS > report.next_best_count
    (assigned,) = [row["centre_id"] for row in assignments if row["paper_id"] == report.best]
    matched = next(paper for paper in papers if paper["paper_id"] == report.best)
    assert assigned == label
    assert committed(matched)
    note(f"{LEAKED_QUESTIONS} leaked questions, out of order: {report.summary}")
    note(f"the published commitment shows {report.best} was assigned to centre {CENTRE}")
    note("this is a lead about the paper, not proof of who leaked it")

    step(10, "Check the transparency log")
    board_pub = board_key.public_key()
    trustee_keys = {name: Ed25519PrivateKey.generate() for name in ("T1", "T2", "T3", "X1", "X2")}
    roster = TrusteeRoster(
        {
            name: (key.public_key(), "internal" if name.startswith("T") else "external")
            for name, key in trustee_keys.items()
        }
    )
    policy = CheckpointPolicy.from_profile(profile)
    validate_roster(roster, policy, profile)
    checkpoint = sign_checkpoint(translog, board_key, exam)
    note(f"{checkpoint.size} events in the transparency log")
    witnesses = {
        name: Witness(name, trustee_keys[name], work / f"{name}.json") for name in ("T1", "T2", "X1")
    }
    for name, witness in witnesses.items():
        checkpoint.cosignatures[name] = witness.cosign(checkpoint, board_pub, [])
    valid, reason = verify_checkpoint(checkpoint, board_pub, roster, policy)
    assert valid, reason
    note("checkpoint verified with co-signatures from T1, T2 and X1")

    entries = [json.loads(line) for line in translog.path.read_bytes().splitlines()]
    (refusal,) = [
        entry for entry in entries if entry["type"] == "attestation_result" and not entry["data"]["accepted"]
    ]
    entries.remove(refusal)
    translog.path.write_bytes(
        b"".join(canonical_json(entry | {"seq": seq}) + b"\n" for seq, entry in enumerate(entries))
    )
    with serve(board_app) as board:
        status, reply = post(board, "/uploads", session.export_upload())
        assert (status, reply["accepted"]) == (200, True), reply
    rewritten = sign_checkpoint(translog, board_key, exam)
    assert rewritten.size == checkpoint.size
    proof = translog.consistency_proof(checkpoint.size)
    note("removed the modified terminal refusal and added another upload at the same log size")
    note("T1 checks the board's new checkpoint:")
    refused(
        lambda: witnesses["T1"].cosign(rewritten, board_pub, proof), "inconsistent with the last checkpoint"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-offline", action="store_true", help="stop unless only loopback exists")
    require_offline = parser.parse_args().require_offline

    interfaces = [name for _, name in socket.if_nameindex()]
    if require_offline and interfaces != ["lo"]:
        print(f"Network is not disabled: found {', '.join(interfaces)}")
        return 1
    print(f"Network interfaces: {', '.join(interfaces)}")
    with TemporaryDirectory() as folder:
        run(Path(folder))
    print("\nAll steps passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
