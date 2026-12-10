"""Run the offline release demo with the default exam profile."""

import os

from argon2 import PasswordHasher

from ghostpaper.integrity.translog import TransparencyLog
from ghostpaper.profile import load_profile
from ghostpaper.release.code import code_to_words, encode_code, words_to_code
from ghostpaper.release.shares import combine, deal, encode_shares, publish_shares
from ghostpaper.release.unlock import HubState, unlock, unlock_with_code
from ghostpaper.sealing.keys import generate_board_key, generate_device_key
from ghostpaper.sealing.package import seal


def main() -> None:
    profile = load_profile()
    translog_path = os.environ.get("GHOSTPAPER_TRANSLOG")
    translog = TransparencyLog(translog_path) if translog_path else None
    exam, slot = profile.exam.id, 1
    trustee_count = profile.release.trustee_threshold
    time_count = profile.release.time_service_threshold
    R, trustees, time_services, share_hashes = deal(profile, exam, slot)
    board_key, device_key = generate_board_key(), generate_device_key()
    paper = b"Exam paper for centre 1"
    package, manifest = seal(
        paper,
        R=R,
        device_pub=device_key.public_key(),
        exam=exam,
        slot=slot,
        centre=1,
        version=1,
        board_key=board_key,
        share_hashes=share_hashes,
        translog=translog,
    )
    pins = ("1379", "8264")
    hasher = PasswordHasher()
    hub = HubState(1, device_key, board_key.public_key(), (hasher.hash(pins[0]), hasher.hash(pins[1])))

    quorum = trustees[:trustee_count] + time_services[:time_count]
    published = publish_shares(quorum, exam=exam, slot=slot, profile=profile, translog=translog)
    scenarios = [
        (trustee_count, time_count, pins),
        (trustee_count - 1, time_count, pins),
        (trustee_count, 0, pins),
        (trustee_count, time_count - 1, pins),
        (trustee_count, time_count, pins[:1]),
    ]
    for trustee_shares, time_shares, entered_pins in scenarios:
        entries = trustees[:trustee_shares] + time_services[:time_shares]
        message = (
            published if entries == quorum else encode_shares(entries, exam=exam, slot=slot, profile=profile)
        )
        try:
            opened = unlock(
                package, manifest, [message], profile=profile, hub=hub, pins=entered_pins, translog=translog
            )
        except ValueError as exc:
            result = f"blocked ({exc})"
        else:
            result = f"opened {opened.decode()}"
        print(
            f"{trustee_shares} trustee + {time_shares} time service shares, "
            f"{len(entered_pins)} PINs: {result}"
        )
        if (trustee_shares, time_shares, entered_pins) == scenarios[0]:
            print(f"Release message: {len(message)} bytes")

    print("\nDelivery ladder")
    code = encode_code(combine(quorum, manifest["share_hashes"], exam, slot, profile), exam, slot)
    phone_words = " ".join(code_to_words(code))
    print(f"SMS/QR ({len(code)} bytes): {code.hex()}")
    print(f"Phone (17 words): {phone_words}")
    opened = unlock_with_code(
        package, manifest, words_to_code(phone_words), hub=hub, pins=pins, translog=translog
    )
    print(f"Typed words opened {opened.decode()}")

    print("Contingency paper for a centre unreachable at release time")
    contingency_slot = 2
    R, contingency_trustees, contingency_time, share_hashes = deal(profile, exam, contingency_slot)
    contingency_package, contingency_manifest = seal(
        b"Contingency paper for centre 1",
        R=R,
        device_pub=device_key.public_key(),
        exam=exam,
        slot=contingency_slot,
        centre=hub.centre,
        version=1,
        board_key=board_key,
        share_hashes=share_hashes,
        translog=translog,
    )
    for count in (trustee_count - 1, trustee_count):
        entries = contingency_trustees[:count] + contingency_time[:time_count]
        if count == trustee_count:
            message = publish_shares(
                entries,
                exam=exam,
                slot=contingency_slot,
                profile=profile,
                translog=translog,
                contingency_centre=hub.centre,
            )
        else:
            message = encode_shares(entries, exam=exam, slot=contingency_slot, profile=profile)
        try:
            opened = unlock(
                contingency_package,
                contingency_manifest,
                [message],
                profile=profile,
                hub=hub,
                pins=pins,
                translog=translog,
            )
        except ValueError as exc:
            result = f"blocked ({exc})"
        else:
            result = f"opened {opened.decode()}"
        print(f"{count} trustee + {time_count} time service shares: {result}")


if __name__ == "__main__":
    main()
