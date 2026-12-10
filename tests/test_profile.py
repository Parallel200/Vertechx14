import dataclasses

import pytest

from ghostpaper.profile import load_profile


def test_default_profile_matches_fixed_conditions():
    p = load_profile()
    assert p.centres.count == 500
    assert p.centres.offline_fraction == 0.20
    assert (p.bank.items, p.bank.topics, p.bank.setters, p.bank.items_per_setter) == (3000, 10, 40, 75)
    assert (p.paper.questions, p.paper.per_topic, p.paper.marks_each, p.paper.max_per_setter) == (90, 9, 1, 6)
    assert (p.release.trustees, p.release.trustee_threshold) == (5, 3)
    assert p.release.max_offline_payload_bytes == 200


def test_inconsistent_profile_is_rejected():
    p = load_profile()
    bad = dataclasses.replace(p, paper=dataclasses.replace(p.paper, questions=91))
    with pytest.raises(ValueError, match="topics \\* per_topic"):
        bad.validate()


def test_threshold_above_holders_is_rejected():
    p = load_profile()
    bad = dataclasses.replace(p, release=dataclasses.replace(p.release, trustee_threshold=6))
    with pytest.raises(ValueError, match="trustee_threshold"):
        bad.validate()
