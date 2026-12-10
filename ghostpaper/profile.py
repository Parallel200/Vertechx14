"""Load and validate an exam profile (all fixed conditions in one place)."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PROFILE = Path(__file__).resolve().parent.parent / "profiles" / "vertechx14.toml"
MODES = {"per-centre", "few-sets", "national"}


@dataclass(frozen=True)
class Exam:
    id: str
    name: str
    mode: str
    tiers: int


@dataclass(frozen=True)
class Centres:
    count: int
    offline_fraction: float


@dataclass(frozen=True)
class Bank:
    items: int
    topics: int
    setters: int
    items_per_setter: int
    reserve_per_topic: int


@dataclass(frozen=True)
class Paper:
    questions: int
    per_topic: int
    marks_each: int
    max_per_setter: int
    max_pairwise_overlap: int
    max_score_spread: float


@dataclass(frozen=True)
class Release:
    trustees: int
    trustee_threshold: int
    time_services: int
    time_service_threshold: int
    max_offline_payload_bytes: int


@dataclass(frozen=True)
class Profile:
    exam: Exam
    centres: Centres
    bank: Bank
    paper: Paper
    release: Release

    def validate(self) -> None:
        """Raise ValueError if the profile is internally inconsistent."""
        b, p, r = self.bank, self.paper, self.release
        checks = [
            (self.exam.mode in MODES, f"mode must be one of {sorted(MODES)}"),
            (self.exam.tiers >= 1, "tiers must be >= 1"),
            (self.centres.count > 0, "centres.count must be > 0"),
            (0 <= self.centres.offline_fraction <= 1, "offline_fraction must be in [0, 1]"),
            (b.items == b.setters * b.items_per_setter, "bank.items must equal setters * items_per_setter"),
            (b.items % b.topics == 0, "bank.items must divide evenly across topics"),
            (0 <= b.reserve_per_topic < b.items // b.topics, "reserve_per_topic must leave a main pool"),
            (p.questions == b.topics * p.per_topic, "paper.questions must equal topics * per_topic"),
            (1 <= p.max_per_setter <= p.questions, "max_per_setter out of range"),
            (b.setters * p.max_per_setter >= p.questions, "setter cap makes a full paper impossible"),
            (0 <= p.max_pairwise_overlap <= p.questions, "max_pairwise_overlap out of range"),
            (p.max_score_spread >= 0, "max_score_spread must be >= 0"),
            (1 <= r.trustee_threshold <= r.trustees, "trustee_threshold out of range"),
            (1 <= r.time_service_threshold <= r.time_services, "time_service_threshold out of range"),
            (r.max_offline_payload_bytes > 0, "max_offline_payload_bytes must be > 0"),
        ]
        errors = [msg for ok, msg in checks if not ok]
        if errors:
            raise ValueError("invalid exam profile: " + "; ".join(errors))


def load_profile(path: str | os.PathLike[str] | None = None) -> Profile:
    """Load a profile from `path`, $GHOSTPAPER_PROFILE, or the default profile."""
    path = Path(path or os.environ.get("GHOSTPAPER_PROFILE") or DEFAULT_PROFILE)
    with path.open("rb") as f:
        raw = tomllib.load(f)
    try:
        profile = Profile(
            exam=Exam(**raw["exam"]),
            centres=Centres(**raw["centres"]),
            bank=Bank(**raw["bank"]),
            paper=Paper(**raw["paper"]),
            release=Release(**raw["release"]),
        )
    except (KeyError, TypeError) as e:
        raise ValueError(f"invalid exam profile {path}: {e}") from e
    profile.validate()
    return profile
