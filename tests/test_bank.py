import json
import re
from collections import Counter
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from ghostpaper.bank import load_bank, make_bank, save_bank
from ghostpaper.profile import DEFAULT_PROFILE, load_profile


def test_bank_counts_and_setter_balance() -> None:
    profile = load_profile(DEFAULT_PROFILE)
    config = profile.bank
    bank = make_bank(profile=profile)
    assert len(bank.questions) == config.items == 3000
    assert len(bank.main_pool()) == 2400
    assert len(bank.reserve_pool()) == config.topics * config.reserve_per_topic
    assert Counter(q.setter for q in bank.questions) == dict.fromkeys(range(config.setters), 75)

    for topic in range(config.topics):
        reserve = bank.by_topic(topic, reserve=True)
        all_items = bank.by_topic(topic) + reserve
        assert len(reserve) == config.reserve_per_topic == 60
        assert len(all_items) == config.items // config.topics == 300
        counts = Counter(q.setter for q in all_items)
        assert set(counts) == set(range(config.setters))
        assert set(counts.values()) == {7, 8}


def test_question_ids_and_options() -> None:
    bank = make_bank(profile=load_profile(DEFAULT_PROFILE))
    assert len({q.qid for q in bank.questions}) == len(bank.questions)
    for q in bank.questions:
        assert re.fullmatch(rf"T{q.topic:02d}-Q[0-9]{{4}}", q.qid)
        assert bank.get(q.qid) is q
        assert len(q.options) == len(set(q.options)) == 4
        assert 0 <= q.answer < 4
        first, second = (int(fact.split()[0]) for fact in q.facts)
        assert int(q.options[q.answer].split()[0]) == first + second
        assert all(fact in q.text for fact in q.facts)


def test_bank_is_deterministic() -> None:
    profile = load_profile(DEFAULT_PROFILE)
    assert make_bank(12, profile) == make_bank(12, profile)
    assert make_bank(12, profile) != make_bank(13, profile)


def test_bank_round_trip(tmp_path: Path) -> None:
    bank = make_bank(profile=load_profile(DEFAULT_PROFILE))
    path = tmp_path / "bank.jsonl"
    save_bank(bank, path)
    loaded = load_bank(path)
    assert loaded == bank
    assert loaded.get(bank.questions[0].qid) == bank.questions[0]


@pytest.mark.parametrize("changes", [{"answer": 4}, {"options": ["only one"]}, {"text": None}])
def test_load_bank_rejects_malformed_record(tmp_path: Path, changes: dict[str, object]) -> None:
    record = asdict(make_bank(profile=load_profile(DEFAULT_PROFILE)).questions[0])
    record.update(changes)
    path = tmp_path / "bad.jsonl"
    path.write_text(json.dumps(record) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="line 1"):
        load_bank(path)


def test_make_bank_rejects_impossible_setter_split() -> None:
    profile = load_profile(DEFAULT_PROFILE)
    invalid = replace(profile, bank=replace(profile.bank, items_per_setter=74))
    with pytest.raises(ValueError, match="balanced setter split"):
        make_bank(profile=invalid)


def test_make_bank_uses_custom_profile_counts() -> None:
    profile = load_profile(DEFAULT_PROFILE)
    custom = replace(
        profile,
        bank=replace(profile.bank, items=12, topics=3, setters=3, items_per_setter=4, reserve_per_topic=1),
    )
    bank = make_bank(profile=custom)
    assert len(bank.questions) == 12
    for topic in range(3):
        reserve = bank.by_topic(topic, reserve=True)
        assert len(reserve) == 1
        items = bank.by_topic(topic) + reserve
        assert Counter(q.setter for q in items) == {setter: 1 + (setter == topic) for setter in range(3)}
        assert all(q.text.startswith(f"[Topic {topic + 1}]") for q in items)
