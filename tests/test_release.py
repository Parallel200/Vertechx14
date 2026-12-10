from dataclasses import dataclass, replace

import pytest
from argon2 import PasswordHasher

from ghostpaper.profile import Profile, load_profile
from ghostpaper.release.shares import Share, combine, deal, decode_shares, encode_shares
from ghostpaper.release.unlock import HubState, unlock
from ghostpaper.sealing.keys import generate_board_key, generate_device_key
from ghostpaper.sealing.package import Manifest, Package, seal

PAPER = b"Centre 42 exam paper"
PINS = ("1234", "5678")


@dataclass
class Scenario:
    profile: Profile
    package: Package
    manifest: Manifest
    trustees: list[Share]
    time_services: list[Share]
    hub: HubState

    def message(self, entries: list[Share]) -> bytes:
        return encode_shares(
            entries, exam=self.manifest["exam"], slot=self.manifest["slot"], profile=self.profile
        )

    def open(self, *messages: bytes, pins=PINS) -> bytes:
        return unlock(self.package, self.manifest, messages, profile=self.profile, hub=self.hub, pins=pins)


@pytest.fixture(scope="module")
def scenario():
    profile = load_profile()
    exam, slot, centre = profile.exam.id, 1, 42
    R, trustees, time_services, share_hashes = deal(profile, exam, slot)
    device_key, board_key = generate_device_key(), generate_board_key()
    package, manifest = seal(
        PAPER,
        R=R,
        device_pub=device_key.public_key(),
        exam=exam,
        slot=slot,
        centre=centre,
        version=1,
        board_key=board_key,
        share_hashes=share_hashes,
    )
    hasher = PasswordHasher()
    hub = HubState(centre, device_key, board_key.public_key(), (hasher.hash(PINS[0]), hasher.hash(PINS[1])))
    return Scenario(profile, package, manifest, trustees, time_services, hub)


@pytest.fixture
def quorum(scenario):
    return scenario.trustees[-3:] + scenario.time_services[-2:]


def test_quorum_opens_paper_in_92_bytes(scenario, quorum):
    message = scenario.message(quorum)
    assert len(message) == 92 <= scenario.profile.release.max_offline_payload_bytes
    assert scenario.open(message) == PAPER


@pytest.mark.parametrize(
    ("trustees", "time_services", "error"),
    [(2, 2, "at least 3 trustee"), (3, 0, "at least 2 time service"), (3, 1, "at least 2 time service")],
)
def test_each_group_needs_its_own_quorum(scenario, trustees, time_services, error):
    message = scenario.message(scenario.trustees[:trustees] + scenario.time_services[:time_services])
    with pytest.raises(ValueError, match=error):
        scenario.open(message)


@pytest.mark.parametrize("changed_field", ["exam", "slot"])
def test_replayed_message_and_shares_fail(scenario, changed_field):
    context = {"exam": scenario.manifest["exam"], "slot": scenario.manifest["slot"]}
    context[changed_field] = "OTHER" if changed_field == "exam" else 2
    _, trustees, time_services, _ = deal(scenario.profile, **context)
    entries = trustees[:3] + time_services[:2]
    replay = encode_shares(entries, profile=scenario.profile, **context)
    with pytest.raises(ValueError, match="different exam or slot"):
        scenario.open(replay)
    with pytest.raises(ValueError, match="trustee 1"):
        scenario.open(scenario.message(entries))


@pytest.mark.parametrize("index", [0, 4])
def test_tampered_share_names_holder(scenario, quorum, index):
    share = quorum[index]
    quorum[index] = replace(share, value=bytes([share.value[0] ^ 1]) + share.value[1:])
    with pytest.raises(ValueError, match=share.holder):
        scenario.open(scenario.message(quorum))


def test_repeat_shares_cannot_fill_a_quorum(scenario, quorum):
    with pytest.raises(ValueError, match="duplicate share for trustee 3"):
        scenario.open(scenario.message(quorum[:2] + quorum[3:]), scenario.message(quorum[:1]))


def test_wire_crc_and_profile_limit(scenario, quorum):
    message = scenario.message(quorum)
    damaged = message[:-1] + bytes([message[-1] ^ 1])
    with pytest.raises(ValueError, match="CRC"):
        scenario.open(damaged)
    limit = replace(scenario.profile.release, max_offline_payload_bytes=91)
    profile = replace(scenario.profile, release=limit)
    exam, slot = scenario.manifest["exam"], scenario.manifest["slot"]
    with pytest.raises(ValueError, match="payload limit"):
        encode_shares(quorum, exam=exam, slot=slot, profile=profile)
    with pytest.raises(ValueError, match="payload limit"):
        decode_shares(message, exam=exam, slot=slot, profile=profile)


def test_deal_and_combine_follow_profile_thresholds(scenario):
    release = replace(scenario.profile.release, trustee_threshold=2, time_service_threshold=1)
    profile = replace(scenario.profile, release=release)
    exam, slot = profile.exam.id, 1
    R, trustees, time_services, hashes = deal(profile, exam, slot)
    assert combine(trustees[-2:] + time_services[-1:], hashes, exam, slot, profile) == R


@pytest.mark.parametrize(("pins", "error"), [(PINS[:1], "two PINs"), ((PINS[0], "0000"), "PIN verification")])
def test_wrong_or_single_pin_fails(scenario, quorum, pins, error):
    with pytest.raises(ValueError, match=error):
        scenario.open(scenario.message(quorum), pins=pins)
