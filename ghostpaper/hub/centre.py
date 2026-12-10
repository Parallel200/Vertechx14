"""Run one centre's exam from its folder: unlock, start, close and send the answers."""

import json
import os
from base64 import b64decode
from dataclasses import replace
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from pathlib import Path
from threading import Lock
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI

from ghostpaper.exam_folder import load_centre
from ghostpaper.hub.exam import ExamSession
from ghostpaper.hub.terminals import BootGate, TerminalGate
from ghostpaper.integrity.audit import AuditLog
from ghostpaper.integrity.translog import TransparencyLog
from ghostpaper.profile import load_profile
from ghostpaper.release.attempts import PinAttempts
from ghostpaper.release.code import WORD_COUNT, decode_code, words_to_code
from ghostpaper.release.unlock import unlock, unlock_with_code

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def read_release(text: str) -> tuple[int, bytes, bool]:
    """Return the slot, the bytes and whether they are the spoken code, from words, hex or base64."""
    words = text.split()
    if len(words) == WORD_COUNT and all(word.isalpha() for word in words):
        code = words_to_code(words)
        return decode_code(code)[1], code, True
    compact = "".join(words)
    try:
        message = bytes.fromhex(compact)
    except ValueError:
        try:
            message = b64decode(compact, validate=True)
        except ValueError:
            message = b""
    if len(message) < 5:
        raise ValueError(f"paste the whole release message, or type all {WORD_COUNT} words")
    return message[4], message, False


def board_address(url: str) -> tuple[type[HTTPConnection], str]:
    """Check the board's address. Answers may cross a network only over HTTPS."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("the board address must look like https://board.example")
    if parts.scheme == "http" and parts.hostname not in LOCAL_HOSTS:
        raise ValueError("the board address must use https unless the board is on this computer")
    return (HTTPSConnection if parts.scheme == "https" else HTTPConnection), parts.netloc


class Centre:
    """The operator's steps for the hub app. The open paper stays in memory."""

    def __init__(
        self,
        folder: Path,
        app: FastAPI,
        *,
        board: str = "http://127.0.0.1:8000",
        check: Literal["files", "boot"] = "files",
    ) -> None:
        board_address(board)
        self.folder = load_centre(folder)
        self.check = check
        board_pub = self.folder.hub.board_pub
        if check == "boot":
            boot = self.folder.boot
            if boot is None:
                raise ValueError("centre folder has no boot data; run ghostpaper.setup boot first")
            if not boot.terminals:
                raise ValueError("centre folder has no registered TPM keys")
            if boot.terminals.keys() - self.folder.terminals.keys():
                raise ValueError("centre folder contains TPM keys for unknown candidates")
            gate = BootGate(
                board_pub,
                boot.approval,
                {terminal.identity: terminal.key for terminal in boot.terminals.values()},
                candidates={terminal.identity: candidate for candidate, terminal in boot.terminals.items()},
            )
        else:
            gate = TerminalGate(board_pub, self.folder.terminal_manifest, self.folder.terminals)
        self.board = board
        self.name = f"C{self.folder.hub.centre:03d}"
        self.upload = folder / "upload.json"  # signed close record and sheets, written at close
        self.translog = TransparencyLog(self.folder.translog)
        # Kept on disk, so a restart does not reset the delay. The log is private to the centre.
        attempts = PinAttempts(folder / "pin-attempts.sqlite", AuditLog(folder / "audit.jsonl"))
        self._hub = replace(self.folder.hub, pin_attempts=attempts)
        self.sent: str | None = None
        self._app = app
        self._paper: tuple[int, bytes] | None = None
        self._session: ExamSession | None = None
        self._lock = Lock()
        app.state.translog = self.translog
        app.state.exam = app.state.paper = None
        app.state.terminal_gate = gate

    @property
    def step(self) -> str:
        if self.upload.exists():
            return "closed"
        if self._session is not None:
            return "running"
        return "locked" if self._paper is None else "unlocked"

    def status(self) -> dict[str, Any]:
        """Return what the operator may see: never the paper, a share or an answer."""
        step = self.step
        record = None
        if step == "closed":
            upload = json.loads(self.upload.read_text(encoding="utf-8"))
            submitted = len(upload["sheets"])
            record = b64decode(upload["close_record"]).hex()
        else:
            submitted = self._session.submitted() if self._session is not None else 0
        return {
            "exam": self.folder.info.exam,
            "centre": self.name,
            "starts_at": f"{self.folder.info.starts_at:%d %B %Y, %H:%M (UTC%z)}",
            "step": step,
            "slot": self._session.slot if self._session else self._paper[0] if self._paper else None,
            "candidates": len(self.folder.terminals),
            "submitted": submitted,
            "interrupted": step in ("locked", "unlocked") and self.folder.answers.exists(),
            "close_record": record,
            "board": self.board,
            "sent": self.sent,
        }

    def unlock(self, release: str, pins: tuple[str, str]) -> None:
        with self._lock:
            if self.step not in ("locked", "unlocked"):
                raise ValueError(f"the exam is already {self.step}")
            slot, message, is_code = read_release(release)
            if slot not in self.folder.packages:
                raise ValueError("release is for a different exam or slot")
            package, manifest = self.folder.packages[slot], self.folder.manifests[slot]
            options = {"hub": self._hub, "pins": pins, "translog": self.translog}
            if is_code:
                paper = unlock_with_code(package, manifest, message, **options)
            else:
                paper = unlock(package, manifest, [message], profile=load_profile(), **options)
            self._paper = slot, paper

    def start(self) -> None:
        """Let approved terminals fetch the paper. After a restart, this continues the same exam."""
        with self._lock:
            if self.step != "unlocked":
                raise ValueError("unlock the paper first" if self.step == "locked" else "already started")
            slot, paper = self._paper
            self._session = ExamSession(
                self.folder.answers,
                exam=self.folder.info.exam,
                slot=slot,
                centre=self.folder.hub.centre,
                paper=paper,
                terminals=self.folder.terminals if self.check == "files" else {},
                hub_key=self.folder.hub_key,
                translog=self.translog,
            )
            self._app.state.exam = self._session

    def close(self) -> None:
        """Stop submissions, sign the close record and keep the upload on disk."""
        with self._lock:
            if self.step != "running":
                raise ValueError(
                    "the exam is already closed" if self.step == "closed" else "no exam is running"
                )
            self._session.close()
            staging = self.upload.with_suffix(".tmp")
            with os.fdopen(os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as file:
                json.dump(self._session.export_upload(), file)
                file.flush()
                os.fsync(file.fileno())
            staging.replace(self.upload)

    def send(self) -> None:
        """Send the signed close record and the answers to the board. Safe to repeat."""
        with self._lock:
            if self.step != "closed":
                raise ValueError("close the exam first")
            connect, address = board_address(self.board)
            connection = connect(address, timeout=30)
            try:
                connection.request(
                    "POST", "/uploads", self.upload.read_bytes(), {"Content-Type": "application/json"}
                )
                reply = json.loads(connection.getresponse().read())
                accepted, reason = reply["accepted"], reply["reason"]
            except (OSError, HTTPException) as exc:
                raise ValueError("cannot reach the board; the answers are kept, so try again") from exc
            except (ValueError, KeyError, TypeError) as exc:
                raise ValueError("the board sent an unexpected reply; the answers are kept") from exc
            finally:
                connection.close()
            if accepted is not True:
                raise ValueError(f"the board rejected the upload: {reason}")
            self.sent = f"accepted by the board: {reason}"
