"""Read the release words to offline centres over a phone call (Twilio).

The words are public once the release is published, so the call channel needs no secrecy: the hub
checks them against H(R) in its signed manifest, and a centre still needs its own two PINs.

Settings come from the environment (see `.env.example`). With any of them missing, calls are off.
Test a call on its own with `python -m ghostpaper.release.phone`.
"""

import argparse
import base64
import json
import logging
import os
import re
import secrets
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from xml.sax.saxutils import escape

from ghostpaper.exam_folder import MAIN_SLOT
from ghostpaper.release.code import code_to_words, encode_code

log = logging.getLogger(__name__)

API = "https://api.twilio.com/2010-04-01/Accounts/{sid}/Calls.json"
PHONE = re.compile(r"^\+[1-9][0-9]{6,14}$")  # E.164
ACCOUNT_SID = re.compile(r"^AC[0-9a-fA-F]{32}$")
TIMEOUT = 15
ECHO = "https://twimlets.com/echo"  # Twilio's own TwiML echo service
MAX_URL = 3000  # Twilio documents 4000 but refused ~3600 in testing; keep a margin
DEFAULT_VOICE = "Polly.Aditi"  # Indian English (Amazon); clearest in our phone test
RATE = "slow"  # a percentage here broke calls (the % does not survive the echo URL)
VOICE = re.compile(r"^[A-Za-z0-9.\-]{1,60}$")


@dataclass(frozen=True)
class CallSettings:
    account_sid: str
    auth_token: str
    from_number: str
    to_numbers: tuple[str, ...]
    voice: str = DEFAULT_VOICE

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "CallSettings | None":
        env = os.environ if env is None else env
        sid = env.get("TWILIO_ACCOUNT_SID", "").strip()
        token = env.get("TWILIO_AUTH_TOKEN", "").strip()
        sender = env.get("TWILIO_FROM_NUMBER", "").strip()
        numbers = tuple(n.strip() for n in env.get("GHOSTPAPER_CALL_NUMBERS", "").split(",") if n.strip())
        voice = env.get("GHOSTPAPER_CALL_VOICE", "").strip() or DEFAULT_VOICE
        if not (sid and token and sender and numbers):
            return None
        if not VOICE.match(voice):
            raise ValueError("GHOSTPAPER_CALL_VOICE must be a Twilio voice name such as Polly.Aditi")
        if not ACCOUNT_SID.match(sid):
            raise ValueError("TWILIO_ACCOUNT_SID must look like AC followed by 32 hex characters")
        for number in (sender, *numbers):
            if not PHONE.match(number):
                raise ValueError(f"phone number {number!r} must be in +<country><number> form, e.g. +9198...")
        return cls(sid, token, sender, numbers, voice)


def script(exam: str, words: list[str], *, voice: str = DEFAULT_VOICE) -> str:
    """TwiML (SSML): each word slowly, twice; then the list; then any key replays everything.

    A <Gather> with no action posts back to this same document's URL, so pressing a key
    replays the call without any server of ours.
    """
    exam_spoken = escape(" ".join(exam))
    each = "".join(
        f'Word {n}, {escape(w)}.<break time="1s"/>{escape(w)}.<break time="2s"/>'
        for n, w in enumerate(words, 1)
    )
    plain = "".join(f"{n}, {escape(w)}.<break/>" for n, w in enumerate(words, 1))
    say = f'<Say voice="{escape(voice)}"><prosody rate="{RATE}">'
    return (
        "<Response>"
        f'{say}Ghost Paper release code for exam {exam_spoken}. {len(words)} words.<break time="1s"/>'
        f"{each}</prosody></Say>"
        f'{say}Again, all the words.<break time="1s"/>{plain}</prosody></Say>'
        f'<Gather numDigits="1" timeout="10">{say}To hear the words again, press any key.'
        "</prosody></Say></Gather>"
        f"{say}End of release code.</prosody></Say>"
        "</Response>"
    )


class TrialRefused(RuntimeError):
    """Twilio trial accounts refuse inline TwiML."""


def echo_url(twiml: str) -> str:
    """A Twilio-run URL that serves `twiml` back; used when the account refuses inline TwiML."""
    return ECHO + "?" + urllib.parse.urlencode({"Twiml": twiml})


def place_call(settings: CallSettings, to: str, twiml: str, *, inline: bool = True) -> str:
    """Ask Twilio to call `to` and play `twiml`; return the call SID. Raises on failure."""
    script_field = {"Twiml": twiml} if inline else {"Url": echo_url(twiml)}
    body = urllib.parse.urlencode({"To": to, "From": settings.from_number, **script_field}).encode()
    auth = base64.b64encode(f"{settings.account_sid}:{settings.auth_token}".encode()).decode()
    request = urllib.request.Request(  # noqa: S310 (fixed https URL)
        API.format(sid=settings.account_sid),
        data=body,
        method="POST",
        headers={"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310 (fixed https URL)
            return json.loads(response.read())["sid"]
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read()).get("message", "")
        except (ValueError, OSError):
            detail = ""
        error = TrialRefused if inline and "trial accounts" in detail else RuntimeError
        raise error(f"Twilio refused the call to {to}: HTTP {exc.code} {detail}") from None


def call_all(settings: CallSettings, exam: str, words: list[str]) -> dict[str, str]:
    """Call every number; one failure does not stop the others. Returns number -> SID or error."""
    twiml = script(exam, words, voice=settings.voice)
    results, inline = {}, True
    for number in settings.to_numbers:
        try:
            try:
                results[number] = place_call(settings, number, twiml, inline=inline)
            except TrialRefused:
                inline = False  # remember for the remaining numbers
                results[number] = place_call(settings, number, twiml, inline=False)
            log.warning("release call placed to %s (%s)", number, results[number])
        except (RuntimeError, OSError, KeyError, ValueError) as exc:
            results[number] = f"error: {exc}"
            log.warning("release call to %s failed: %s", number, exc)
    return results


def call_in_background(settings: CallSettings, exam: str, words: list[str]) -> threading.Thread:
    thread = threading.Thread(target=call_all, args=(settings, exam, words), daemon=True, name="release-call")
    thread.start()
    return thread


def main() -> None:
    parser = argparse.ArgumentParser(description="Place one test release call with 17 random words.")
    parser.add_argument("--exam", default="VTX14")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    try:
        settings = CallSettings.from_env()
    except ValueError as exc:
        parser.error(str(exc))
    if settings is None:
        parser.error(
            "calls are off: set TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_FROM_NUMBER "
            "and GHOSTPAPER_CALL_NUMBERS"
        )
    # A real-length code: 17 words, made the same way as a release (random R, never used to seal anything).
    words = code_to_words(encode_code(secrets.token_bytes(16), args.exam, MAIN_SLOT))
    print("Words:", " ".join(words))
    for number, result in call_all(settings, args.exam, words).items():
        print(f"{number}: {result}")


if __name__ == "__main__":
    main()
