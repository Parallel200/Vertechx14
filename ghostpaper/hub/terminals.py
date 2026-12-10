"""Decide which terminals may receive a paper."""

from collections.abc import Callable, Mapping
from hmac import compare_digest
from secrets import token_bytes
from time import monotonic

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from ghostpaper.sealing.terminals import TerminalManifest, approved_measurement
from ghostpaper.terminal.client import check_message

CHALLENGE_SECONDS = 60


class TerminalGate:
    """Challenge registered terminals and accept only the board-approved client files."""

    def __init__(
        self,
        board_pub: Ed25519PublicKey,
        manifest: TerminalManifest,
        terminals: Mapping[str, Ed25519PublicKey],
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._approved = approved_measurement(manifest, board_pub)
        self._terminals = dict(terminals)
        self._clock = clock
        self._challenges: dict[str, tuple[bytes, float]] = {}

    def challenge(self, terminal_id: str) -> bytes:
        """Issue a fresh nonce, replacing any earlier one for this terminal."""
        if terminal_id not in self._terminals:
            raise ValueError("terminal is not registered")
        nonce = token_bytes(32)
        self._challenges[terminal_id] = nonce, self._clock() + CHALLENGE_SECONDS
        return nonce

    def check(self, terminal_id: str, nonce: bytes, measurement: bytes, signature: bytes) -> None:
        """Raise ValueError unless this is a fresh answer from an approved, unmodified terminal."""
        key = self._terminals.get(terminal_id)
        if key is None:
            raise ValueError("terminal is not registered")
        expected, expires = self._challenges.pop(terminal_id, (b"", 0.0))
        if not compare_digest(expected, nonce) or self._clock() >= expires:
            raise ValueError("challenge is unknown, used or expired")
        try:
            key.verify(signature, check_message(nonce, measurement))
        except InvalidSignature as exc:
            raise ValueError("invalid terminal signature") from exc
        if not compare_digest(measurement, self._approved):
            raise ValueError("terminal files do not match the approved manifest")
