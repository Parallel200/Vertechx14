"""Run the proof pipeline and export its page data."""

import json
from base64 import b64decode
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

from argon2 import PasswordHasher
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostpaper.attribution import LeakMatcher, attribute_leak
from ghostpaper.attribution.keys import match_key_leak
from ghostpaper.attribution.simulate import LeakSimulator
from ghostpaper.bank import Bank, load_questions
from ghostpaper.bank.csvbank import SAMPLE_PROFILE, SAMPLE_QUESTIONS
from ghostpaper.board.keys import KeyRegistry
from ghostpaper.board.uploads import centre_label, verify_upload
from ghostpaper.exam_paper import encode_paper
from ghostpaper.generator import GenConfig, Generator
from ghostpaper.generator.gate import check
from ghostpaper.hub.exam import ExamSession
from ghostpaper.integrity.close_record import verify_record
from ghostpaper.integrity.commitment import commit, to_public
from ghostpaper.integrity.translog import (
    CheckpointPolicy,
    TransparencyLog,
    TrusteeRoster,
    Witness,
    readiness,
    sign_checkpoint,
    validate_roster,
    verify_checkpoint,
)
from ghostpaper.profile import Profile, load_profile
from ghostpaper.release.code import code_to_words, encode_code, words_to_code
from ghostpaper.release.shares import combine, deal, encode_shares
from ghostpaper.release.unlock import HubState, unlock, unlock_with_code
from ghostpaper.sealing.keys import generate_board_key, generate_device_key
from ghostpaper.sealing.package import seal
from ghostpaper.terminal.exam import sign_sheet

CENTRE, SLOT = 1, 1
SNAPSHOT = "scenario.json"


@dataclass(frozen=True)
class Scenario:
    release: dict
    exam: dict
    attribution: dict
    fairness: list[dict]
    log: dict

    @classmethod
    def load(cls, directory: Path) -> "Scenario":
        return cls(**json.loads((directory / SNAPSHOT).read_bytes()))

    def save(self, directory: Path) -> None:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as file:
            path = Path(file.name)
            try:
                json.dump(asdict(self), file, ensure_ascii=False, allow_nan=False)
                file.close()
                path.replace(directory / SNAPSHOT)
            finally:
                path.unlink(missing_ok=True)


def _release(
    paper: bytes,
    profile: Profile,
    board_key: Ed25519PrivateKey,
    log: TransparencyLog,
) -> tuple[bytes, dict]:
    exam, rules = profile.exam.id, profile.release
    secret, trustees, time_services, hashes = deal(profile, exam, SLOT)
    device_key = generate_device_key()
    package, manifest = seal(
        paper,
        R=secret,
        device_pub=device_key.public_key(),
        exam=exam,
        slot=SLOT,
        centre=CENTRE,
        version=1,
        board_key=board_key,
        share_hashes=hashes,
    )
    log.append("package_sealed", {"centre": centre_label(CENTRE), "package_hash": manifest["package_hash"]})
    pins = ("1379", "8264")
    hasher = PasswordHasher()
    hub = HubState(CENTRE, device_key, board_key.public_key(), (hasher.hash(pins[0]), hasher.hash(pins[1])))
    groups = [
        ("Trustees", trustees[: rules.trustee_threshold], rules.trustee_threshold),
        ("Time services", time_services[: rules.time_service_threshold], rules.time_service_threshold),
    ]
    cases = []
    opened = None
    for name, missing_group in (
        ("Both quorums met", ""),
        ("Trustee shortfall", "Trustees"),
        ("Time-service shortfall", "Time services"),
    ):
        supplied = [
            (group, shares[:-1] if group == missing_group else shares, threshold)
            for group, shares, threshold in groups
        ]
        entries = [share for _, shares, _ in supplied for share in shares]
        message = encode_shares(entries, exam=exam, slot=SLOT, profile=profile)
        if not missing_group:
            log.append(
                "shares_published", {"holders": [share.holder for share in entries], "bytes": len(message)}
            )
        try:
            cleartext = unlock(package, manifest, [message], profile=profile, hub=hub, pins=pins)
        except ValueError as exc:
            unlocked, reason = False, str(exc)
        else:
            opened = cleartext
            unlocked, reason = True, "Sealed paper opened with both PINs."
        cases.append(
            {
                "name": name,
                "bytes": len(message),
                "unlocked": unlocked,
                "reason": reason,
                "groups": [
                    {
                        "name": group,
                        "threshold": threshold,
                        "holders": [share.holder for share in shares],
                        "met": len(shares) >= threshold,
                    }
                    for group, shares, threshold in supplied
                ],
            }
        )
    quorum = [share for _, shares, _ in groups for share in shares]
    reconstructed = combine(quorum, manifest["share_hashes"], exam, SLOT, profile)
    words = code_to_words(encode_code(reconstructed, exam, SLOT))
    phone_paper = unlock_with_code(package, manifest, words_to_code(words), hub=hub, pins=pins)
    if opened != paper or phone_paper != paper:
        raise ValueError("demo release did not recover the sealed paper")
    log.append("unlock", {"centre": centre_label(CENTRE), "offline_code_verified": True})
    return phone_paper, {"cases": cases, "byte_limit": rules.max_offline_payload_bytes, "words": words}


def _exam(paper: bytes, profile: Profile, directory: Path, log: TransparencyLog) -> dict:
    label = centre_label(CENTRE)
    keys = {f"{label}-{i:03d}": Ed25519PrivateKey.generate() for i in range(1, 4)}
    hub_key = Ed25519PrivateKey.generate()
    registry = KeyRegistry()
    registry.add_hub(label, hub_key.public_key().public_bytes_raw())
    for candidate, key in keys.items():
        registry.add_terminal(candidate, key.public_key().public_bytes_raw())
    session = ExamSession(
        directory / "answers.sqlite",
        exam=profile.exam.id,
        slot=SLOT,
        centre=CENTRE,
        paper=paper,
        terminals=registry.terminals,
        hub_key=hub_key,
    )
    candidate = next(iter(keys))
    terminal_view = session.paper_for(candidate)
    for candidate_id, key in keys.items():
        view = session.paper_for(candidate_id)
        sheet = sign_sheet(view, dict.fromkeys((item["qid"] for item in view["questions"]), "A"), key)
        session.submit(candidate_id, b64decode(sheet["sheet"]), b64decode(sheet["signature"]))
    record = session.close()
    fields = verify_record(record, registry.hubs[label])
    log.append("answers_committed", {"centre": label, "count": fields.count, "root": fields.root.hex()})
    upload = session.export_upload()
    record = b64decode(upload["close_record"])
    sheets = upload["sheets"]
    verify_options = {
        "exam": profile.exam.id,
        "slots": {SLOT},
        "audit": None,
        "terminal_keys": registry.terminals,
        "translog": log,
    }
    honest = verify_upload(record, sheets, registry.hubs, **verify_options)
    # A fresh terminal signature isolates the close-record check on this synthetic fixture.
    first, *rest = sheets
    answers = json.loads(b64decode(first["sheet"]))["answers"]
    changed = next(iter(answers))
    answers[changed] = "B"
    edited_sheet = sign_sheet(terminal_view, answers, keys[candidate])
    edited = verify_upload(record, [edited_sheet, *rest], registry.hubs, **verify_options)
    return {
        "paper": terminal_view,
        "close_hex": record.hex(),
        "close_bytes": len(record),
        "honest": asdict(honest),
        "edited": asdict(edited),
        "edited_qid": changed,
    }


def _attribution(bank: Bank, papers: list[dict], seed: int) -> dict:
    simulator = LeakSimulator(bank, papers, seed)
    matcher = LeakMatcher(bank, papers)
    examples = []
    for kind, title in (("single", "Single-paper sample"), ("no_source", "Unrelated questions")):
        sample = simulator.generate(kind)
        result = asdict(attribute_leak(matcher, sample.text))
        result["paper_hashes"] = {key: value.hex() for key, value in result["paper_hashes"].items()}
        examples.append(
            {
                "title": title,
                "result": result,
                "verdicts": [asdict(verdict) for verdict in matcher.match_leak(sample.text).verdicts],
            }
        )
    key_sample = simulator.generate("answer_key_only")
    return {"examples": examples, "answer_key": asdict(match_key_leak(key_sample.text, bank, papers))}


def _checkpoint(
    log: TransparencyLog, board_key: Ed25519PrivateKey, profile: Profile, directory: Path
) -> dict:
    roles = {"I1": "internal", "I2": "internal", "I3": "internal", "E1": "external", "E2": "external"}
    keys = {trustee: Ed25519PrivateKey.generate() for trustee in roles}
    roster = TrusteeRoster({trustee: (key.public_key(), roles[trustee]) for trustee, key in keys.items()})
    policy = CheckpointPolicy.from_profile(profile)
    validate_roster(roster, policy, profile)
    checkpoint = sign_checkpoint(log, board_key, "ghostpaper-demo")
    public_key = board_key.public_key()
    for trustee in ("I1", "I2", "E1"):
        witness = Witness(trustee, keys[trustee], directory / f"{trustee}.json")
        checkpoint.cosignatures[trustee] = witness.cosign(checkpoint, public_key, [])
    valid, reason = verify_checkpoint(checkpoint, public_key, roster, policy)
    return {
        "size": checkpoint.size,
        "root": checkpoint.root.hex(),
        "valid": valid,
        "reason": reason,
        "signers": {trustee: roles[trustee] for trustee in checkpoint.cosignatures},
        "readiness": readiness(roster, policy, checkpoint.cosignatures).message,
        "entries": [json.loads(log.entry(i)) for i in range(max(0, log.size - 12), log.size)],
    }


def build_scenario(workdir: Path, *, papers: int = 5, seed: int = 0) -> Scenario:
    """Run the release, hub, board, attribution, fairness and log checks once."""
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    profile = load_profile(SAMPLE_PROFILE)
    bank = load_questions(SAMPLE_QUESTIONS, profile)
    fairness = []
    for offset in range(4):
        deliberate_failure = offset == 3
        run_seed = seed + offset
        config = GenConfig(n_papers=papers, passes=0 if deliberate_failure else GenConfig.passes)
        generated = Generator(bank, seed=run_seed, config=config, profile=profile).build()
        fairness.append(
            check(generated, bank, profile)
            | {
                "seed": run_seed,
                "deliberate_failure": deliberate_failure,
                "passes": config.passes,
            }
        )
        if offset == 0:
            baseline = generated
    assignments = [
        {"centre_id": centre_label(i), "paper_id": paper["paper_id"], "version": 1}
        for i, paper in enumerate(baseline[:papers], start=1)
    ]
    commitment = commit(assignments, baseline)
    board_key = generate_board_key()
    with TemporaryDirectory(dir=workdir) as folder:
        directory = Path(folder)
        log = TransparencyLog(directory / "transparency.jsonl")
        log.append("assignment_root", to_public(commitment))
        first = baseline[0]
        paper = encode_paper(bank, first["paper_id"], 1, first["qids"])
        opened, release = _release(paper, profile, board_key, log)
        exam = _exam(opened, profile, directory, log)
        attribution = _attribution(bank, baseline, seed)
        checkpoint = _checkpoint(log, board_key, profile, directory)
    scenario = Scenario(release, exam, attribution, fairness, checkpoint)
    scenario.save(workdir)
    return scenario
