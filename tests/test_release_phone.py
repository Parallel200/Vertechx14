"""Release phone call: settings, the spoken script, the Twilio request and the desk hook."""

import io
import json
import urllib.error
import urllib.parse
from datetime import timedelta

import pytest
from test_release_desk import START, TIMES, TRUSTEES, exam, holder_share  # noqa: F401 (fixture)

from ghostpaper.release import phone
from ghostpaper.release.code import _WORDS as WORDS
from ghostpaper.release.desk import MAIN, ReleaseDesk

ENV = {
    "TWILIO_ACCOUNT_SID": "AC" + "0" * 32,
    "TWILIO_AUTH_TOKEN": "token",
    "TWILIO_FROM_NUMBER": "+15005550006",
    "GHOSTPAPER_CALL_NUMBERS": "+919800000001, +919800000002",
}


def test_settings_off_when_missing_and_checked_when_set():
    assert phone.CallSettings.from_env({}) is None
    assert phone.CallSettings.from_env({**ENV, "GHOSTPAPER_CALL_NUMBERS": ""}) is None
    settings = phone.CallSettings.from_env(ENV)
    assert settings.to_numbers == ("+919800000001", "+919800000002")
    with pytest.raises(ValueError, match="must be in"):
        phone.CallSettings.from_env({**ENV, "GHOSTPAPER_CALL_NUMBERS": "9800000001"})
    assert settings.voice == phone.DEFAULT_VOICE
    assert phone.CallSettings.from_env({**ENV, "GHOSTPAPER_CALL_VOICE": "Polly.Aditi"}).voice == "Polly.Aditi"
    with pytest.raises(ValueError, match="CALL_VOICE"):
        phone.CallSettings.from_env({**ENV, "GHOSTPAPER_CALL_VOICE": '"/><Hangup'})
    with pytest.raises(ValueError, match="ACCOUNT_SID"):
        phone.CallSettings.from_env({**ENV, "TWILIO_ACCOUNT_SID": "../x"})


def test_script_reads_every_word_twice_and_escapes():
    twiml = phone.script("VTX14", ["apple", "<b>"])
    assert "Alpha" not in twiml
    assert twiml.count("apple.") == 3  # twice, then once in the list
    assert '<Gather numDigits="1" timeout="10">' in twiml and "action=" not in twiml
    assert twiml.count('<prosody rate="slow">') == 4 and 'voice="Polly.Aditi"' in twiml
    assert "<b>" not in twiml and "&lt;b&gt;" in twiml
    assert twiml.startswith("<Response>") and twiml.endswith("</Response>")
    assert len(phone.script("VTX14", ["abandon"] * 17)) < 4000  # Twilio's inline TwiML limit


class FakeTwilio:
    def __init__(self, fail_for=()):
        self.requests, self.fail_for = [], fail_for

    def __call__(self, request, timeout):
        form = urllib.parse.parse_qs(request.data.decode())
        self.requests.append((request, form))
        if form["To"][0] in self.fail_for:
            raise urllib.error.HTTPError(
                request.full_url, 400, "bad", {}, io.BytesIO(b'{"message": "unverified number"}')
            )
        return io.BytesIO(json.dumps({"sid": "CA" + form["To"][0][-4:]}).encode())


def test_call_all_posts_to_twilio_and_survives_one_failure(monkeypatch):
    fake = FakeTwilio(fail_for={"+919800000001"})
    monkeypatch.setattr(phone.urllib.request, "urlopen", fake)
    results = phone.call_all(phone.CallSettings.from_env(ENV), "VTX14", ["apple"])
    assert results["+919800000002"] == "CA0002"
    assert "unverified number" in results["+919800000001"]
    request, form = fake.requests[1]
    assert (
        request.full_url
        == f"https://api.twilio.com/2010-04-01/Accounts/{ENV['TWILIO_ACCOUNT_SID']}/Calls.json"
    )
    assert request.get_header("Authorization").startswith("Basic ")
    assert form["From"] == ["+15005550006"] and "apple." in form["Twiml"][0]


def test_desk_calls_back_once_when_the_release_opens(exam):  # noqa: F811
    seen = []
    clock = [START - timedelta(seconds=1)]
    desk = ReleaseDesk(exam, now=lambda: clock[0], on_publish=lambda key, pub: seen.append((key, pub)))
    for name in TRUSTEES:
        desk.approve(MAIN, holder_share(exam, name))
    clock[0] = START
    desk.approve(MAIN, holder_share(exam, TIMES[0]))
    assert seen == []
    desk.approve(MAIN, holder_share(exam, TIMES[1]))
    desk.approve(MAIN, holder_share(exam, "trustee-2"))  # late approval: no second call
    assert seen == [(MAIN, desk.published(MAIN))]
    assert len(seen[0][1].words) == 17


def test_trial_refusal_falls_back_to_the_echo_url(monkeypatch):
    seen = []

    def fake(request, timeout):
        form = urllib.parse.parse_qs(request.data.decode())
        seen.append(form)
        if "Twiml" in form:
            raise urllib.error.HTTPError(
                request.full_url,
                400,
                "bad",
                {},
                io.BytesIO(b'{"message": "trial accounts have limited parameter access"}'),
            )
        return io.BytesIO(b'{"sid": "CA1"}')

    monkeypatch.setattr(phone.urllib.request, "urlopen", fake)
    results = phone.call_all(phone.CallSettings.from_env(ENV), "VTX14", ["apple"])
    assert results == {"+919800000001": "CA1", "+919800000002": "CA1"}
    assert len(seen) == 3  # one refusal, then echo for both numbers
    url = seen[1]["Url"][0]
    assert url.startswith(phone.ECHO + "?")
    assert "apple." in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["Twiml"][0]
    assert "Method" not in seen[1]  # trial accounts refuse it


def test_seventeen_longest_words_fit_twilio_url_limit():
    longest = max(WORDS, key=len)
    assert len(phone.echo_url(phone.script("VTX14", [longest] * 17))) < phone.MAX_URL
