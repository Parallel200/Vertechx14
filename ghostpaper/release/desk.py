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
from urllib.parse import urlsplit

import uvicorn
from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from ghostpaper.exam_folder import CONTINGENCY_SLOT, MAIN_SLOT, holder_name, load_board
from ghostpaper.integrity.translog import TransparencyLog
from ghostpaper.localweb import LOCAL_NAMES, local_pages, read_form
from ghostpaper.profile import Profile, load_profile
from ghostpaper.release.code import code_to_words, encode_code
from ghostpaper.release.phone import CallSettings, call_in_background
from ghostpaper.release.shares import (
    TIME_SERVICE,
    TRUSTEE,
    Share,
    _share_hash,
    combine,
    decode_shares,
    encode_shares,
    publish_shares,
)

MAIN = "main"


def release_slot(key: str) -> int:
    return MAIN_SLOT if key == MAIN else CONTINGENCY_SLOT


def early_refusal(name: str, starts_at: datetime) -> str:
    return f"{name} refuses: the exam starts at {starts_at:%d %b %Y %H:%M %Z}"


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
        self,
        exam_folder: Path,
        *,
        profile: Profile | None = None,
        now: Callable[[], datetime] = _utc_now,
        on_publish: Callable[[str, "Published"], None] | None = None,
    ) -> None:
        self.profile = profile or load_profile()
        self.board = load_board(exam_folder)
        self.info = self.board.info
        self._shares: dict[str, list[Share]] = {}
        self.translog = TransparencyLog(self.board.translog)
        self.path = exam_folder / "release.json"
        self.now = now
        self.on_publish = on_publish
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

    def _quorum(self, approved: list[Share]) -> list[Share] | None:
        """Return the first shares that meet both thresholds, so the message never changes later."""
        limits = {
            TRUSTEE: self.profile.release.trustee_threshold,
            TIME_SERVICE: self.profile.release.time_service_threshold,
        }
        shares = []
        for group, needed in limits.items():
            group_shares = [share for share in approved if share.group == group]
            if len(group_shares) < needed:
                return None
            shares += group_shares[:needed]
        return shares

    def approve(self, key: str, share: Share) -> None:
        """Accept one holder's share and publish when both thresholds are met."""
        just_published = False
        with self._lock:
            if key not in self.releases:
                raise ValueError("unknown release")
            share.validate()
            name = holder_name(share.group, share.index)
            approved, now = self.releases[key], self.now()
            received = self._shares.get(key, [])
            if any(entry.holder == share.holder for entry in received):
                raise ValueError(f"{name} has already approved this release")
            slot, exam = release_slot(key), self.info.exam
            if self.board.share_hashes[slot].get(share.holder) != _share_hash(share, exam, slot):
                raise ValueError("share does not match the published hash")
            if share.group == TIME_SERVICE and now < self.info.starts_at:
                raise ValueError(early_refusal(name, self.info.starts_at))
            updated = {
                **approved,
                name: now.astimezone(self.info.starts_at.tzinfo).isoformat(timespec="seconds"),
            }
            received = [*received, share]
            shares = self._quorum(received)
            if shares is not None and self._quorum(received[:-1]) is None:
                publish_shares(
                    shares,
                    exam=exam,
                    slot=slot,
                    profile=self.profile,
                    translog=self.translog,
                    contingency_centre=None if key == MAIN else int(key[1:]),
                )
                just_published = True
            self._save({**self.releases, key: updated})
            self._shares[key] = received
        if just_published and self.on_publish is not None:
            self.on_publish(key, self.published(key))

    def published(self, key: str) -> Published | None:
        slot, exam = release_slot(key), self.info.exam
        shares = self._quorum(self._shares.get(key, []))
        if shares is None:
            return None
        message = encode_shares(shares, exam=exam, slot=slot, profile=self.profile)
        R = combine(shares, self.board.share_hashes[slot], exam, slot, self.profile)
        return Published(message.hex(), len(message), code_to_words(encode_code(R, exam, slot)))

    def groups(self, key: str) -> list[tuple[str, int, list[str]]]:
        release = self.profile.release
        return [
            (
                title,
                needed,
                [
                    holder_name(group, share.index)
                    for share in self._shares.get(key, [])
                    if share.group == group
                ],
            )
            for title, group, needed in (
                ("trustees", TRUSTEE, release.trustee_threshold),
                ("time services", TIME_SERVICE, release.time_service_threshold),
            )
        ]


def _approval_post(request: Request) -> bool | None:
    if request.url.path != "/approve":
        return None
    # A cross-site browser cannot send application/json without a CORS preflight,
    # which the desk never allows.
    if request.headers.getlist("content-type") != ["application/json"]:
        return False
    origins = request.headers.getlist("origin")
    if not origins:
        return True
    try:
        origin = urlsplit(origins[0])
        return (
            len(origins) == 1
            and origin.scheme in ("http", "https")
            and origin.hostname in LOCAL_NAMES
            and origins[0] == f"{origin.scheme}://{origin.netloc}"
            and origin.username is None
            and origin.password is None
        )
    except ValueError:
        return False


def create_app(desk: ReleaseDesk) -> FastAPI:
    app = FastAPI(title="Ghost Paper release desk", docs_url=None, redoc_url=None, openapi_url=None)
    templates = local_pages(app, Path(__file__).resolve().parent / "templates", post_allowed=_approval_post)
    Form = Annotated[dict[str, str], Depends(read_form)]

    def page(request: Request, error: str | None = None) -> HTMLResponse:
        with desk._lock:
            context = {
                "info": desk.info,
                "started": desk.now() >= desk.info.starts_at,
                "releases": [
                    (
                        key,
                        approved,
                        desk.groups(key),
                        desk.published(key),
                        len(desk._shares.get(key, [])) < len(approved),
                    )
                    for key, approved in desk.releases.items()
                ],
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

    @app.get("/status")
    def status() -> dict:
        with desk._lock:
            return {
                "exam": desk.info.exam,
                "starts_at": desk.info.starts_at.isoformat(),
                "releases": {
                    key: {
                        "approved": list(approved),
                        "published": desk._quorum(desk._shares.get(key, [])) is not None,
                    }
                    for key, approved in desk.releases.items()
                },
            }

    @app.post("/approve", response_model=None)
    async def approve(request: Request) -> dict | JSONResponse:
        try:
            data = await request.json()
            key = data["release"]
            if not isinstance(key, str) or key not in desk.releases:
                raise ValueError("unknown release")
            (share,) = decode_shares(
                bytes.fromhex(data["share"]),
                exam=desk.info.exam,
                slot=release_slot(key),
                profile=desk.profile,
            )
            desk.approve(key, share)
        except (KeyError, TypeError):
            return JSONResponse({"reason": "invalid approval"}, status_code=409)
        except ValueError as exc:
            return JSONResponse({"reason": str(exc)}, status_code=409)
        return {"ok": True}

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
        calls = CallSettings.from_env()
    except ValueError as exc:
        parser.error(str(exc))
    on_publish = None
    if calls is not None:

        def on_publish(key: str, published: Published) -> None:
            if key == MAIN:
                call_in_background(calls, desk.info.exam, published.words)

    try:
        desk = ReleaseDesk(args.exam, on_publish=on_publish)
    except (OSError, ValueError, KeyError) as exc:
        parser.error(f"cannot open the exam folder: {exc}")
    print(f"Release desk: http://127.0.0.1:{args.port}")
    if calls is None:
        print("Release calls: off (Twilio settings not set)")
    else:
        print(
            f"Release calls: on, {len(calls.to_numbers)} number(s) will be called when the main release opens"
        )
    uvicorn.run(create_app(desk), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
