"""Decide which terminals may receive a paper."""

from collections.abc import Callable, Mapping
from hmac import compare_digest
from secrets import token_bytes
from time import monotonic

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePublicKey
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from ghostpaper.hub.quotes import verify_quote
from ghostpaper.sealing.terminals import BootApproval, TerminalManifest, approved_boot, approved_measurement
from ghostpaper.terminal.client import check_message
from ghostpaper.terminal.tpm import quoted_data

CHALLENGE_SECONDS = 60


class ChallengeGate[Key]:
    """Registered terminals and their single-use challenges."""

    def __init__(self, terminals: Mapping[str, Key], clock: Callable[[], float] = monotonic) -> None:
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

    def use_challenge(self, terminal_id: str, nonce: bytes) -> Key:
        """Consume the terminal's challenge and return its registered key."""
        key = self._terminals.get(terminal_id)
        if key is None:
            raise ValueError("terminal is not registered")
        expected, expires = self._challenges.pop(terminal_id, (b"", 0.0))
        if not compare_digest(expected, nonce) or self._clock() >= expires:
            raise ValueError("challenge is unknown, used or expired")
        return key


class TerminalGate(ChallengeGate[Ed25519PublicKey]):
    """Accept only terminals that report the board-approved client files."""

    def __init__(
        self,
        board_pub: Ed25519PublicKey,
        manifest: TerminalManifest,
        terminals: Mapping[str, Ed25519PublicKey],
        clock: Callable[[], float] = monotonic,
    ) -> None:
        super().__init__(terminals, clock)
        self._approved = approved_measurement(manifest, board_pub)

    def check(self, terminal_id: str, nonce: bytes, measurement: bytes, signature: bytes) -> None:
        """Raise ValueError unless this is a fresh answer from an approved, unmodified terminal."""
        key = self.use_challenge(terminal_id, nonce)
        try:
            key.verify(signature, check_message(nonce, measurement))
        except InvalidSignature as exc:
            raise ValueError("invalid terminal signature") from exc
        if not compare_digest(measurement, self._approved):
            raise ValueError("terminal files do not match the approved manifest")


class BootGate(ChallengeGate[EllipticCurvePublicKey]):
    """Accept only terminals whose TPM reports the board-approved boot."""

    def __init__(
        self,
        board_pub: Ed25519PublicKey,
        approval: BootApproval,
        terminals: Mapping[str, EllipticCurvePublicKey],
        clock: Callable[[], float] = monotonic,
        *,
        candidates: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(terminals, clock)
        self._approved = approved_boot(approval, board_pub)
        self._candidates = dict(candidates) if candidates is not None else None

    def candidate_for(self, terminal_id: str) -> str:
        return terminal_id if self._candidates is None else self._candidates[terminal_id]

    def check(
        self, terminal_id: str, nonce: bytes, measurement: bytes, signature: bytes, signing_key: bytes
    ) -> None:
        """Raise ValueError unless `measurement` is a fresh TPM quote of the approved boot.

        The quote also covers `signing_key`, the key this boot made for signing the answer sheet.
        """
        key = self.use_challenge(terminal_id, nonce)
        pcr_digest = verify_quote(key, quoted_data(nonce, signing_key), measurement, signature)
        if not compare_digest(pcr_digest, self._approved):
            raise ValueError("terminal did not boot the approved image")
