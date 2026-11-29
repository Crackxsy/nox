"""The fake Twitch chat server against what Twitch's IRC documentation says, spoken to by a raw
client that shares no code with Nox's. If these fail, the fake is wrong - and every contract test
built on it with it."""

from __future__ import annotations

import asyncio

import pytest

from tests.unit.fakes import wait_until
from tests.workshop.fake_twitch import CHANNEL, FakeTwitchIrc, ReplyTo, tag_block, user_id_for
from tests.workshop.raw_clients import RawIrcClient

pytestmark = pytest.mark.timeout(30)


def _tags(line: str) -> dict[str, str]:
    """The tags of a line, unescaped the IRCv3 way (only what the tests here use)."""
    assert line.startswith("@")
    out = {}
    for pair in line[1:].split(" ", 1)[0].split(";"):
        key, _, value = pair.partition("=")
        out[key] = (
            value.replace("\\s", " ").replace("\\:", ";").replace("\\r", "\r").replace("\\n", "\n")
        )
    return out


# -- the login ----------------------------------------------------------------------------------


async def test_a_login_gets_the_welcome_numerics_the_ack_the_join_and_the_room_state(
    irc: FakeTwitchIrc,
) -> None:
    async with RawIrcClient(irc.port) as client:
        lines = await client.login()
    numerics = [line.split(" ")[1] for line in lines if line.startswith(":tmi.twitch.tv ")]
    assert numerics[:7] == ["001", "002", "003", "004", "375", "372", "376"]
    assert (
        ":tmi.twitch.tv CAP * ACK :twitch.tv/tags twitch.tv/commands twitch.tv/membership" in lines
    )
    assert f":noxbot!noxbot@noxbot.tmi.twitch.tv JOIN #{CHANNEL}" in lines
    assert lines[-1].endswith("366 noxbot #examplechannel :End of /NAMES list")
    assert irc.joined


async def test_room_state_and_user_state_follow_the_join_when_commands_were_requested(
    irc: FakeTwitchIrc,
) -> None:
    async with RawIrcClient(irc.port) as client:
        await client.login()
        rest = [await client.read_line(), await client.read_line()]
    assert rest[0].endswith(f"USERSTATE #{CHANNEL}")
    assert "display-name=noxbot" in rest[0]
    assert rest[1].endswith(f"ROOMSTATE #{CHANNEL}")
    assert "room-id=424242" in rest[1]


async def test_no_room_state_without_the_commands_capability(irc: FakeTwitchIrc) -> None:
    async with RawIrcClient(irc.port) as client:
        await client.send("PASS oauth:test-only")
        await client.send("NICK noxbot")
        await client.send("CAP REQ :twitch.tv/tags")
        await client.send(f"JOIN #{CHANNEL}")
        lines = await client.read_until(lambda line: " 366 " in line)
        await client.send("PING :marker")
        pong = await client.read_line()
    assert not any("ROOMSTATE" in line or "USERSTATE" in line for line in lines)
    assert pong.endswith("PONG tmi.twitch.tv :marker")


async def test_an_unknown_capability_is_refused_with_nak(irc: FakeTwitchIrc) -> None:
    async with RawIrcClient(irc.port) as client:
        await client.send("CAP REQ :twitch.tv/tags example.invalid/nothing")
        assert await client.read_line() == (
            ":tmi.twitch.tv CAP * NAK :twitch.tv/tags example.invalid/nothing"
        )


async def test_a_wrong_token_is_refused_and_the_connection_closed() -> None:
    async with FakeTwitchIrc(valid_token="right") as irc, RawIrcClient(irc.port) as client:
        await client.send("PASS oauth:wrong")
        await client.send("NICK noxbot")
        assert await client.read_to_eof() == [
            ":tmi.twitch.tv NOTICE * :Login authentication failed"
        ]
    assert irc.open_connections == []


async def test_the_right_token_is_accepted() -> None:
    async with FakeTwitchIrc(valid_token="right") as irc, RawIrcClient(irc.port) as client:
        lines = await client.login(token="oauth:right")
    assert any(" 001 " in line for line in lines)


@pytest.mark.parametrize("token", ["no-prefix", ""])
async def test_a_token_without_the_oauth_prefix_is_improperly_formatted(
    irc: FakeTwitchIrc, token: str
) -> None:
    async with RawIrcClient(irc.port) as client:
        await client.send(f"PASS {token}")
        await client.send("NICK noxbot")
        assert await client.read_to_eof() == [":tmi.twitch.tv NOTICE * :Improperly formatted auth"]


async def test_a_join_before_the_login_is_ignored(irc: FakeTwitchIrc) -> None:
    async with RawIrcClient(irc.port) as client:
        await client.send(f"JOIN #{CHANNEL}")
        await client.send("PING :marker")
        assert (await client.read_line()).endswith("PONG tmi.twitch.tv :marker")
    assert not irc.joined


async def test_an_unknown_command_gets_a_421(irc: FakeTwitchIrc) -> None:
    async with RawIrcClient(irc.port) as client:
        await client.login()
        await client.read_line()  # USERSTATE
        await client.read_line()  # ROOMSTATE
        await client.send("FROBNICATE now")
        assert await client.read_line() == ":tmi.twitch.tv 421 noxbot FROBNICATE :Unknown command"


async def test_the_server_records_what_every_connection_sent(irc: FakeTwitchIrc) -> None:
    async with RawIrcClient(irc.port) as client:
        await client.login()
    assert irc.lines_of("PASS") == ["PASS oauth:test-only"]
    assert irc.lines_of("NICK") == ["NICK noxbot"]
    assert irc.lines_of("JOIN") == [f"JOIN #{CHANNEL}"]


# -- what the server sends ------------------------------------------------------------------------


async def test_ping_is_answered_and_a_pong_is_recorded(irc: FakeTwitchIrc) -> None:
    async with RawIrcClient(irc.port) as client:
        await client.login()
        await irc.ping("check")
        lines = await client.read_until(lambda line: line.startswith("PING"))
        await client.send("PONG :check")
        await wait_until(lambda: irc.pongs == ["PONG :check"], what="the PONG")
    assert lines[-1] == "PING :check"


async def test_a_chat_line_carries_the_tags_twitch_sends(irc: FakeTwitchIrc) -> None:
    async with RawIrcClient(irc.port) as client:
        await client.login()
        await irc.privmsg("viewer_01", "hallo zusammen", subscriber=True, bits=50)
        line = await client.read_until(lambda line: "PRIVMSG" in line)
    tags = _tags(line[-1])
    for key in (
        "badge-info",
        "badges",
        "color",
        "display-name",
        "emotes",
        "first-msg",
        "id",
        "mod",
        "room-id",
        "subscriber",
        "tmi-sent-ts",
        "turbo",
        "user-id",
        "user-type",
    ):
        assert key in tags, key
    assert tags["user-id"] == user_id_for("viewer_01")
    assert (tags["subscriber"], tags["bits"]) == ("1", "50")
    assert line[-1].endswith(
        f":viewer_01!viewer_01@viewer_01.tmi.twitch.tv PRIVMSG #{CHANNEL} :hallo zusammen"
    )


async def test_message_ids_and_timestamps_count_up_and_are_the_same_every_run(
    irc: FakeTwitchIrc,
) -> None:
    async with RawIrcClient(irc.port) as client:
        await client.login()
        await irc.privmsg("viewer_01", "eins")
        await irc.privmsg("viewer_02", "zwei")
        first = _tags((await client.read_until(lambda line: "eins" in line))[-1])
        second = _tags(await client.read_line())
    assert first["id"] == "00000000-0000-4000-8000-000000000001"
    assert second["id"] == "00000000-0000-4000-8000-000000000002"
    assert int(second["tmi-sent-ts"]) - int(first["tmi-sent-ts"]) == 1000


async def test_a_reply_carries_the_reply_parent_tags(irc: FakeTwitchIrc) -> None:
    async with RawIrcClient(irc.port) as client:
        await client.login()
        await irc.privmsg("viewer_01", "genau", reply_to=ReplyTo("noxbot", text="wie geht's?"))
        tags = _tags((await client.read_until(lambda line: "genau" in line))[-1])
    assert tags["reply-parent-user-login"] == "noxbot"
    assert tags["reply-parent-msg-body"] == "wie geht's?"
    assert tags["reply-parent-user-id"] == user_id_for("noxbot")


async def test_an_action_is_wrapped_in_ctcp_markers(irc: FakeTwitchIrc) -> None:
    async with RawIrcClient(irc.port) as client:
        await client.login()
        await irc.privmsg("viewer_01", "winkt", action=True)
        line = (await client.read_until(lambda line: "PRIVMSG" in line))[-1]
    assert line.endswith(":\x01ACTION winkt\x01")


async def test_a_user_notice_carries_its_message_parameters_as_tags(irc: FakeTwitchIrc) -> None:
    async with RawIrcClient(irc.port) as client:
        await client.login()
        await irc.usernotice(
            "raid", "raider_01", params={"viewerCount": "24", "login": "raider_01"}
        )
        line = (await client.read_until(lambda line: "USERNOTICE" in line))[-1]
    tags = _tags(line)
    assert tags["msg-id"] == "raid"
    assert tags["msg-param-viewerCount"] == "24"
    assert tags["login"] == "raider_01"
    assert line.endswith(f":tmi.twitch.tv USERNOTICE #{CHANNEL}")


def test_tag_values_are_escaped_the_ircv3_way() -> None:
    assert tag_block({"a": "x y;z\\w", "b": ""}) == "@a=x\\sy\\:z\\\\w;b="


async def test_reconnect_without_close_leaves_the_connection_open(irc: FakeTwitchIrc) -> None:
    async with RawIrcClient(irc.port) as client:
        await client.login()
        await irc.reconnect(close=False)
        lines = await client.read_until(lambda line: line.endswith("RECONNECT"))
        await client.send("PING :still-open")
        assert (await client.read_line()).endswith("PONG tmi.twitch.tv :still-open")
    assert lines[-1] == ":tmi.twitch.tv RECONNECT"


async def test_reconnect_says_so_and_then_closes_the_connection(irc: FakeTwitchIrc) -> None:
    async with RawIrcClient(irc.port) as client:
        await client.login()
        await irc.reconnect()
        lines = await client.read_to_eof()
    assert ":tmi.twitch.tv RECONNECT" in lines


# -- Twitch's send rules --------------------------------------------------------------------------


class Speaker:
    """Sends as the bot at a chosen server time and waits until the server has judged the line."""

    def __init__(self, irc: FakeTwitchIrc, client: RawIrcClient, now: list[float]) -> None:
        self.irc, self.client, self.now = irc, client, now

    def _judged(self) -> int:
        irc = self.irc
        return sum(
            len(x)
            for x in (irc.delivered, irc.refused_for_rate, irc.refused_as_duplicate, irc.ignored)
        )

    async def say(self, at: float, text: str, channel: str = CHANNEL) -> str:
        """What became of the line: delivered, rate, duplicate or ignored."""
        irc = self.irc
        piles = {
            "delivered": irc.delivered,
            "rate": irc.refused_for_rate,
            "duplicate": irc.refused_as_duplicate,
            "ignored": irc.ignored,
        }
        before = {name: len(pile) for name, pile in piles.items()}
        judged = self._judged()
        self.now[0] = at
        await self.client.send(f"PRIVMSG #{channel} :{text}")
        await wait_until(lambda: self._judged() > judged, what=f"the verdict on {text!r}")
        (outcome,) = [name for name, pile in piles.items() if len(pile) > before[name]]
        return outcome


def test_the_defaults_are_twitchs_published_numbers() -> None:
    plain = FakeTwitchIrc()
    assert (plain.send_limit, plain.send_window_s) == (20, 30.0)
    assert (plain.min_interval_s, plain.penalty_s) == (1.0, 3600.0)
    moderator = FakeTwitchIrc(bot_is_privileged=True)
    assert (moderator.send_limit, moderator.min_interval_s) == (100, 0.0)


async def test_going_over_the_budget_gets_the_bot_ignored_for_an_hour() -> None:
    now = [0.0]
    async with (
        FakeTwitchIrc(send_limit=3, clock=lambda: now[0]) as irc,
        RawIrcClient(irc.port) as client,
    ):
        await client.login()
        speaker = Speaker(irc, client, now)
        assert [await speaker.say(at, f"n{at}") for at in (0, 2, 4)] == ["delivered"] * 3
        assert await speaker.say(6, "eine zu viel") == "rate"
        notice = await client.read_until(lambda line: "msg_ratelimit" in line)
        # The 30 s window passing changes nothing: Twitch ignores the bot for an hour.
        assert await speaker.say(40, "nach dem Fenster") == "ignored"
        assert await speaker.say(6 + 3599.9, "fast eine Stunde") == "ignored"
        await client.send("PING :marker")
        silent = await client.read_until(lambda line: line.endswith(":marker"))
        assert await speaker.say(6 + 3600, "eine Stunde") == "delivered"
    assert "sending messages too quickly" in notice[-1]
    assert not any("NOTICE" in line for line in silent)  # ignored means without a word


async def test_reconnecting_does_not_lift_the_penalty() -> None:
    now = [0.0]
    async with FakeTwitchIrc(clock=lambda: now[0]) as irc:
        async with RawIrcClient(irc.port) as client:
            await client.login()
            speaker = Speaker(irc, client, now)
            await speaker.say(0, "a")
            assert await speaker.say(0.5, "b") == "rate"
        async with RawIrcClient(irc.port) as client:
            await client.login()
            assert await Speaker(irc, client, now).say(100, "neu verbunden") == "ignored"


@pytest.mark.parametrize(("gap", "outcome"), [(0.99, "rate"), (1.0, "delivered")])
async def test_one_message_per_second_per_channel_without_a_role(gap: float, outcome: str) -> None:
    now = [0.0]
    async with FakeTwitchIrc(clock=lambda: now[0]) as irc, RawIrcClient(irc.port) as client:
        await client.login()
        speaker = Speaker(irc, client, now)
        await speaker.say(10, "eins")
        assert await speaker.say(10, "anderer Kanal", channel="otherchannel") == "delivered"
        assert await speaker.say(10 + gap, "zwei") == outcome


@pytest.mark.parametrize(("at", "outcome"), [(29.9, "rate"), (30.0, "delivered")])
async def test_the_budget_is_exact_at_the_window_edge(at: float, outcome: str) -> None:
    now = [0.0]
    async with (
        FakeTwitchIrc(send_limit=1, clock=lambda: now[0]) as irc,
        RawIrcClient(irc.port) as client,
    ):
        await client.login()
        speaker = Speaker(irc, client, now)
        await speaker.say(0, "a")
        assert await speaker.say(at, "b") == outcome


async def test_a_moderator_has_the_larger_budget_no_per_second_rule_and_no_penalty() -> None:
    now = [0.0]
    async with (
        FakeTwitchIrc(bot_is_privileged=True, clock=lambda: now[0]) as irc,
        RawIrcClient(irc.port) as client,
    ):
        await client.login()
        speaker = Speaker(irc, client, now)
        outcomes = [await speaker.say(0, f"n{i}") for i in range(100)]
        assert outcomes == ["delivered"] * 100
        assert await speaker.say(0, "zu viel") == "rate"
        assert await speaker.say(30, "danach") == "delivered"
    assert irc.ignored == []


@pytest.mark.parametrize(("at", "outcome"), [(29.9, "duplicate"), (30.0, "delivered")])
async def test_an_identical_message_within_30_seconds_is_refused(at: float, outcome: str) -> None:
    now = [0.0]
    async with FakeTwitchIrc(clock=lambda: now[0]) as irc, RawIrcClient(irc.port) as client:
        await client.login()
        speaker = Speaker(irc, client, now)
        await speaker.say(0, "gleich")
        assert await speaker.say(at, "gleich") == outcome
        if outcome == "duplicate":
            await client.read_until(lambda line: "msg_duplicate" in line)


async def test_only_the_previous_message_counts_as_the_one_to_repeat() -> None:
    now = [0.0]
    async with FakeTwitchIrc(clock=lambda: now[0]) as irc, RawIrcClient(irc.port) as client:
        await client.login()
        speaker = Speaker(irc, client, now)
        outcomes = [await speaker.say(at, text) for at, text in ((0, "a"), (2, "b"), (4, "a"))]
    assert outcomes == ["delivered"] * 3


async def test_duplicates_can_be_switched_off() -> None:
    now = [0.0]
    async with (
        FakeTwitchIrc(reject_duplicates=False, clock=lambda: now[0]) as irc,
        RawIrcClient(irc.port) as client,
    ):
        await client.login()
        speaker = Speaker(irc, client, now)
        assert [await speaker.say(at, "gleich") for at in (0, 2)] == ["delivered"] * 2


# -- the failures a test can script ---------------------------------------------------------------


async def test_refuse_connections_closes_the_next_ones_at_once_then_recovers(
    irc: FakeTwitchIrc,
) -> None:
    irc.refuse_connections(2)
    for _ in range(2):
        async with RawIrcClient(irc.port) as client:
            assert await client.read_to_eof() == []
    async with RawIrcClient(irc.port) as client:
        lines = await client.login()
    assert any(" 001 " in line for line in lines)
    assert len(irc.connections) == 3


async def test_a_silent_connection_swallows_everything_and_answers_nothing(
    irc: FakeTwitchIrc,
) -> None:
    async with RawIrcClient(irc.port) as client:
        await client.login()
        await client.read_line()
        await client.read_line()
        irc.go_silent()
        await client.send("PING :nobody-home")
        await wait_until(
            lambda: "PING :nobody-home" in irc.connections[0].lines, what="the server reading it"
        )
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(client.reader.readline(), 0.3)
    assert irc.open_connections == [] or irc.open_connections[0].silent


async def test_drop_connections_closes_every_open_connection(irc: FakeTwitchIrc) -> None:
    async with RawIrcClient(irc.port) as one, RawIrcClient(irc.port) as two:
        await one.login()
        await two.login("another_bot")
        await irc.drop_connections()
        assert await one.read_to_eof() is not None
        assert await two.read_to_eof() is not None
    assert irc.open_connections == []
