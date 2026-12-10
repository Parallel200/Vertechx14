"""Deal and reconstruct releases, with a compact offline message."""

from binascii import crc_hqx
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from hashlib import sha256
from secrets import token_bytes

from Crypto.Protocol.SecretSharing import Shamir
from Crypto.Util.strxor import strxor

from ghostpaper.integrity.translog import TransparencyLog
from ghostpaper.profile import Profile

TRUSTEE = 0
TIME_SERVICE = 1
GROUP_NAMES = {TRUSTEE: "trustee", TIME_SERVICE: "time service"}
VERSION = 1
HEADER_SIZE = 7
SHARE_SIZE = 16
ENTRY_SIZE = 1 + SHARE_SIZE
MAX_ENTRIES = 5
MAX_INDEX = 127


@dataclass(frozen=True)
class Share:
    group: int
    index: int
    value: bytes

    @property
    def holder(self) -> str:
        return f"{GROUP_NAMES.get(self.group, 'unknown group')} {self.index}"

    def validate(self) -> None:
        if self.group not in GROUP_NAMES or not 1 <= self.index <= MAX_INDEX or len(self.value) != SHARE_SIZE:
            raise ValueError(f"invalid share for {self.holder}")


def _share_hash(share: Share, exam: str, slot: int) -> str:
    return sha256(
        bytes((share.group, share.index)) + exam.encode() + bytes((slot,)) + share.value
    ).hexdigest()


def deal(profile: Profile, exam: str, slot: int) -> tuple[bytes, list[Share], list[Share], dict[str, str]]:
    release = profile.release
    if max(release.trustees, release.time_services) > MAX_INDEX:
        raise ValueError(f"each release group supports at most {MAX_INDEX} holders")
    trustee_secret = token_bytes(SHARE_SIZE)
    time_secret = token_bytes(SHARE_SIZE)
    trustees = [
        Share(TRUSTEE, index, value)
        for index, value in Shamir.split(release.trustee_threshold, release.trustees, trustee_secret)
    ]
    time_services = [
        Share(TIME_SERVICE, index, value)
        for index, value in Shamir.split(release.time_service_threshold, release.time_services, time_secret)
    ]
    hashes = {share.holder: _share_hash(share, exam, slot) for share in trustees + time_services}
    return strxor(trustee_secret, time_secret), trustees, time_services, hashes


def exam_tag(exam: str) -> bytes:
    return sha256(exam.encode()).digest()[:3]


def _header_prefix(exam: str, slot: int) -> bytes:
    return bytes((VERSION,)) + exam_tag(exam) + bytes((slot,))


def crc16(data: bytes) -> bytes:
    return crc_hqx(data, 0xFFFF).to_bytes(2, "big")


def _check_length(size: int, profile: Profile) -> None:
    if size > profile.release.max_offline_payload_bytes:
        raise ValueError("release message exceeds the offline payload limit")
    body_size = size - HEADER_SIZE
    count, extra = divmod(body_size, ENTRY_SIZE)
    if not 0 <= count <= MAX_ENTRIES or extra:
        raise ValueError("invalid release message length")


def encode_shares(entries: Sequence[Share], *, exam: str, slot: int, profile: Profile) -> bytes:
    _check_length(HEADER_SIZE + len(entries) * ENTRY_SIZE, profile)
    prefix = _header_prefix(exam, slot)
    body = bytearray()
    for share in entries:
        share.validate()
        body.append(share.group << 7 | share.index)
        body.extend(share.value)
    return prefix + crc16(prefix + body) + body


def publish_shares(
    entries: Sequence[Share],
    *,
    exam: str,
    slot: int,
    profile: Profile,
    translog: TransparencyLog | None = None,
    contingency_centre: int | None = None,
) -> bytes:
    """Encode a release message and log its publication when a log is configured."""
    message = encode_shares(entries, exam=exam, slot=slot, profile=profile)
    if translog is not None:
        data = {
            "exam": exam,
            "slot": slot,
            "trustees": sum(share.group == TRUSTEE for share in entries),
            "time_services": sum(share.group == TIME_SERVICE for share in entries),
            "message_sha256": sha256(message).hexdigest(),
        }
        if contingency_centre is None:
            translog.append("shares_published", data)
        else:
            translog.append("contingency_release", {**data, "centre": contingency_centre})
    return message


def decode_shares(message: bytes, *, exam: str, slot: int, profile: Profile) -> list[Share]:
    _check_length(len(message), profile)
    prefix, checksum, body = message[:5], message[5:HEADER_SIZE], message[HEADER_SIZE:]
    if checksum != crc16(prefix + body):
        raise ValueError("invalid release message CRC")
    if message[0] != VERSION:
        raise ValueError("unsupported release message version")
    if prefix != _header_prefix(exam, slot):
        raise ValueError("release message is for a different exam or slot")

    entries = []
    for offset in range(0, len(body), ENTRY_SIZE):
        group_index = body[offset]
        share = Share(group_index >> 7, group_index & MAX_INDEX, body[offset + 1 : offset + ENTRY_SIZE])
        share.validate()
        entries.append(share)
    return entries


def combine(
    entries: Iterable[Share], share_hashes: Mapping[str, str], exam: str, slot: int, profile: Profile
) -> bytes:
    release = profile.release
    limits = (release.trustees, release.time_services)
    groups: tuple[dict[int, bytes], dict[int, bytes]] = ({}, {})
    for share in entries:
        share.validate()
        if share.index > limits[share.group] or share_hashes.get(share.holder) != _share_hash(
            share, exam, slot
        ):
            raise ValueError(f"share hash does not match for {share.holder}")
        group = groups[share.group]
        if share.index in group:
            raise ValueError(f"duplicate share for {share.holder}")
        group[share.index] = share.value

    thresholds = (release.trustee_threshold, release.time_service_threshold)
    for group, threshold in enumerate(thresholds):
        if len(groups[group]) < threshold:
            raise ValueError(f"need at least {threshold} {GROUP_NAMES[group]} shares")
    trustee_secret = Shamir.combine(list(groups[TRUSTEE].items())[: release.trustee_threshold])
    time_secret = Shamir.combine(list(groups[TIME_SERVICE].items())[: release.time_service_threshold])
    return strxor(trustee_secret, time_secret)
