import json
import subprocess
import sys
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
from threading import Barrier

import pytest
import test_uploads
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostpaper.board.app import app
from ghostpaper.integrity import (
    EVENT_TYPES,
    Checkpoint,
    CheckpointPolicy,
    TransparencyLog,
    TrusteeRoster,
    Witness,
    canonical_json,
    checkpoint_message,
    consistency_proof,
    consistency_proof_from_leaf_hashes,
    leaf_hash,
    readiness,
    sign_checkpoint,
    validate_roster,
    verify_checkpoint,
    verify_consistency,
    verify_inclusion_in_checkpoint,
    verify_log_against_checkpoint,
)
from ghostpaper.profile import load_profile

board = test_uploads.board
upload = test_uploads.upload


def split(entries):
    sizes = [2**power for power in range(len(entries).bit_length())]
    return max(size for size in sizes if size < len(entries))


def reference_root(entries):
    if not entries:
        return sha256(b"").digest()
    if len(entries) == 1:
        return sha256(b"\x00" + entries[0]).digest()
    k = split(entries)
    return sha256(b"\x01" + reference_root(entries[:k]) + reference_root(entries[k:])).digest()


def reference_proof(entries, old_size, known=True):
    if old_size == len(entries):
        return [] if known else [reference_root(entries)]
    k = split(entries)
    if old_size <= k:
        return [*reference_proof(entries[:k], old_size, known), reference_root(entries[k:])]
    return [*reference_proof(entries[k:], old_size - k, False), reference_root(entries[:k])]


def flip(digest):
    return bytes([digest[0] ^ 1]) + digest[1:]


def test_consistency_proofs_against_recursive_reference():
    entries = [str(i).encode() for i in range(41)]
    roots = [reference_root(entries[:i]) for i in range(42)]
    for n in range(1, 41):
        assert consistency_proof(entries[:n], 0) == []
        assert verify_consistency(0, n, roots[0], roots[n], [])
        for m in range(1, n + 1):
            proof = consistency_proof(entries[:n], m)
            assert proof == reference_proof(entries[:n], m)
            assert proof == consistency_proof_from_leaf_hashes([leaf_hash(entry) for entry in entries[:n]], m)
            assert verify_consistency(m, n, roots[m], roots[n], proof)
            assert not verify_consistency(m, n, flip(roots[m]), roots[n], proof)
            assert not verify_consistency(m, n, roots[m], flip(roots[n]), proof)
            assert not verify_consistency(m, n * 4, roots[m], roots[n], proof)
            assert not verify_consistency(n + 1, n, roots[m], roots[n], proof)
            assert not verify_consistency(m, n, roots[m], roots[n], [*proof, roots[n]])
            if proof:
                assert not verify_consistency(m, n, roots[m], roots[n], proof[:-1])
                assert not verify_consistency(m, n, roots[m], roots[n], [flip(proof[0]), *proof[1:]])


@pytest.mark.parametrize("proof", [None, 42, b"", "", [None], [b"short"]])
def test_invalid_consistency_proof(proof):
    root = reference_root([b"entry"])
    assert not verify_consistency(1, 2, root, root, proof)


@pytest.fixture
def trustees(tmp_path):
    keys = {f"T{i}": Ed25519PrivateKey.generate() for i in range(5)}
    roster = TrusteeRoster(
        {
            name: (key.public_key(), "external" if name in {"T0", "T4"} else "internal")
            for name, key in keys.items()
        }
    )
    witnesses = {name: Witness(name, key, tmp_path / f"{name}.json") for name, key in keys.items()}
    return roster, witnesses


def test_events_inclusion_and_checkpoint_files(tmp_path, trustees):
    roster, witnesses = trustees
    path = tmp_path / "log.jsonl"
    log = TransparencyLog(path)
    assert not path.exists()
    with pytest.raises(ValueError, match="unknown"):
        log.append("unknown", {})
    with pytest.raises(ValueError, match="JSON object"):
        log.append("unlock", [])
    for i, event in enumerate(sorted(EVENT_TYPES)):
        assert log.append(event, {"i": i}) == (i, leaf_hash(log.entry(i)))
    log = TransparencyLog(path)
    assert log.size == 12
    board_key = Ed25519PrivateKey.generate()
    public_key = board_key.public_key()
    signed = sign_checkpoint(log, board_key, "VTX14")
    assert not signed.cosignatures
    for key in ("T0", "T1", "T2"):
        signed.cosignatures[key] = witnesses[key].cosign(signed, public_key, [])
    signed.save(tmp_path / "checkpoint.json")
    roster.save(tmp_path / "roster.json")
    checkpoint = Checkpoint.load(tmp_path / "checkpoint.json")
    roster = TrusteeRoster.load(tmp_path / "roster.json")
    assert checkpoint == signed
    assert verify_checkpoint(checkpoint, public_key, roster, CheckpointPolicy.from_profile(load_profile()))[0]
    for i, event in enumerate(sorted(EVENT_TYPES)):
        entry = json.loads(log.entry(i))
        assert entry == {"seq": i, "time": entry["time"], "type": event, "data": {"i": i}}
        assert entry["time"].endswith("+00:00")
        assert verify_inclusion_in_checkpoint(log.entry(i), i, log.inclusion_proof(i), checkpoint)
        assert not verify_inclusion_in_checkpoint(b"tampered", i, log.inclusion_proof(i), checkpoint)

    assert checkpoint_message("é", 12, signed.root) == (
        b"ghostpaper/checkpoint/v1\0\x00\x02" + "é".encode() + b"\0" * 7 + b"\x0c" + signed.root
    )


def test_checkpoint_policy(tmp_path, trustees):
    roster, witnesses = trustees
    board_key = Ed25519PrivateKey.generate()
    public_key = board_key.public_key()
    log = TransparencyLog(tmp_path / "log.jsonl")
    signed = sign_checkpoint(log, board_key, "log")
    policy = CheckpointPolicy.from_profile(load_profile())
    assert policy == CheckpointPolicy(3, 1, 2)
    with pytest.raises(ValueError, match="min_external_trustees"):
        CheckpointPolicy(3, 2, 1)
    signatures = {name: witness.cosign(signed, public_key, []) for name, witness in witnesses.items()}

    def verify(cosignatures):
        return verify_checkpoint(replace(signed, cosignatures=cosignatures), public_key, roster, policy)

    assert verify({name: signatures[name] for name in ("T0", "T1", "T2")})[0]
    assert verify({name: signatures[name] for name in ("T1", "T2", "T4")})[0]
    assert verify({name: signatures[name] for name in ("T1", "T2", "T3")}) == (
        False,
        "no external trustee co-signed",
    )
    duplicate = dict([("T0", signatures["T0"]), ("T1", signatures["T1"]), ("T1", signatures["T1"])])
    assert verify(duplicate) == (False, "only 2 of 3 trustee co-signatures")
    assert verify(duplicate | {"unknown": signatures["T2"], "T3": signatures["T1"]}) == (
        False,
        "only 2 of 3 trustee co-signatures",
    )
    assert verify_checkpoint(replace(signed, board_signature=b"bad"), public_key, roster, policy) == (
        False,
        "invalid board signature",
    )
    with pytest.raises(ValueError, match="distinct"):
        TrusteeRoster(roster.trustees | {"duplicate": roster.trustees["T0"]})
    with pytest.raises(ValueError, match="role"):
        TrusteeRoster(roster.trustees | {"T4": (witnesses["T4"].key.public_key(), "guest")})
    with pytest.raises(ValueError, match="invalid board signature"):
        witnesses["T0"].cosign(replace(signed, board_signature=b"bad"), public_key, [])


def test_validate_roster(trustees):
    roster, _ = trustees
    profile = load_profile()
    policy = CheckpointPolicy.from_profile(profile)
    validate_roster(roster, policy, profile)

    one_outsider = TrusteeRoster(roster.trustees | {"T4": (roster.trustees["T4"][0], "internal")})
    with pytest.raises(
        ValueError, match="roster needs at least 2 external trustees so one outsider can be unavailable"
    ):
        validate_roster(one_outsider, policy, profile)

    too_small = TrusteeRoster({name: trustee for name, trustee in roster.trustees.items() if name != "T1"})
    with pytest.raises(ValueError, match=r"roster needs exactly 5 trustees \(has 4\)"):
        validate_roster(too_small, policy, profile)


@pytest.mark.parametrize(
    ("available", "counts", "missing", "ok", "message"),
    [
        ("T0 T1 T2 T3 T4", (3, 2), [], True, "ready: 5 of 5 trustees available, including 2 outsiders"),
        ("T0 T1 T2 T3", (3, 1), ["T4"], True, "ready: 4 of 5 trustees available, including 1 outsider"),
        (
            "T1 T2 T4 T4 unknown",
            (2, 1),
            ["T0", "T3"],
            True,
            "ready: 3 of 5 trustees available, including 1 outsider",
        ),
        ("T1 T2 T3", (3, 0), ["T0", "T4"], False, "not ready: both outsiders unavailable"),
        ("T0 T1", (1, 1), ["T2", "T3", "T4"], False, "not ready: only 2 trustees available (need 3)"),
    ],
)
def test_readiness(trustees, available, counts, missing, ok, message):
    roster, _ = trustees
    result = readiness(roster, CheckpointPolicy.from_profile(load_profile()), iter(available.split()))
    assert result.ok is ok
    assert (result.available_internal, result.available_external) == counts
    assert result.missing == missing
    assert result.message == message


@pytest.mark.parametrize(
    ("available", "exit_code", "message"),
    [
        ("T1,T2,T4", 0, "ready: 3 of 5 trustees available, including 1 outsider"),
        ("T1,T2,T3", 1, "not ready: both outsiders unavailable"),
    ],
)
def test_readiness_cli(tmp_path, trustees, available, exit_code, message):
    roster, _ = trustees
    path = tmp_path / "roster.json"
    roster.save(path)
    result = subprocess.run(  # noqa: S603 - fixed interpreter and test-controlled arguments
        [
            sys.executable,
            "-m",
            "ghostpaper.integrity.translog",
            "readiness",
            "--roster",
            str(path),
            "--available",
            available,
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == exit_code, result.stderr
    assert result.stdout.strip() == message


@pytest.mark.parametrize("attack", ["delete", "edit", "reorder"])
def test_saved_checkpoint_detects_rewritten_history(tmp_path, trustees, attack):
    _, witnesses = trustees
    board_key = Ed25519PrivateKey.generate()
    public_key = board_key.public_key()
    path = tmp_path / "log.jsonl"
    log = TransparencyLog(path)
    for i in range(4):
        log.append("unlock", {"index": i})
    signed = sign_checkpoint(log, board_key, "log")
    for name, witness in witnesses.items():
        signed.cosignatures[name] = witness.cosign(signed, public_key, [])
    saved_path = tmp_path / "saved.json"
    signed.save(saved_path)

    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    if attack == "delete":
        del rows[1]
    elif attack == "edit":
        rows[1]["data"]["index"] = 99
    else:
        rows[1], rows[2] = rows[2], rows[1]

    def rewrite():
        path.write_bytes(b"".join(canonical_json(row) + b"\n" for row in rows))

    rewrite()
    if attack != "edit":
        with pytest.raises(ValueError, match="sequence"):
            TransparencyLog(path)
        # Even if the operator renumbers the modified log, its earlier root changes.
        for seq, row in enumerate(rows):
            row["seq"] = seq
        rewrite()
    rewritten = TransparencyLog(path)
    rewritten.append("answers_committed", {})
    rewritten.append("upload_accepted", {})
    new = sign_checkpoint(rewritten, board_key, signed.log_id)
    proof = rewritten.consistency_proof(signed.size)
    assert not verify_log_against_checkpoint(Checkpoint.load(saved_path), new, proof)
    for witness in witnesses.values():
        restarted = Witness(witness.trustee_id, witness.key, witness.state_path)
        with pytest.raises(ValueError, match="inconsistent with the last checkpoint I signed"):
            restarted.cosign(new, public_key, proof)


def test_witness_advances_and_rejects_rollback_or_fork(tmp_path, trustees):
    _, witnesses = trustees
    board_key = Ed25519PrivateKey.generate()
    public_key = board_key.public_key()
    log = TransparencyLog(tmp_path / "log.jsonl")
    log.append("unlock", {})
    first = sign_checkpoint(log, board_key, "log")
    for witness in witnesses.values():
        witness.cosign(first, public_key, [])
    log.append("answers_committed", {})
    second = sign_checkpoint(log, board_key, "log")
    proof = log.consistency_proof(first.size)
    assert verify_log_against_checkpoint(first, second, proof)

    fork = TransparencyLog(tmp_path / "fork.jsonl")
    fork.append("unlock", {"different": True})
    fork.append("answers_committed", {})
    forked = sign_checkpoint(fork, board_key, "log")
    renamed = sign_checkpoint(log, board_key, "another log")
    for witness in witnesses.values():
        restarted = Witness(witness.trustee_id, witness.key, witness.state_path)
        public = witness.key.public_key()
        public.verify(
            restarted.cosign(second, public_key, proof), checkpoint_message("log", second.size, second.root)
        )
        saved = json.loads(witness.state_path.read_bytes())
        assert saved == {"log_id": "log", "size": second.size, "root": second.root.hex()}
        for invalid in (first, forked, renamed):
            with pytest.raises(ValueError, match="inconsistent"):
                restarted.cosign(invalid, public_key, [])


def test_concurrent_log_writers_use_distinct_sequence_numbers(tmp_path):
    path = tmp_path / "log.jsonl"
    logs = [TransparencyLog(path) for _ in range(8)]
    ready = Barrier(len(logs))

    def append(log):
        ready.wait(timeout=3)
        return log.append("unlock", {})[0]

    with ThreadPoolExecutor(max_workers=len(logs)) as pool:
        assert sorted(pool.map(append, logs)) == list(range(len(logs)))
    assert all(log.size == len(logs) for log in logs)


def test_board_uploads_append_transparency_events(upload, board, tmp_path):
    key, record, sheets = upload
    client, _ = board
    app.state.translog = TransparencyLog(tmp_path / "translog.jsonl")
    app.state.hub_keys = {test_uploads.CENTRE: key.public_key()}
    body = {"close_record": b64encode(record).decode(), "sheets": sheets}

    accepted = client.post("/uploads", json=body)
    rejected = client.post("/uploads", json={**body, "sheets": sheets[:-1]})
    malformed = client.post("/uploads", json={})
    assert [response.status_code for response in (accepted, rejected, malformed)] == [200, 422, 422]
    log = TransparencyLog(tmp_path / "translog.jsonl")
    assert log.size == 3
    assert [json.loads(log.entry(i))["type"] for i in range(3)] == [
        "upload_accepted",
        "upload_rejected",
        "upload_rejected",
    ]
    for i, response in enumerate((accepted, rejected, malformed)):
        payload = response.json()
        assert json.loads(log.entry(i))["data"] == {
            "centre": payload["centre_id"],
            "count": payload["count"],
            "root": payload["root"],
            "record_sha256": sha256(record).hexdigest() if i < 2 else None,
            "reason": payload["reason"],
        }
