"""Where the stream guard stands (`nox.stream.outgoing`): speech through the core's speaker, a
model's chat and OBS calls, and what the person is told. Nothing is played or connected."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from nox.core.boot.workers import WorkerSpeaker
from nox.stream.outgoing import NOTICE_GAP_S, OutgoingGuard
from nox.voice.base import TtsRequest

NAME = "Erika Mustermann"


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class Setup:
    def __init__(self, *, on_air: bool = True) -> None:
        self.live = on_air
        self.clock = Clock()
        self.notices: list[str] = []
        self.guard = OutgoingGuard(
            names=lambda: (NAME,),
            on_air=lambda: self.live,
            notify=self.notices.append,
            language=lambda: "de",
            clock=self.clock,
        )


def _say(text: str, **fields: Any) -> TtsRequest:
    return TtsRequest(utterance_id="t:1", text=text, **fields)


# -- speech ----------------------------------------------------------------------------------------


def test_off_air_speech_is_left_alone() -> None:
    setup = Setup(on_air=False)
    request = _say(f"Du heißt {NAME} und deine Nummer ist 0171 2345678")

    assert setup.guard.speech(request) is request
    assert setup.notices == []


def test_on_air_a_private_place_is_replaced_and_the_person_is_told() -> None:
    setup = Setup()

    out = setup.guard.speech(_say("Schreib an erika@example.org", prepared_clip="c1"))

    assert out is not None and out.text == "Schreib an ausgeblendet"
    assert out.prepared_clip is None  # a ready-made clip would still say the old words
    assert len(setup.notices) == 1
    assert "example" not in setup.notices[0]


def test_on_air_a_spelled_name_is_not_said_at_all() -> None:
    setup = Setup()

    assert setup.guard.speech(_say("E r i k a M u s t e r m a n n, 1 2 3 4 5 6 7 8")) is None
    assert setup.notices


def test_headphone_speech_is_screened_as_well() -> None:
    # OBS may capture the headphone device; Nox cannot tell.
    setup = Setup()

    out = setup.guard.speech(_say("Ruf 0171 2345678 an", channel="private"))

    assert out is not None and "2345678" not in out.text


def test_an_unreadable_stream_state_counts_as_on_air() -> None:
    def broken() -> bool:
        raise RuntimeError("no state")

    guard = OutgoingGuard(
        names=lambda: (), on_air=broken, notify=lambda _: None, language=lambda: "en"
    )

    out = guard.speech(_say("mail me at erika@example.org", language="en"))

    assert out is not None and out.text == "mail me at hidden"


def test_the_notice_comes_once_in_a_while_not_per_sentence() -> None:
    setup = Setup()
    for _ in range(3):
        setup.guard.speech(_say("erika@example.org"))
    assert len(setup.notices) == 1

    setup.clock.now += NOTICE_GAP_S + 1
    setup.guard.speech(_say("erika@example.org"))

    assert len(setup.notices) == 2


def test_a_notice_that_cannot_be_shown_does_not_release_the_words() -> None:
    def broken(_: str) -> None:
        raise RuntimeError("no dashboard")

    guard = OutgoingGuard(
        names=lambda: (), on_air=lambda: True, notify=broken, language=lambda: "de"
    )

    out = guard.speech(_say("erika@example.org"))

    assert out is not None and "example" not in out.text


# -- the core's speaker ----------------------------------------------------------------------------


class FakeHub:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.release = asyncio.Event()
        self.release.set()

    async def request(
        self, _client: str, method: str, payload: dict[str, Any], *, timeout: float
    ) -> dict[str, Any]:
        self.sent.append((method, payload))
        await self.release.wait()
        return {}


def _speaker(hub: FakeHub, screen: Any) -> WorkerSpeaker:
    return WorkerSpeaker(hub, lambda: "voice-1", screen=screen)  # type: ignore[arg-type]


async def test_the_speaker_sends_only_what_the_guard_let_through() -> None:
    setup, hub = Setup(), FakeHub()
    speaker = _speaker(hub, setup.guard.speech)

    await speaker.say(_say("Schreib an erika@example.org"))
    await speaker.say(_say("null eins sieben eins zwei drei vier fünf"))

    assert [payload["text"] for _, payload in hub.sent] == ["Schreib an ausgeblendet"]


async def test_a_guard_that_fails_keeps_the_speaker_quiet() -> None:
    def broken(_: TtsRequest) -> TtsRequest:
        raise RuntimeError("boom")

    hub = FakeHub()

    await _speaker(hub, broken).say(_say("Hallo"))

    assert hub.sent == []


async def test_sentences_said_at_the_same_time_are_each_screened() -> None:
    setup, hub = Setup(), FakeHub()
    hub.release.clear()
    speaker = _speaker(hub, setup.guard.speech)

    said = [
        asyncio.create_task(speaker.say(_say(text)))
        for text in ("Das Passwort ist", "Sonnenblume42.", "Und weiter geht es.")
    ]
    await asyncio.sleep(0)
    hub.release.set()
    await asyncio.gather(*said)

    assert [payload["text"] for _, payload in hub.sent] == [
        "Das Passwort ist",
        "Und weiter geht es.",
    ]


async def test_a_cancelled_sentence_still_counts_for_the_next_one() -> None:
    setup, hub = Setup(), FakeHub()
    hub.release.clear()
    speaker = _speaker(hub, setup.guard.speech)
    first = asyncio.create_task(speaker.say(_say("Das Passwort ist")))
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    hub.release.set()

    await speaker.say(_say("Sonnenblume42."))

    assert len(hub.sent) == 1


# -- a model's calls -------------------------------------------------------------------------------


def test_a_chat_line_is_held_back_on_and_off_air() -> None:
    for on_air in (True, False):
        setup = Setup(on_air=on_air)
        arguments = {"text": f"Das ist {NAME}"}

        assert setup.guard.tool_refusal("twitch.chat.send", arguments)
        assert setup.notices
    assert Setup().guard.tool_refusal("twitch.chat.send", {"text": "Hallo Chat"}) is None


def test_a_chat_line_cut_in_two_is_held_back() -> None:
    guard = Setup().guard
    assert guard.tool_refusal("twitch.chat.send", {"text": "Sie heißt Erika"}) is None

    assert guard.tool_refusal("twitch.chat.send", {"text": "Mustermann"})


@pytest.mark.parametrize(
    "request_data",
    [
        {"inputName": "Info", "inputSettings": {"text": f"Heute mit {NAME}"}},
        {"inputName": "Web", "inputSettings": {"css": "body::after{content:'erika@example.org'}"}},
        {"captionText": "0171 2345678"},
        {"eventData": {"alert": {"lines": ["ok", "erika@example.org"]}}},
    ],
)
def test_on_air_private_text_is_not_put_on_screen(request_data: dict[str, Any]) -> None:
    setup = Setup()
    arguments = {"request_type": "SetInputSettings", "request_data": request_data}

    assert setup.guard.tool_refusal("obs.request", arguments)
    assert setup.guard.tool_refusal("node.pc.obs.request", arguments)
    setup.live = False
    assert setup.guard.tool_refusal("obs.request", arguments) is None


def test_ordinary_obs_calls_and_other_tools_pass() -> None:
    guard = Setup().guard
    scene = {"request_type": "SetCurrentProgramScene", "request_data": {"sceneName": "Game"}}
    image = {
        "request_type": "SetInputSettings",
        "request_data": {"inputSettings": {"file": r"C:\Users\alex\bg.png", "text": "BRB"}},
    }

    assert guard.tool_refusal("obs.request", scene) is None
    assert guard.tool_refusal("obs.request", image) is None
    assert guard.tool_refusal("reminder.set", {"text": NAME}) is None


def test_settings_too_deep_or_too_many_to_read_are_refused() -> None:
    guard = Setup().guard
    deep: Any = "x"
    for _ in range(40):
        deep = [deep]
    many = [f"line {i}" for i in range(1000)]

    for data in ({"eventData": deep}, {"eventData": many}):
        arguments = {"request_type": "BroadcastCustomEvent", "request_data": data}
        assert guard.tool_refusal("obs.request", arguments)


def _set_settings(settings: dict[str, Any]) -> dict[str, Any]:
    data = {"inputName": "Web", "inputSettings": settings}
    return {"request_type": "SetInputSettings", "request_data": data}


@pytest.mark.parametrize(
    "arguments",
    [
        _set_settings({"url": "data:text/html,<b>Hallo</b>"}),
        _set_settings({"url": " JavaScript:document.write(1)"}),
        _set_settings({"url": "java\tscript:document.write(1)"}),
        _set_settings({"input": "data:text/plain;base64,SGFsbG8="}),
        _set_settings({"local_file": "data:text/html,Hallo"}),
        _set_settings({"url": "https://example.org/?q=erika%40example.org"}),
        _set_settings({"url": "https://example.org/?q=Erika%2520Mustermann"}),
        _set_settings({"url": "https://example.org/?q=Erika+Mustermann"}),
        _set_settings({"input": "https://example.org/a?tel=%2B49%20171%202345678"}),
        {
            "request_type": "CallVendorRequest",
            "request_data": {
                "vendorName": "v",
                "requestType": "show",
                "requestData": {"line": "erika@example.org"},
            },
        },
        {
            "request_type": "CreateInput",
            "request_data": {"sceneName": "Game", "inputName": NAME, "inputKind": "color_source"},
        },
        _set_settings({"somethingNew": {"lines": ["erika@example.org"]}}),
    ],
)
def test_no_field_of_an_obs_request_carries_private_text_past(arguments: dict[str, Any]) -> None:
    assert Setup().guard.tool_refusal("obs.request", arguments)


@pytest.mark.parametrize(
    "arguments",
    [
        _set_settings({"url": "https://example.org/overlay?theme=dark"}),
        _set_settings({"local_file": r"C:\Users\alex\overlay.html", "is_local_file": True}),
        _set_settings({"text_file": r"C:\Users\alex\now-playing.txt"}),
        _set_settings({"file": "/home/alex/bg.png"}),
        _set_settings({"text": "Data: live!", "font": {"face": "Arial", "style": "Regular"}}),
        {
            "request_type": "SetSceneItemEnabled",
            "request_data": {
                "sceneUuid": "3f2b8c1e-9a4d-4e7f-b1c2-0d5e6f7a8b9c",
                "sceneItemId": 4,
                "sceneItemEnabled": True,
            },
        },
    ],
)
def test_ordinary_obs_settings_still_pass(arguments: dict[str, Any]) -> None:
    assert Setup().guard.tool_refusal("obs.request", arguments) is None


def test_a_refused_line_does_not_push_the_sent_one_out_of_memory() -> None:
    guard = Setup().guard
    assert guard.tool_refusal("twitch.chat.send", {"text": "Das Passwort ist"}) is None
    refused = "erika@example.org " + "und dann noch viel mehr Text " * 10
    assert guard.tool_refusal("twitch.chat.send", {"text": refused})

    assert guard.tool_refusal("twitch.chat.send", {"text": "Sonnenblume42"})
