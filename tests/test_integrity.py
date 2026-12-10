import json
from hashlib import sha256

import pytest

from ghostpaper.integrity import (
    assignment_entry,
    canonical_json,
    commit,
    inclusion_proof,
    inclusion_proof_from_leaf_hashes,
    leaf_hash,
    load_commitment,
    merkle_root,
    paper_hash,
    prove,
    root_from_leaf_hashes,
    save_commitment,
    to_public,
    verify_assignment,
    verify_inclusion,
)


def reference_root(entries):
    if not entries:
        return sha256(b"").digest()
    if len(entries) == 1:
        return sha256(bytes(1) + entries[0]).digest()
    split = 1
    while split * 2 < len(entries):
        split *= 2
    return sha256(bytes([1]) + reference_root(entries[:split]) + reference_root(entries[split:])).digest()


def test_merkle_hashes():
    assert merkle_root([]) == sha256(b"").digest()
    assert merkle_root([b""]).hex() == "6e340b9cffb37a989ca544e6bb780a2c78901d3fb33738768511a30617afa01d"
    entries = [b"left", b"right"]
    assert merkle_root(entries) != leaf_hash(leaf_hash(entries[0]) + leaf_hash(entries[1]))


@pytest.mark.parametrize("size", range(1, 34))
def test_roots_and_proofs(size):
    entries = [index.to_bytes(2, "big") for index in range(size)]
    leaves = [leaf_hash(entry) for entry in entries]
    root = merkle_root(entries)
    assert root == reference_root(entries) == root_from_leaf_hashes(leaves)
    for index, leaf in enumerate(leaves):
        proof = inclusion_proof(entries, index)
        assert proof == inclusion_proof_from_leaf_hashes(leaves, index)
        assert verify_inclusion(leaf, index, size, proof, root)


def test_rejects_tampered_proofs():
    entries = [bytes([index]) for index in range(9)]
    root = merkle_root(entries)
    proof = inclusion_proof(entries, 3)
    leaf = leaf_hash(entries[3])
    flipped = bytes([proof[0][0] ^ 1]) + proof[0][1:]
    assert not verify_inclusion(leaf, 3, 9, [flipped, *proof[1:]], root)
    assert not verify_inclusion(leaf, 2, 9, proof, root)
    assert not verify_inclusion(leaf, 3, 8, proof, root)
    assert not verify_inclusion(leaf_hash(entries[4]), 3, 9, proof, root)
    assert not verify_inclusion(leaf, 3, 9, proof[:-1], root)
    assert not verify_inclusion(leaf, 3, 9, [*proof, proof[0]], root)
    assert not verify_inclusion(leaf, 3, 9, [b"", *proof[1:]], root)
    assert not verify_inclusion(leaf, -1, 9, proof, root)
    assert not verify_inclusion(leaf, 9, 9, proof, root)
    assert not verify_inclusion(leaf, 0, 0, [], root)


def test_assignment_encoding():
    paper = {"qids": ["é"], "paper_id": "P1", "kind": "main"}
    encoded = '{"kind":"main","paper_id":"P1","qids":["é"]}'.encode()
    assert canonical_json(paper) == encoded
    digest = sha256(encoded).digest()
    assert paper_hash(paper) == digest
    salt = b"s" * 32
    assert assignment_entry("é", digest, 256, salt) == (
        bytes([0, 2]) + "é".encode() + digest + bytes([0, 0, 1, 0]) + salt
    )

    for label, paper_digest, version, leaf_salt in [
        ("é" * 32768, digest, 1, salt),
        ("C1", digest[:-1], 1, salt),
        ("C1", digest, -1, salt),
        ("C1", digest, 2**32, salt),
        ("C1", digest, 1, salt[:-1]),
    ]:
        with pytest.raises(ValueError):
            assignment_entry(label, paper_digest, version, leaf_salt)


@pytest.fixture
def assignment_data():
    papers = [
        {"paper_id": f"P{i:04}", "kind": "main" if i < 500 else "contingency", "qids": [f"T00-Q{i:04}"]}
        for i in range(506)
    ]
    assignments = [
        {"centre_id": f"C{i:03}", "paper_id": paper["paper_id"], "version": 1}
        for i, paper in enumerate(papers[:500])
    ]
    salts = [i.to_bytes(32, "big") for i in range(506)]
    return assignments, papers, salts


def test_commitment_and_private_round_trip(assignment_data, tmp_path):
    assignments, papers, salts = assignment_data
    commitment = commit(assignments[::-1], papers[::-1], salts)
    assert commitment.size == 506
    assert commitment.labels == (
        *(row["centre_id"] for row in assignments),
        *(f"contingency-{paper['paper_id']}" for paper in papers[500:]),
    )
    for expected_index, (label, paper, salt) in enumerate(zip(commitment.labels, papers, salts, strict=True)):
        index, proof = prove(commitment, label)
        assert index == expected_index
        assert verify_assignment(commitment.root, commitment.size, label, paper, 1, salt, index, proof)

    label = commitment.labels[0]
    index, proof = prove(commitment, label)
    assert not verify_assignment(
        commitment.root, commitment.size, label, papers[0], 1, salts[1], index, proof
    )

    publication = to_public(commitment)
    assert publication == {"root": commitment.root.hex(), "size": 506}
    path = tmp_path / "private.json"
    save_commitment(commitment, path)
    assert json.loads(path.read_bytes())["leaves"][1]["salt"] == salts[1].hex()
    assert load_commitment(path) == commitment


@pytest.mark.parametrize(
    "change",
    [{"paper_id": "P0001"}, {"version": 2}, {"centre_id": "B000"}],
)
def test_changed_assignment_breaks_proof(assignment_data, change):
    assignments, papers, salts = assignment_data
    original = commit(assignments, papers, salts)
    index, proof = prove(original, "C000")
    changed_row = assignments[0] | change
    changed = commit([changed_row, *assignments[1:]], papers, salts)
    assert changed.root != original.root

    paper = next(paper for paper in papers if paper["paper_id"] == changed_row["paper_id"])
    assert not verify_assignment(
        original.root,
        original.size,
        changed_row["centre_id"],
        paper,
        changed_row["version"],
        salts[0],
        index,
        proof,
    )
    assert not verify_assignment(changed.root, changed.size, "C000", papers[0], 1, salts[0], index, proof)


def test_commitment_rejects_invalid_assignments(assignment_data):
    assignments, papers, salts = assignment_data
    with pytest.raises(ValueError, match="unknown paper_id"):
        commit([assignments[0] | {"paper_id": "missing"}], papers)
    with pytest.raises(ValueError, match="duplicate centre_id"):
        commit([assignments[0]] * 2, papers)
    with pytest.raises(ValueError, match="one salt per leaf"):
        commit(assignments, papers, salts[:-1])


def test_default_salts(monkeypatch, assignment_data):
    assignments, papers, salts = assignment_data
    generated = iter(salts)

    def token_bytes(size):
        assert size == 32
        return next(generated)

    monkeypatch.setattr("ghostpaper.integrity.commitment.secrets.token_bytes", token_bytes)
    assert commit(assignments, papers) == commit(assignments, papers, salts)
