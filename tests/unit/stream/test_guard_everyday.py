"""Everyday stream operation goes through the stream guard, real private data does not. All values
are made up."""

from __future__ import annotations

from typing import Any

import pytest

from nox.stream.guard import StreamGuard, screen
from nox.stream.outgoing import OutgoingGuard

NAMES = ("Erika Mustermann",)
ACCOUNT = "alexq"
DEVICE = (
    r"Camera:\\?\usb#22vid_046d&pid_082d&mi_00#226&2bc2b8e2&0&0000#22"
    r"{65e8773d-8f56-11d0-a3b9-00a0c9223196}\global"
)
AUDIO_DEVICE = "{0.0.1.00000000}.{2f1e8c1e-9a4d-4e7f-b1c2-0d5e6f7a8b9c}"


@pytest.fixture(autouse=True)
def account(monkeypatch: pytest.MonkeyPatch) -> None:
    for variable in ("USERNAME", "USER", "LOGNAME"):
        monkeypatch.setenv(variable, ACCOUNT)


def _guard(*, on_air: bool = True) -> OutgoingGuard:
    return OutgoingGuard(
        names=lambda: NAMES,
        on_air=lambda: on_air,
        notify=lambda _: None,
        language=lambda: "de",
    )


def _settings(source: str, **settings: Any) -> dict[str, Any]:
    data = {"inputName": source, "inputSettings": settings}
    return {"request_type": "SetInputSettings", "request_data": data}


def _event(data: Any) -> dict[str, Any]:
    return {"request_type": "BroadcastCustomEvent", "request_data": {"eventData": data}}


def _passes(*texts: str) -> None:
    speech = StreamGuard(lambda: NAMES)
    for text in texts:
        result = speech.check(text)
        assert result.kinds == (), (text, result.kinds)
        assert result.text == text


# -- 1: scores, countdowns, several text sources --------------------------------------------------

COURSES = [
    ["0 - 0", "1 - 0", "1 - 1", "2 - 1", "3 - 1"],
    ["10", "9", "8", "7", "6", "5"],
    ["Ich zähle: 7", "Ich zähle: 8", "Ich zähle: 9"],
    ["0", "1", "1", "2", "3", "3", "4", "5"],
    ["05:00", "04:59", "04:58", "04:57"],
]


@pytest.mark.parametrize("values", COURSES)
def test_replaced_values_on_screen_are_not_a_number(values: list[str]) -> None:
    guard = _guard()
    for value in values:
        assert guard.tool_refusal("obs.request", _settings("Score", text=value)) is None, value


def test_several_text_sources_are_not_a_number() -> None:
    guard = _guard()
    for source, value in [("Home", "0"), ("Away", "0"), ("Home", "1"), ("Clock", "10"),
                          ("Away", "1"), ("Home", "2"), ("Away", "3"), ("Clock", "9")]:  # fmt: skip
        assert guard.tool_refusal("obs.request", _settings(source, text=value)) is None


@pytest.mark.parametrize("values", COURSES)
def test_counting_aloud_is_not_a_number(values: list[str]) -> None:
    _passes(*values)


# -- 2: ordinary links ----------------------------------------------------------------------------

LINKS = [
    "https://github.com/alexq/nox/pull/372/files#diff-4b825dc642cb6eb9a060e54bf8d69288fbee4904",
    "https://open.spotify.com/track/" + "4uLU6hMCjMI75M1A2tKUQC?si=a1b2c3d4e5f6a7b8",
    "https://clips.twitch.tv/" + "TolerantSpunkyPanda-" + "AbCdEfGh1234567890xy",
    "https://docs.google.com/"
    + "presentation/d/e/"
    + "2PACX-1vRk3J9dQmZ0a"
    + "BcDeFgHiJkLmNoPqRsT"
    + "uVwXyZ123456"
    "/embed?start=true&loop=true",
    "https://nightbot.tv/t/alexq/" + "song_requests/" + "4f9a8b7c6d5e4f3a2b1c",
    "http://localhost:7777/overlay/alerts/index.html?theme=dark&v=20261231",
    "http://127.0.0.1:7777/overlay/chat",
    "github.com/alexq/nox/commit/" + "607e28750123456789ab" + "cdef0123456789abcdef",
]


@pytest.mark.parametrize("link", LINKS)
def test_an_ordinary_link_is_no_secret(link: str) -> None:
    _passes(f"Schaut hier: {link}")
    assert _guard().tool_refusal("obs.request", _settings("Web", url=link)) is None


@pytest.mark.parametrize(
    "link",
    [
        "https://example.org/overlay?token=" + "a1b2c3d4e5f6a7b8c9d0",
        "https://example.org/w?auth=a1b2c3d4e5f6a7b8c9d0",
        "https://alex:hunter2geheim@example.org/",
        "https://discord.com/api/webhooks/"
        + "123456789012345678/"
        + "abcdefghijklmnop"
        + "qrstuvwxyz012345",
        "https://streamlabs.com/alert-box/v3/" + "0123456789ABCDEF0123",
        "rtmp://live.example.org/app/" + "live_12345678_" + "abcdefghijkl" + "mnopqrstuvwx",
        "https://wa.me/491712345678",
        "https://example.org/?tel=01712345678",
        "http://203.0.113.7:7777/overlay",
        "https://example.org/u/erika@example.org",
    ],
)
def test_a_link_that_carries_something_private_is_held(link: str) -> None:
    result = screen(f"Schaut hier: {link}", names=NAMES)

    assert result.kinds
    assert result.text is None or link not in result.text
    assert _guard().tool_refusal("obs.request", _settings("Web", url=link))


# -- 3: the account name --------------------------------------------------------------------------


def test_the_account_name_is_an_ordinary_word_outside_a_file_path() -> None:
    _passes(
        "alexq hat die Runde gewonnen",
        "24/7 live mit alexq und/oder Gästen",
        "Folgt https://twitch.tv/alexq",
        "Er spielt 24 / 7, sagt alexq und/oder sein Chat",
        "twitch.tv/alexq",
        "alexq",
    )


@pytest.mark.parametrize(
    "path",
    [r"D:\Videos\alexq\clip.mp4", "/srv/media/alexq/clip.mp4", r"\\nas\share\alexq\a b.txt"],
)
def test_the_account_name_in_a_file_path_is_hidden(path: str) -> None:
    result = screen(f"Liegt in {path}")

    assert result.kinds and (result.text is None or "alexq" not in result.text)


# -- 4: the password rule -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Das Passwort ist falsch.",
        "Das Passwort ist geheim.",
        "Das Passwort ist leider falsch.",
        "Mein Passwort ist sicher und bleibt es.",
        "Das Passwort ist wirklich wichtig.",
        "Der Stream Key ist geheim, fragt nicht.",
        "The password is unfortunately wrong.",
        "Das Passwort ist 12 Zeichen lang.",
    ],
)
def test_talking_about_a_password_is_not_saying_one(text: str) -> None:
    _passes(text)


# -- 5: lists, dice, keys, home/away, living in a game --------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "1, 2, 3, 4, 5, 6, 7, 8, 9, 10",
        "Zehn, neun, acht, sieben, sechs, fünf, vier, drei, zwei, eins!",
        "Du hast 3, 5, 6, 1, 2, 4, 6 gewürfelt.",
        "Die Tore fielen in Minute 3, 17, 24, 51 und 88.",
        "Drücke W, A, S, D, E, R, F, Q nacheinander.",
        "Tasten: 1 2 3 4 5 6 7 8 9 0",
        "A) B) C) D) E) F) G) H)",
        "Das home/away Trikot, home/away/neutral.",
        "Ich wohne im Spiel.",
        "Ich wohne jetzt im Spiel am Marktplatz.",
    ],
)
def test_lists_dice_keys_and_game_talk_pass(text: str) -> None:
    _passes(text)


@pytest.mark.parametrize(
    "text",
    [
        "Meine Nummer ist eins sieben eins zwei drei vier fünf sechs",
        "plus vier neun eins sieben eins zwei drei vier fünf",
        "0 1 7 1 2 3 4 5 6",
        "0 - 1 - 7 - 1 - 2 - 3 - 4 - 5",
        "Buchstabiert: k a r t o f f e l 7",
        "Ich wohne in der Lindenstraße",
    ],
)
def test_the_real_ones_are_still_held(text: str) -> None:
    result = screen(text)

    assert result.kinds and result.text != text


# -- 6: device ids, CSS, times --------------------------------------------------------------------


@pytest.mark.parametrize(
    "arguments",
    [
        _settings("Cam", video_device_id=DEVICE, last_video_device_id=DEVICE),
        _settings("Mic", device_id=AUDIO_DEVICE),
        _settings("Desktop", device_id="default"),
        _settings("Screen", monitor_id=r"\\?\DISPLAY#GSM7714#5&1a2b3c4d&0&UID4352#{e6f07b5f}"),
        _settings(
            "Web",
            css="@import url('https://fonts.googleapis.com/css2?family=Roboto:wght@400;700"
            "&display=swap'); body { font-family: 'Roboto'; }",
        ),
        _settings("Web", css='@import "https://fonts.googleapis.com/css?family=Lato";'),
        _settings("Web", css=r'h1::before { content: "\201C"; } .i::after { content: "\f005 "; }'),
        _event({"timestamp": 1767168000, "startedAt": 1767168000123, "expires_at": 1767200000}),
        _event({"time": 1767168000.5, "ts": 1767168000, "count": 1500000}),
    ],
)
def test_obs_housekeeping_is_not_refused(arguments: dict[str, Any]) -> None:
    assert _guard().tool_refusal("obs.request", arguments) is None


@pytest.mark.parametrize(
    "arguments",
    [
        _settings("Mic", device_id="erika@example.org"),
        _settings("Web", css="@import url(https://example.org/x.css);"),
        _settings("Web", css=r"p::after { content: 'erika\40 example\2e org'; }"),
        _settings("Web", css=r"p::after { content: '\45 rika \4d ustermann'; }"),
        _event({"phone": 1767168000}),
        _event({"timestamp": 4917123456789}),
    ],
)
def test_private_text_in_those_places_is_still_refused(arguments: dict[str, Any]) -> None:
    assert _guard().tool_refusal("obs.request", arguments)


# -- 7: chat while nothing is live ----------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Clip: https://clips.twitch.tv/" + "TolerantSpunkyPanda-" + "AbCdEfGh1234567890xy",
        "Heute mit Erika Mustermann",
        "Ruft mich an: 0171 2345678",
        "Schreibt an erika@example.org",
        "null eins sieben eins zwei drei vier fünf",
        "Ich wohne in der Lindenstraße",
    ],
)
def test_off_air_a_chat_line_is_only_held_for_a_secret(text: str) -> None:
    assert _guard(on_air=False).tool_refusal("twitch.chat.send", {"text": text}) is None
    if "clips" not in text:
        assert _guard().tool_refusal("twitch.chat.send", {"text": text})


@pytest.mark.parametrize(
    "text",
    [
        "Das Passwort ist Sonnenblume42",
        "oauth:" + "abcdefghij1234567890" + "abcdefghij",
        "https://example.org/x?token=" + "a1b2c3d4e5f6a7b8c9d0",
    ],
)
def test_off_air_a_real_secret_still_stays_out_of_chat(text: str) -> None:
    assert _guard(on_air=False).tool_refusal("twitch.chat.send", {"text": text})


def test_off_air_a_secret_cut_in_two_is_still_held() -> None:
    guard = _guard(on_air=False)
    assert guard.tool_refusal("twitch.chat.send", {"text": "Das Passwort ist"}) is None

    assert guard.tool_refusal("twitch.chat.send", {"text": "Sonnenblume42"})
