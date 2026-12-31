"""Recorded event shapes: the files are fit to be public, and replaying them through the real
plugins gives exactly the events the shapes stand for.

The recordings hold what Twitch's IRC server and obs-websocket send in a typical session - chat
with every kind of tag, subs, gifts, raids, notices, a `PING`; scene changes, going live and
recording - with invented names. A replay sends them in order, with no timing, to a plugin that is
connected to the fake; the test then states, event by event, what the plugin made of them.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from nox_plugin_obs import create as create_obs
from nox_plugin_twitch import create as create_twitch
from nox_plugin_twitch.plugin import command_list

from tests.unit.fakes import wait_until
from tests.unit.plugins.obs.conftest import FakeClient as ObsFakeClient
from tests.unit.plugins.obs.conftest import make_api as make_obs_api
from tests.unit.plugins.twitch.conftest import FakeClient as TwitchFakeClient
from tests.unit.plugins.twitch.conftest import RecordingLogger
from tests.unit.plugins.twitch.conftest import make_api as make_twitch_api
from tests.workshop.fake_obs import FakeObs
from tests.workshop.fake_twitch import FakeTwitchIrc
from tests.workshop.recordings import (
    RECORDINGS_DIR,
    check_recording,
    irc_lines,
    load,
    obs_events,
)

pytestmark = pytest.mark.timeout(30)

ALL_RECORDINGS = sorted(path.stem for path in RECORDINGS_DIR.glob("*.ndjson"))


# -- the files ----------------------------------------------------------------------------------


def test_the_two_recordings_are_there() -> None:
    assert ALL_RECORDINGS == ["obs_stream_session", "twitch_chat_evening"]


@pytest.mark.parametrize("name", ALL_RECORDINGS)
def test_a_recording_is_ordered_invented_and_free_of_credentials(name: str) -> None:
    assert check_recording(name) == []


@pytest.mark.parametrize("name", ALL_RECORDINGS)
def test_a_recording_starts_with_a_note_saying_it_is_invented(name: str) -> None:
    first = load(name)[0]
    assert first["dir"] == "note"
    assert "invented" in first["text"] or "made up" in first["text"]


def _write(path: Path, entries: list[dict[str, Any]]) -> Path:
    path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    return path


def _problems(tmp_path: Path, **entry: Any) -> list[str]:
    return check_recording(_write(tmp_path / "one.ndjson", [{"seq": 0, "dir": "server", **entry}]))


#: A chat line from an invented viewer, with room for one extra tag and the text.
def _chat(text: str = "hallo", tags: str = "display-name=viewer_01") -> str:
    prefix = ":viewer_01!viewer_01@viewer_01.tmi.twitch.tv"
    return f"@{tags} {prefix} PRIVMSG #examplechannel :{text}"


@pytest.mark.parametrize(
    ("line", "complaint"),
    [
        (
            ":someone!someone@someone.tmi.twitch.tv PRIVMSG #examplechannel :hi",
            "'someone' in the prefix",
        ),
        (":someone.tmi.twitch.tv 366 noxbot #examplechannel :End", "'someone' in the prefix"),
        (":irc.somewhere NOTICE #examplechannel :hi", "prefix 'irc.somewhere'"),
        (_chat(tags="login=someone"), "in the login tag"),
        (_chat(tags="display-name=SomeOne"), "in the display-name tag"),
        (_chat(tags="reply-parent-user-login=someone"), "in the reply-parent-user-login tag"),
        (_chat(tags="reply-parent-display-name=Someone"), "in the reply-parent-display-name tag"),
        (_chat(tags="msg-param-login=someone"), "in the msg-param-login tag"),
        (_chat(tags="msg-param-displayName=Someone"), "in the msg-param-displayName tag"),
        (
            _chat(tags="msg-param-recipient-user-name=someone"),
            "in the msg-param-recipient-user-name tag",
        ),
        (
            _chat(tags="msg-param-recipient-display-name=Someone"),
            "in the msg-param-recipient-display-name tag",
        ),
        (_chat(tags="system-msg=Someone\\ssubscribed."), "the start of system-msg"),
        (":tmi.twitch.tv ROOMSTATE #somechannel", "channel '#somechannel'"),
        (":tmi.twitch.tv CLEARCHAT #examplechannel :someone", "the CLEARCHAT target"),
        (_chat("danke @someone"), "'someone' in a mention"),
        (_chat(tags="reply-parent-msg-body=hi\\s@someone"), "'someone' in a mention"),
    ],
)
def test_every_place_a_login_can_stand_in_an_irc_line_is_checked(
    tmp_path: Path, line: str, complaint: str
) -> None:
    problems = _problems(tmp_path, line=line)
    assert any(complaint in problem for problem in problems), problems


# The values below are made of two halves on purpose: written in one piece, the repository's own
# secret and path scans would (rightly) flag this file.
@pytest.mark.parametrize(
    ("text", "complaint"),
    [
        ("server 203.0.113.7 now", "an IP address"),
        ("at 2001:db8::1 now", "an IP address"),
        ("full 2001:0db8:0000:0000:0000:0000:0000:0001", "an IP address"),
        ("mail someone@mail.example please", "e-mail address"),
        ("mail first.last@sub.domain.example", "e-mail address"),
        ("see https://somewhere.example/page", "a link to 'somewhere.example'"),
        ("see ftp://files.somewhere.example", "a link to"),
        ("see somewhere.example/page", "a link or host name"),
        ("my channel on kanal.gg", "a link or host name"),
        ("oauth" + ":abcdef", "credential"),
        ("my pass" + "word is x", "credential"),
        ("pass" + "wd=x", "credential"),
        ("a sec" + "ret here", "credential"),
        ("a to" + "ken here", "credential"),
        ("api" + "_key=x", "credential"),
        ("Author" + "ization: x", "credential"),
        ("Bear" + "er abc", "credential"),
        ("my stream " + "key", "credential"),
        ("sk" + "-" + "a1" * 10, "credential"),
        ("gh" + "p_" + "Ab1" * 8, "credential"),
        ("AK" + "IA" + "ABCD" * 4, "credential"),
        ("ey" + "J" + "abcdefghij" + ".klmnop", "credential"),
        ("-----" + "BEGIN KEY", "credential"),
        ("live" + "_123456_" + "abcdefghijkl", "credential"),
        ("xo" + "xb-123", "credential"),
        ("saved to Q:" + "/videos/clip.mkv", "path of a real machine"),
        ("saved to Q:" + "\\videos\\clip.mkv", "path of a real machine"),
        ("on \\\\box" + "\\share\\x", "path of a real machine"),
        ("in /ho" + "me/someone/x", "path of a real machine"),
        ("in /Us" + "ers/someone/x", "path of a real machine"),
        ("in ~" + "/videos", "path of a real machine"),
    ],
)
def test_chat_text_and_notes_are_checked_for_what_must_not_be_public(
    tmp_path: Path, text: str, complaint: str
) -> None:
    for entry in ({"line": _chat(text)}, {"dir": "note", "text": text}):
        problems = _problems(tmp_path, **entry)
        assert any(complaint in problem for problem in problems), (entry, problems)


@pytest.mark.parametrize(
    ("data", "complaint"),
    [
        ({"sceneName": "Living Room"}, "not on the list of invented OBS names"),
        ({"inputName": "Mic of Someone"}, "not on the list of invented OBS names"),
        ({"scenes": [{"sceneName": "Start"}, {"sceneName": "Mine"}]}, "'Mine' is not on"),
        ({"userName": "someone"}, "in the userName field"),
        ({"broadcasterLogin": "someone"}, "in the broadcasterLogin field"),
        ({"outputPath": "recordings/holiday.mkv"}, "not an invented relative one"),
        ({"savedReplayPath": "clips/example.mkv"}, "not an invented relative one"),
        ({"outputPath": "Q:" + "/recordings/example.mkv"}, "path of a real machine"),
        ({"comment": "videos/clip.mkv"}, "not an invented relative one"),
        ({"comment": "from 198.51.100.4"}, "an IP address"),
        ({"url": "https://somewhere.example/"}, "a link to"),
    ],
)
def test_obs_events_are_checked_for_names_logins_and_paths(
    tmp_path: Path, data: dict[str, Any], complaint: str
) -> None:
    problems = _problems(tmp_path, event={"eventType": "Example", "eventData": data})
    assert any(complaint in problem for problem in problems), problems


def test_the_invented_forms_pass_every_check(tmp_path: Path) -> None:
    line = _chat(
        "@viewer_02 see example.invalid and https://clips.example.invalid/x, clip example.mkv",
        tags="display-name=Viewer_01;reply-parent-user-login=noxbot;system-msg=24\\sraiders",
    )
    assert _problems(tmp_path, line=line) == []
    event = {
        "eventType": "RecordStateChanged",
        "eventData": {"sceneName": "Live", "outputPath": "recordings/example-session.mkv"},
    }
    assert _problems(tmp_path, event=event) == []
    assert _problems(tmp_path, line="PING :tmi.twitch.tv") == []


def test_an_unknown_direction_is_reported(tmp_path: Path) -> None:
    path = _write(tmp_path / "one.ndjson", [{"seq": 0, "dir": "client", "line": "PING :x"}])
    assert any("unknown dir" in problem for problem in check_recording(path))


def test_the_check_notices_a_gap_in_the_sequence(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "one.ndjson",
        [{"seq": 0, "dir": "note", "text": "a"}, {"seq": 2, "dir": "note", "text": "b"}],
    )
    assert check_recording(path) == ["seq is not 0, 1, 2, ... in order"]


# -- a chat evening, replayed through the Twitch plugin ---------------------------------


def _events(client: TwitchFakeClient, name: str) -> list[dict[str, Any]]:
    return [payload for event, payload in client.events if event == name]


async def test_a_chat_evening_replayed_gives_the_events_it_stands_for(
    irc: FakeTwitchIrc,
) -> None:
    client = TwitchFakeClient()
    api = make_twitch_api(client, port=irc.port, logger=RecordingLogger(), rate_limit_min_gap_s=0.0)
    plugin = create_twitch(api)
    await plugin.start()
    try:
        await wait_until(lambda: plugin.client.joined, what="the plugin to join")
        await irc.send_lines(irc_lines("twitch_chat_evening"))
        # The last line of the recording is a chat line: when it is through, so is the rest.
        await wait_until(
            lambda: len(_events(client, "twitch.chat_message")) == 8, what="all chat lines"
        )
        await wait_until(lambda: irc.delivered, what="the answer to !befehle")
        await wait_until(lambda: irc.pongs, what="the answer to PING")
    finally:
        await plugin.stop()

    chat = [
        (c["viewer_id"], c["text"], c["addressed_to_nox"])
        for c in _events(client, "twitch.chat_message")
    ]
    assert chat == [
        ("100001", "guten abend zusammen", False),
        ("100002", "Kappa nice", False),
        ("100003", "cheer100 gg", False),
        ("100004", "genau das", True),  # a reply to the bot's own message
        ("100001", "\x01ACTION winkt\x01", False),
        ("100005", "!befehle", False),  # a command is not a request to Nox
        ("100007", "ein Satz mit Umlauten: äöüß und einem Emoji \U0001f44b", False),
        ("100001", "bis morgen", False),
    ]  # no line from nightbot: another bot is not heard

    awards = [
        (a["viewer_id"], a["reason"], a["units"]) for a in _events(client, "stream.funken_awarded")
    ]
    assert awards == [
        ("100001", "message", 1.0),
        ("100002", "message", 1.0),
        ("100003", "message", 1.0),
        ("100003", "bit", 100.0),
        ("100004", "message", 1.0),
        ("100007", "message", 1.0),
        ("100008", "sub", 1.0),
        ("100009", "sub", 1.0),
        ("100010", "sub", 3.0),  # the mass gift once; its three single gifts add nothing
        ("100014", "raid", 1.0),
    ]
    assert [d.text for d in irc.delivered] == [command_list("de")]
    assert irc.pongs == ["PONG :tmi.twitch.tv"]
    assert len(irc.connections) == 1  # nothing in the evening made the client reconnect


# -- an OBS session, replayed through the OBS plugin -----------------------------------


async def test_an_obs_session_replayed_gives_the_events_it_stands_for(obs: FakeObs) -> None:
    client = ObsFakeClient(secret=None)
    plugin = create_obs(make_obs_api(client, port=obs.port))
    await plugin.start()
    try:
        await wait_until(lambda: plugin.client.identified, what="the plugin to connect")
        await wait_until(
            lambda: any(n == "obs.privacy_scene_checked" for n, _ in client.events),
            what="the privacy scene check on connect",
        )
        await obs.replay_events(obs_events("obs_stream_session"))
        # A scene change after the whole recording is the marker that all of it was handled.
        await obs.emit("CurrentProgramSceneChanged", {"sceneName": "Start"})
        await wait_until(
            lambda: any(p.get("current_scene") == "Start" for _, p in client.events),
            what="the marker after the recording",
        )
        seen = list(client.events)  # before stopping: stopping adds an `obs.disconnected`
    finally:
        await plugin.stop()

    names = [name for name, _ in seen[:-1]]  # without the marker
    assert names == [
        "obs.connected",
        "obs.privacy_scene_checked",  # asked once per connection
        "obs.scene_changed",
        "stream.started",  # STARTING and STARTED are one start
        "obs.recording_changed",
        # the stream dropping and reconnecting, and the paused recording, change nothing
        "obs.scene_changed",
        "stream.ended",  # STOPPING and STOPPED are one end
        "obs.recording_changed",
    ]
    scenes = [payload for name, payload in seen if name == "obs.scene_changed"]
    assert scenes == [
        {"previous_scene": "", "current_scene": "Live", "by": "manual"},
        {"previous_scene": "Live", "current_scene": "Pause", "by": "manual"},
        {"previous_scene": "Pause", "current_scene": "Start", "by": "manual"},
    ]
    assert [p["recording"] for n, p in seen if n == "obs.recording_changed"] == [
        True,
        False,
    ]


async def test_events_of_a_category_the_plugin_did_not_ask_for_are_not_even_sent(
    obs: FakeObs,
) -> None:
    """The recording holds an `InputMuteStateChanged`; the plugin subscribes to general, scene and
    output events only, so the fake never delivers it."""
    client = ObsFakeClient(secret=None)
    plugin = create_obs(make_obs_api(client, port=obs.port))
    await plugin.start()
    try:
        await wait_until(lambda: plugin.client.identified, what="the plugin to connect")
        kinds = {event["eventType"] for event in obs_events("obs_stream_session")}
        assert "InputMuteStateChanged" in kinds
        delivered: list[str] = []
        original = plugin._on_obs_event

        async def spy(event_type: str, data: dict[str, Any]) -> None:
            delivered.append(event_type)
            await original(event_type, data)

        plugin.client._on_event = spy
        await obs.replay_events(obs_events("obs_stream_session"))
        await wait_until(lambda: "ExitStarted" in delivered, what="the last event")
    finally:
        await plugin.stop()
    assert "InputMuteStateChanged" not in delivered
    assert delivered[0] == "CurrentProgramSceneChanged"
