"""Release desk: holders approve a release, then the desk shows the message and the 17 words.

Run `python -m ghostpaper.release.desk exam/` and open the printed address on the same computer.
"""

import argparse
import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Annotated

import uvicorn
from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ghostpaper.exam_folder import CONTINGENCY_SLOT, MAIN_SLOT, Holder, load_board, load_holders
from ghostpaper.integrity.translog import TransparencyLog
from ghostpaper.localweb import local_pages, read_form
from ghostpaper.profile import Profile, load_profile
from ghostpaper.release.code import code_to_words, encode_code
from ghostpaper.release.shares import (
    TIME_SERVICE,
    TRUSTEE,
    Share,
    _share_hash,
    combine,
    encode_shares,
    publish_shares,
)

MAIN = "main"


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Published:
    message: str
    size: int
    words: list[str]


class ReleaseDesk:
    """Approvals are saved in `release.json` as holder names and times, never as shares."""

    def __init__(
        self, exam_folder: Path, *, profile: Profile | None = None, now: Callable[[], datetime] = _utc_now
    ) -> None:
        self.profile = profile or load_profile()
        self.board = load_board(exam_folder)
        self.info = self.board.info
        self.holders = {holder.name: holder for holder in load_holders(exam_folder)}
        self.translog = TransparencyLog(self.board.translog)
        self.path = exam_folder / "release.json"
        self.now = now
        self._lock = Lock()
        self.releases: dict[str, dict[str, str]] = {MAIN: {}}
        if self.path.exists():
            self.releases = json.loads(self.path.read_text(encoding="utf-8"))

    def _save(self, releases: dict[str, dict[str, str]]) -> None:
        temp = self.path.with_suffix(".tmp")
        with temp.open("w", encoding="utf-8") as file:
            json.dump(releases, file, indent=2)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, self.path)
        self.releases = releases

    def open_contingency(self, centre: str) -> None:
        """Ask the holders to approve the reserve paper for one centre."""
        digits = centre.strip().upper().removeprefix("C")
        if not (digits.isascii() and digits.isdigit() and 1 <= int(digits) <= self.info.centres):
            raise ValueError(f"centre must be a number from 1 to {self.info.centres}")
        key = f"C{int(digits):03d}"
        with self._lock:
            if key not in self.releases:
                self._save({**self.releases, key: {}})

    def _quorum(self, slot: int, approved: dict[str, str]) -> list[Share] | None:
        """Return the first shares that meet both thresholds, so the message never changes later."""
        holders = [self.holders[name] for name in approved]
        limits = {
            TRUSTEE: self.profile.release.trustee_threshold,
            TIME_SERVICE: self.profile.release.time_service_threshold,
        }
        shares = []
        for group, needed in limits.items():
            group_shares = [holder.shares[slot] for holder in holders if holder.group == group]
            if len(group_shares) < needed:
                return None
            shares += group_shares[:needed]
        return shares

    def release(self, key: str, name: str) -> None:
        """Release one holder's share. The release is published when both thresholds are met."""
        with self._lock:
            if key not in self.releases or name not in self.holders:
                raise ValueError("unknown release or holder")
            approved, holder, now = self.releases[key], self.holders[name], self.now()
            if name in approved:
                raise ValueError(f"{name} has already released this share")
            if holder.group == TIME_SERVICE and now < self.info.starts_at:
                raise ValueError(
                    f"{name} refuses: the exam starts at {self.info.starts_at:%d %b %Y %H:%M %Z}"
                )
            slot, exam = MAIN_SLOT if key == MAIN else CONTINGENCY_SLOT, self.info.exam
            share = holder.shares[slot]
            if self.board.share_hashes[slot].get(share.holder) != _share_hash(share, exam, slot):
                raise ValueError(f"share hash does not match for {share.holder}")
            updated = {
                **approved,
                name: now.astimezone(self.info.starts_at.tzinfo).isoformat(timespec="seconds"),
            }
            shares = self._quorum(slot, updated)
            if shares is not None and self._quorum(slot, approved) is None:
                publish_shares(
                    shares,
                    exam=exam,
                    slot=slot,
                    profile=self.profile,
                    translog=self.translog,
                    contingency_centre=None if key == MAIN else int(key[1:]),
                )
            self._save({**self.releases, key: updated})

    def published(self, key: str) -> Published | None:
        slot, exam = MAIN_SLOT if key == MAIN else CONTINGENCY_SLOT, self.info.exam
        shares = self._quorum(slot, self.releases[key])
        if shares is None:
            return None
        message = encode_shares(shares, exam=exam, slot=slot, profile=self.profile)
        R = combine(shares, self.board.share_hashes[slot], exam, slot, self.profile)
        return Published(message.hex(), len(message), code_to_words(encode_code(R, exam, slot)))

    def groups(self) -> list[tuple[str, int, list[Holder]]]:
        release = self.profile.release
        return [
            (title, needed, [holder for holder in self.holders.values() if holder.group == group])
            for title, group, needed in (
                ("Trustees", TRUSTEE, release.trustee_threshold),
                ("Time services", TIME_SERVICE, release.time_service_threshold),
            )
        ]


def create_app(desk: ReleaseDesk) -> FastAPI:
    app = FastAPI(title="Ghost Paper release desk", docs_url=None, redoc_url=None, openapi_url=None)
    templates = local_pages(app, Path(__file__).resolve().parent / "templates")
    Form = Annotated[dict[str, str], Depends(read_form)]

    def page(request: Request, error: str | None = None) -> HTMLResponse:
        context = {
            "info": desk.info,
            "started": desk.now() >= desk.info.starts_at,
            "groups": desk.groups(),
            "releases": [(key, approved, desk.published(key)) for key, approved in desk.releases.items()],
            "error": error,
        }
        status_code = 200 if error is None else 409
        return templates.TemplateResponse(request, "desk.html", context, status_code=status_code)

    def act(request: Request, action: Callable[[], None]) -> HTMLResponse | RedirectResponse:
        try:
            action()
        except ValueError as exc:
            return page(request, str(exc))
        return RedirectResponse("/", status_code=303)

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> HTMLResponse:
        return page(request)

    @app.post("/release", response_model=None)
    def release(request: Request, form: Form) -> HTMLResponse | RedirectResponse:
        return act(request, lambda: desk.release(form.get("release", ""), form.get("holder", "")))

    @app.post("/contingency", response_model=None)
    def contingency(request: Request, form: Form) -> HTMLResponse | RedirectResponse:
        return act(request, lambda: desk.open_contingency(form.get("centre", "")))

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve the release desk on this computer.")
    parser.add_argument("exam", type=Path, help="exam folder written by ghostpaper.setup")
    parser.add_argument("--port", type=int, default=8070)
    args = parser.parse_args()
    try:
        desk = ReleaseDesk(args.exam)
    except (OSError, ValueError, KeyError) as exc:
        parser.error(f"cannot open the exam folder: {exc}")
    print(f"Release desk: http://127.0.0.1:{args.port}")
    uvicorn.run(create_app(desk), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
