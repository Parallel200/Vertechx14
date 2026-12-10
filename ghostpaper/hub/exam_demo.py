"""Run one exam over loopback: seal, unlock, answer, submit and close.

With `--serve`, the terminal page stays open in the browser until Enter is pressed.
"""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from argon2 import PasswordHasher
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostpaper.bank import make_bank
from ghostpaper.exam_paper import encode_paper
from ghostpaper.hub.app import app as hub
from ghostpaper.hub.exam import ExamSession
from ghostpaper.hub.serve import serve
from ghostpaper.hub.terminals import TerminalGate
from ghostpaper.integrity.close_record import verify_record
from ghostpaper.profile import load_profile
from ghostpaper.release.shares import deal, publish_shares
from ghostpaper.release.unlock import HubState, unlock
from ghostpaper.sealing.keys import generate_board_key, generate_device_key
from ghostpaper.sealing.package import seal
from ghostpaper.sealing.terminals import approve_terminal
from ghostpaper.sealing.tls import write_certificates
from ghostpaper.terminal.client import hub_sender, post
from ghostpaper.terminal.exam import DIRECTORY, create_app

HUB_PORT, TERMINAL_PORT = 8001, 8002
CENTRE, SLOT, CANDIDATE = 42, 1, "C042-001"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true", help="answer in the browser instead")
    interactive = parser.parse_args().serve

    profile = load_profile()
    translog = hub.state.translog
    exam, release = profile.exam.id, profile.release
    bank = make_bank(0, profile)
    qids = [
        q.qid for topic in range(profile.bank.topics) for q in bank.by_topic(topic)[: profile.paper.per_topic]
    ]

    R, trustees, time_services, share_hashes = deal(profile, exam, SLOT)
    board_key, device_key = generate_board_key(), generate_device_key()
    package, manifest = seal(
        encode_paper(bank, "P0042", 1, qids),
        R=R,
        device_pub=device_key.public_key(),
        exam=exam,
        slot=SLOT,
        centre=CENTRE,
        version=1,
        board_key=board_key,
        share_hashes=share_hashes,
        translog=translog,
    )
    pins = ("1379", "8264")
    hasher = PasswordHasher()
    hub_state = HubState(
        CENTRE, device_key, board_key.public_key(), (hasher.hash(pins[0]), hasher.hash(pins[1]))
    )
    quorum = trustees[: release.trustee_threshold] + time_services[: release.time_service_threshold]
    message = publish_shares(quorum, exam=exam, slot=SLOT, profile=profile, translog=translog)
    paper = unlock(package, manifest, [message], profile=profile, hub=hub_state, pins=pins, translog=translog)
    print(f"Hub {CENTRE} unlocked its paper: {len(qids)} questions")

    terminal_key, hub_key = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    with TemporaryDirectory() as folder:
        work = Path(folder)
        write_certificates(work)
        session = ExamSession(
            work / "answers.sqlite",
            exam=exam,
            slot=SLOT,
            centre=CENTRE,
            paper=paper,
            terminals={CANDIDATE: terminal_key.public_key()},
            hub_key=hub_key,
            translog=translog,
        )
        terminals = {CANDIDATE: terminal_key.public_key()}
        manifest = approve_terminal(DIRECTORY, board_key)
        hub.state.terminal_gate = TerminalGate(board_key.public_key(), manifest, terminals)
        hub.state.exam = session
        with serve(hub, HUB_PORT, certificates=work) as hub_address:
            terminal = create_app(
                CANDIDATE, terminal_key, hub_address, send=hub_sender(work / "board-ca.pem")
            )
            with serve(terminal, TERMINAL_PORT) as address:
                if interactive:
                    input(f"Answer at http://{address} then press Enter here to close the exam. ")
                else:
                    for attempt, choice in (("First", "A"), ("Repeated", "A"), ("Changed", "B")):
                        answers = {"answers": dict.fromkeys(qids, choice)}
                        status, reply = post(address, "/submit", answers)
                        result = f"accepted, sheet {reply['sheet_hash']}" if status == 200 else "rejected"
                        print(f"{attempt} submission: {result} {reply.get('detail', '')}".rstrip())
        record = session.close()
        fields = verify_record(record, hub_key.public_key())
        print(f"Closed: {fields.count} sheet(s), root {fields.root.hex()}")
        print(f"Signed close record ({len(record)} bytes): {record.hex()}")


if __name__ == "__main__":
    main()
