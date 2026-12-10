"""SHA-256 Merkle tree hashes and inclusion proofs from RFC 9162 §2.1."""

from collections.abc import Sequence
from hashlib import sha256
from hmac import compare_digest


def leaf_hash(entry: bytes) -> bytes:
    return sha256(b"\x00" + entry).digest()


def node_hash(left: bytes, right: bytes) -> bytes:
    return sha256(b"\x01" + left + right).digest()


def _split(start: int, stop: int) -> int:
    size = stop - start
    return start + (1 << ((size - 1).bit_length() - 1))


def _subtree_root(leaves: Sequence[bytes], start: int, stop: int) -> bytes:
    if stop - start == 1:
        return leaves[start]
    middle = _split(start, stop)
    return node_hash(_subtree_root(leaves, start, middle), _subtree_root(leaves, middle, stop))


def root_from_leaf_hashes(leaves: Sequence[bytes]) -> bytes:
    """Compute a root from already domain-separated leaf hashes."""
    if not leaves:
        return sha256(b"").digest()
    return _subtree_root(leaves, 0, len(leaves))


def merkle_root(entries: Sequence[bytes]) -> bytes:
    return root_from_leaf_hashes([leaf_hash(entry) for entry in entries])


def inclusion_proof_from_leaf_hashes(leaves: Sequence[bytes], index: int) -> list[bytes]:
    """Return sibling hashes ordered from the leaf towards the root."""
    if not 0 <= index < len(leaves):
        raise ValueError("leaf index is outside the tree")

    proof = []
    start, stop = 0, len(leaves)
    while stop - start > 1:
        middle = _split(start, stop)
        if index < middle:
            proof.append(_subtree_root(leaves, middle, stop))
            stop = middle
        else:
            proof.append(_subtree_root(leaves, start, middle))
            start = middle
    proof.reverse()
    return proof


def inclusion_proof(entries: Sequence[bytes], index: int) -> list[bytes]:
    return inclusion_proof_from_leaf_hashes([leaf_hash(entry) for entry in entries], index)


def _is_hash(value: object) -> bool:
    return isinstance(value, bytes) and len(value) == sha256().digest_size


def verify_inclusion(leaf: bytes, index: int, tree_size: int, proof: Sequence[bytes], root: bytes) -> bool:
    """Verify a leaf hash against the root and size of a published tree."""
    if (
        type(index) is not int
        or type(tree_size) is not int
        or not 0 <= index < tree_size
        or not _is_hash(leaf)
        or not _is_hash(root)
        or not isinstance(proof, Sequence)
    ):
        return False

    fn, sn = index, tree_size - 1
    computed = leaf
    for sibling in proof:
        if sn == 0 or not _is_hash(sibling):
            return False
        if fn & 1 or fn == sn:
            computed = node_hash(sibling, computed)
            while fn and not fn & 1:
                fn >>= 1
                sn >>= 1
        else:
            computed = node_hash(computed, sibling)
        fn >>= 1
        sn >>= 1
    return sn == 0 and compare_digest(computed, root)


def consistency_proof_from_leaf_hashes(leaves: Sequence[bytes], old_size: int) -> list[bytes]:
    """Return the RFC 9162 proof that the old tree is a prefix of these leaves."""
    if type(old_size) is not int or not 0 <= old_size <= len(leaves):
        raise ValueError("old size is outside the tree")
    if old_size == 0:
        return []

    proof = []

    def subproof(start: int, stop: int, known_root: bool) -> None:
        if old_size == stop:
            if not known_root:
                proof.append(_subtree_root(leaves, start, stop))
            return
        middle = _split(start, stop)
        if old_size <= middle:
            subproof(start, middle, known_root)
            proof.append(_subtree_root(leaves, middle, stop))
        else:
            subproof(middle, stop, False)
            proof.append(_subtree_root(leaves, start, middle))

    subproof(0, len(leaves), True)
    return proof


def consistency_proof(entries: Sequence[bytes], old_size: int) -> list[bytes]:
    return consistency_proof_from_leaf_hashes([leaf_hash(entry) for entry in entries], old_size)


def verify_consistency(
    old_size: int, new_size: int, old_root: bytes, new_root: bytes, proof: Sequence[bytes]
) -> bool:
    """Verify an RFC 9162 consistency proof between two tree heads."""
    try:
        if (
            type(old_size) is not int
            or type(new_size) is not int
            or not 0 <= old_size <= new_size
            or not _is_hash(old_root)
            or not _is_hash(new_root)
            or not isinstance(proof, Sequence)
            or isinstance(proof, (bytes, bytearray, str))
        ):
            return False
        if old_size == new_size:
            return compare_digest(old_root, new_root) and len(proof) == 0
        if old_size == 0:
            return len(proof) == 0
        if not proof:
            return False

        fn, sn = old_size - 1, new_size - 1
        while fn & 1:
            fn >>= 1
            sn >>= 1
        path = iter(proof)
        first = old_root if (old_size & (old_size - 1)) == 0 else next(path)
        if not _is_hash(first):
            return False
        old_hash = new_hash = first
        for sibling in path:
            if sn == 0 or not _is_hash(sibling):
                return False
            if fn & 1 or fn == sn:
                old_hash = node_hash(sibling, old_hash)
                new_hash = node_hash(sibling, new_hash)
                while fn and not fn & 1:
                    fn >>= 1
                    sn >>= 1
            else:
                new_hash = node_hash(new_hash, sibling)
            fn >>= 1
            sn >>= 1
        return sn == 0 and compare_digest(old_hash, old_root) and compare_digest(new_hash, new_root)
    except Exception:
        return False
