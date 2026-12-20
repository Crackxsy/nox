"""Hardening of what Nox sends to Twitch chat and of who Nox listens to:

- the link and command-prefix rules judge the text that is really sent, not only the text that came
  in (a dropped `@` can glue two words into a domain);
- every at-sign counts toward the mention cap, wherever it stands, and dropping one never builds a
  new name;
- disguised domains are links too, and German words with "Punkt" are not;
- the moderation gate sees through look-alike letters, full-width forms, combining marks and
  invisible characters;
- a reply to the bot's own message is recognised on its own (no name in the text needed);
- other bots and the bot's own account are ignored for chat lines and for notices alike;
- a connection that dies in the middle of a reply is neither retried nor answered twice.

Everything runs against the plugin objects directly or the loopback fake server; no sleeps, no
clock.
"""

from __future__ import annotations

import asyncio
import itertools
import re
from typing import Any

import pytest
from nox_plugin_twitch import create
from nox_plugin_twitch import outbound as outbound_module
from nox_plugin_twitch.moderation import ModerationGate
from nox_plugin_twitch.outbound import (
    BLOCKED_COMMAND_PREFIX,
    BLOCKED_LINK,
    MAX_MENTIONS,
    MAX_OUTBOUND_CHARS,
    filter_outbound,
    matching_variants,
)
from nox_plugin_twitch.plugin import ChatSendInput, TwitchPlugin
from nox_plugin_twitch.protocol import ChatTags, parse_chat_tags

from nox.ipc.errors import IpcError

from .conftest import FakeClient, RecordingLogger, make_api
from .fake_irc_server import FakeIrcServer
from .test_irc_client import _wait_until

pytestmark = pytest.mark.timeout(30)

#: Characters that look like a Latin letter or are not visible, written as code points so that this
#: file holds no look-alike character itself.
CYRILLIC_A = chr(0x430)
CYRILLIC_E = chr(0x435)
CYRILLIC_O = chr(0x43E)
CYRILLIC_U = chr(0x443)
CYRILLIC_JE = chr(0x458)
FULLWIDTH_K = chr(0xFF4B)
FULLWIDTH_Y = chr(0xFF59)
FULLWIDTH_S = chr(0xFF53)
COMBINING_ACUTE = chr(0x301)
COMBINING_DIAERESIS = chr(0x308)
ZERO_WIDTH_SPACE = chr(0x200B)
U_UMLAUT = chr(0xFC)
A_UMLAUT = chr(0xE4)
O_UMLAUT = chr(0xF6)
SHARP_S = chr(0xDF)


# -- the rules judge the line that is sent ----------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        # Two mentions are fine, the third loses its `@` - and "foo dot net" is a domain.
        "@a @b foo dot @net",
        "@a @b foo dot @com",
        "@viewer_01 @viewer_02 name punkt @org",
        # The same with spaces around a dot: "name . @gg" would only be a link once the `@` is gone.
        "@a @b name . @gg",
    ],
)
def test_a_link_that_only_appears_once_the_extra_mention_lost_its_at_sign_is_refused(
    text: str,
) -> None:
    result = filter_outbound(text)
    assert result.blocked == BLOCKED_LINK
    assert result.text == ""


def test_the_same_words_with_a_mention_still_inside_the_cap_are_sent() -> None:
    """Only the glued form is a link: a single mention keeps its `@` and the line goes out."""
    result = filter_outbound("foo dot @com")
    assert result.blocked == ""
    assert result.text == "foo dot @com"
    assert result.changes == ()


def test_the_command_prefix_rule_also_judges_the_final_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whatever the mention step turns the line into is checked again before it can be sent."""
    monkeypatch.setattr(outbound_module, "_cap_mentions", lambda text: "/ban viewer_01")
    result = filter_outbound("@everyone hello")
    assert result.blocked == BLOCKED_COMMAND_PREFIX
    assert result.text == ""


def test_the_link_rule_also_judges_the_final_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbound_module, "_cap_mentions", lambda text: "see example.invalid")
    result = filter_outbound("@everyone hello")
    assert result.blocked == BLOCKED_LINK


# -- the mention cap counts every at-sign ----------------------------------------

FULLWIDTH_AT = chr(0xFF20)
SMALL_AT = chr(0xFE6B)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Wherever the sign stands, a mass mention loses it. A name that would stick to the word
        # before it keeps a space.
        ("wait .@everyone", "wait .everyone"),
        ("x@everyone", "x everyone"),
        ("_@everyone", "_ everyone"),
        ("(@here)", "(here)"),
        ("@@everyone", "everyone"),
        ("@@@all hi", "all hi"),
        (FULLWIDTH_AT + "everyone hi", "everyone hi"),
        (SMALL_AT + "channel hi", "channel hi"),
        ("@" + FULLWIDTH_AT + SMALL_AT + "everyone", "everyone"),
        # A run of signs in front of an ordinary name is one ping with one sign.
        ("@@viewer_01 hi", "@viewer_01 hi"),
        (FULLWIDTH_AT + "@viewer_01 hi", "@viewer_01 hi"),
        # No spelling gets more than two pings through.
        ("@a.@b.@c.@d", "@a.@b.c.d"),
        ("@a_@b_@c_@d", "@a_@b_ c_ d"),
        ("@a@b@c@d@e", "@a@b c d e"),
        ("so .@u1 .@u2 .@u3", "so .@u1 .@u2 .u3"),
        ("mail alex@host and @a @b", "mail alex@host and @a b"),
        # Dropping a sign never builds a new name out of what is around it.
        ("@a @every@one", "@a @every one"),
        ("@a @he@re", "@a @he re"),
        ("@every@all", "@every all"),
    ],
)
def test_every_at_sign_counts_toward_the_cap_and_no_mass_mention_survives(
    text: str, expected: str
) -> None:
    result = filter_outbound(text)
    assert (result.blocked, result.text) == ("", expected)
    _assert_pings_within_the_rules(result.text)


def test_a_line_of_dotted_mentions_that_starts_with_the_dot_is_a_command_line() -> None:
    assert filter_outbound(".@u1 .@u2 .@u3").blocked == BLOCKED_COMMAND_PREFIX


def _assert_pings_within_the_rules(sent_line: str) -> None:
    """What the line may hold, whatever it was made from: at most `MAX_MENTIONS` at-signs in front
    of a name, never two signs in a row in front of one, and no mass mention."""
    signs = "[@" + FULLWIDTH_AT + SMALL_AT + "]"
    assert len(re.findall(signs + r"(?=\w)", sent_line)) <= MAX_MENTIONS, sent_line
    assert re.search(signs + "{2,}" + r"\w", sent_line) is None, sent_line
    for name in re.findall(signs + r"(\w{1,25})", sent_line):
        assert name.casefold() not in {"everyone", "here", "channel", "all"}, sent_line


def test_the_rules_hold_for_every_short_combination_of_signs_names_and_glue() -> None:
    """Every line of one to four of these pieces: 30,940 of them."""
    pieces = ["@", FULLWIDTH_AT, " ", ".", "_", "x", "every", "one", "everyone", "all", "he"]
    pieces += ["re", "u1"]
    sent_lines = 0
    for length in range(1, 5):
        for combination in itertools.product(pieces, repeat=length):
            result = filter_outbound("".join(combination))
            if not result.blocked:
                sent_lines += 1
                _assert_pings_within_the_rules(result.text)
    assert sent_lines > 10_000  # the property is checked on real lines, not only on refusals


@pytest.mark.parametrize("name", ["everyone", "here", "channel", "all"])
def test_the_cut_to_length_cannot_leave_a_mass_mention_behind(name: str) -> None:
    # "@everyonexyz" is an ordinary name until the line is cut right after "everyone".
    head = "a" * (MAX_OUTBOUND_CHARS - len(name) - 3) + " "
    result = filter_outbound(head + "@" + name + "xyz and more text")
    assert result.blocked == ""
    assert result.text.endswith(" " + name + chr(0x2026))
    assert len(result.text) <= MAX_OUTBOUND_CHARS
    _assert_pings_within_the_rules(result.text)


@pytest.mark.parametrize("text", ["wait.@everyone", "end.@viewer_01 @a @b.@com", "foo.@@all"])
def test_words_glued_into_a_domain_by_a_dropped_sign_are_refused(text: str) -> None:
    """Why the final text is judged again: here removing the sign makes "word.word"."""
    result = filter_outbound(text)
    assert (result.blocked, result.text) == (BLOCKED_LINK, "")


# -- more ways to write a link ----------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "evil[.]com",
        "evil(.)com",
        "evil{.}com",
        "evil [.] com",
        "evil ( . ) com",
        "evil[.]lol",  # a bracketed dot: any ending
        "evil-dot-com",
        "evil_dot_com",
        "evil-punkt-de",
        "evil punkt de",
        "evil (punkt) de",
        "evil[punkt]de",
        "evil [dot] de",
        "evil dot de",
        "evil . de",
    ],
)
def test_a_disguised_domain_is_refused(text: str) -> None:
    assert filter_outbound(text).blocked == BLOCKED_LINK


@pytest.mark.parametrize(
    "text",
    [
        "Das ist der springende Punkt.",
        "Punkt acht Uhr geht es los",
        "Guter Punkt, danke dir!",
        "Unser Treffpunkt der Woche",
        "Der Treffpunkt bleibt gleich",
        "H" + chr(0xF6) + "hepunkt live im Stream",
        "Mein Standpunkt: weiter so",
        "Ein Punkt Vorsprung f" + chr(0xFC) + "r uns",
        "Punkt f" + chr(0xFC) + "r Punkt zum Sieg",
        "Der Punktestand ist ausgeglichen",
        "Ich bringe es auf den Punkt - denn so ist es",
        "Das war ein Drei-Punkte-Wurf",
        "Punkt, aus, Ende",
        "Das war gut. Denn jetzt geht es weiter",
        "Alles klar (siehe oben) und weiter",
    ],
)
def test_german_sentences_with_punkt_are_not_taken_for_links(text: str) -> None:
    result = filter_outbound(text)
    assert (result.blocked, result.text) == ("", text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("@everyone hi", "everyone hi"),
        ("(@everyone) hi", "(everyone) hi"),
        ("hi @here", "hi here"),
        ("hallo @viewer_01 @viewer_02 @viewer_03", "hallo @viewer_01 @viewer_02 viewer_03"),
        ("\n@viewer_01\n", "@viewer_01"),
    ],
)
def test_mentions_at_the_start_of_a_word_are_still_capped(text: str, expected: str) -> None:
    assert filter_outbound(text).text == expected


# -- the moderation gate folds what the output filter folds ----------------------------------------

LOOKALIKE_ROWS = [
    ("k" + CYRILLIC_U + "s", "illness_or_death_joke"),
    (FULLWIDTH_K + FULLWIDTH_Y + FULLWIDTH_S, "illness_or_death_joke"),
    ("k" + "y" + COMBINING_ACUTE + "s", "illness_or_death_joke"),
    ("ky" + ZERO_WIDTH_SPACE + "s", "illness_or_death_joke"),
    ("kill y" + CYRILLIC_O + "urself", "illness_or_death_joke"),
    ("h" + "a" + COMBINING_DIAERESIS + "ng dich auf", "illness_or_death_joke"),
    ("h" + A_UMLAUT + "ng dich auf", "illness_or_death_joke"),
    ("hey @viewer_01 send nud" + CYRILLIC_E + "s", "sexual_content_about_viewer"),
    ("@viewer_01 you idi" + CYRILLIC_O + "t", "insult_aimed_at_viewer"),
    ("r" + CYRILLIC_E + "al name is Sam Example", "doxxing"),
    ("call " + chr(0xFF15) * 3 + "-" + chr(0xFF11) * 3 + "-" + chr(0xFF14) * 4, "doxxing"),
    ("12 Main str" + CYRILLIC_E + CYRILLIC_E + "t", "doxxing"),
    (CYRILLIC_JE + "ews should die", "hate_speech_protected_group"),
    ("jews should d" + "i" + CYRILLIC_E, "hate_speech_protected_group"),
]


@pytest.mark.parametrize(("text", "reason"), LOOKALIKE_ROWS)
def test_the_gate_sees_through_lookalikes_full_width_forms_and_marks(
    text: str, reason: str
) -> None:
    ok, got = ModerationGate().check(text)
    assert (ok, got) == (False, reason)


def test_the_gate_sees_through_a_lookalike_in_a_blocklist_word() -> None:
    gate = ModerationGate(blocklist=["forbiddenword"])
    ok, reason = gate.check("this has forbidd" + CYRILLIC_E + "nword in it")
    assert (ok, reason) == (False, "blocklist:forbiddenword")


def test_a_blocklist_word_with_an_umlaut_matches_its_decomposed_spelling() -> None:
    gate = ModerationGate(blocklist=["gr" + U_UMLAUT + "n"])
    ok, reason = gate.check("so gr" + "u" + COMBINING_DIAERESIS + "n wie nie")
    assert (ok, reason) == (False, "blocklist:gr" + U_UMLAUT + "n")


@pytest.mark.parametrize(
    "text",
    [
        "Sch" + O_UMLAUT + "ne Gr" + U_UMLAUT + SHARP_S + "e an Zo" + chr(0xEB) + " und " + "Alex",
        "Thanks for the raid, welcome everyone!",
        "Das war toll, Zo" + chr(0xEB) + "!",
    ],
)
def test_harmless_text_with_accents_and_other_scripts_still_passes(text: str) -> None:
    assert ModerationGate().check(text) == (True, "")


@pytest.mark.parametrize(
    ("code", "latin"),
    [
        (0x03B1, "a"),
        (0x03B5, "e"),
        (0x03C1, "p"),
        (0x03C4, "t"),
        (0x0432, "b"),
        (0x043A, "k"),
        (0x043C, "m"),
        (0x043D, "h"),
        (0x0442, "t"),
        (0x1D00, "a"),
        (0x0299, "b"),
        (0x1D04, "c"),
        (0x1D05, "d"),
        (0x1D07, "e"),
        (0xA730, "f"),
        (0x0262, "g"),
        (0x029C, "h"),
        (0x026A, "i"),
        (0x1D0A, "j"),
        (0x1D0B, "k"),
        (0x029F, "l"),
        (0x1D0D, "m"),
        (0x0274, "n"),
        (0x1D0F, "o"),
        (0x1D18, "p"),
        (0x0280, "r"),
        (0xA731, "s"),
        (0x1D1B, "t"),
        (0x1D1C, "u"),
        (0x1D20, "v"),
        (0x1D21, "w"),
        (0x028F, "y"),
        (0x1D22, "z"),
    ],
)
def test_each_added_lookalike_is_folded_to_its_latin_letter(code: int, latin: str) -> None:
    assert matching_variants("x" + chr(code) + "x")[-1] == "x" + latin + "x"


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        # small capitals: "kys"
        (chr(0x1D0B) + chr(0x028F) + chr(0xA731), "illness_or_death_joke"),
        # each of the four Hangul fillers inside the word
        ("ky" + chr(0x115F) + "s", "illness_or_death_joke"),
        ("ky" + chr(0x1160) + "s", "illness_or_death_joke"),
        ("ky" + chr(0x3164) + "s", "illness_or_death_joke"),
        ("ky" + chr(0xFFA0) + "s", "illness_or_death_joke"),
        # Greek alpha and Cyrillic ve
        ("@viewer_01 you tr" + chr(0x03B1) + "sh", "insult_aimed_at_viewer"),
        (chr(0x0432) + "ring dich um", "illness_or_death_joke"),
    ],
)
def test_the_gate_sees_through_small_capitals_fillers_and_more_lookalikes(
    text: str, reason: str
) -> None:
    assert ModerationGate().check(text) == (False, reason)


def test_a_hangul_filler_does_not_hide_a_link_or_reach_chat() -> None:
    assert filter_outbound("exam" + chr(0x3164) + "ple.com").blocked == BLOCKED_LINK
    assert filter_outbound("Hal" + chr(0x3164) + "lo").text == "Hallo"


def test_matching_variants_hold_the_text_as_written_composed_and_folded() -> None:
    text = "H" + "a" + COMBINING_DIAERESIS + "ng " + CYRILLIC_U + "s"
    variants = matching_variants(text)
    assert variants[0] == text.lower()
    assert "h" + A_UMLAUT + "ng " + CYRILLIC_U + "s" in variants  # composed
    assert "hang ys" in variants  # folded
    assert len(variants) == len(set(variants))


async def test_a_lookalike_line_is_refused_by_the_gate_on_the_send_path(
    plugin: TwitchPlugin, sent: list[str]
) -> None:
    with pytest.raises(IpcError, match="moderation gate: illness_or_death_joke"):
        await plugin.chat_send(ChatSendInput(text="lol k" + CYRILLIC_U + "s"))
    assert sent == []


# -- fixtures for the plugin tests below ----------------------------------------


@pytest.fixture
def sent() -> list[str]:
    return []


@pytest.fixture
def events_client() -> FakeClient:
    return FakeClient()  # the bot's login is "noxbot"


@pytest.fixture
def plugin(events_client: FakeClient, sent: list[str]) -> TwitchPlugin:
    """A plugin that never connects: what it would send goes into `sent`."""
    api = make_api(events_client, port=1, logger=RecordingLogger(), rate_limit_min_gap_s=0.0)
    created = create(api)

    async def record(text: str) -> None:
        sent.append(text)

    created.client.send_privmsg = record  # type: ignore[method-assign]
    return created


def _chat_events(client: FakeClient) -> list[dict[str, Any]]:
    return [payload for name, payload in client.events if name == "twitch.chat_message"]


def _awards(client: FakeClient) -> list[dict[str, Any]]:
    return [payload for name, payload in client.events if name == "stream.funken_awarded"]


def _tags(**raw: str) -> ChatTags:
    return parse_chat_tags({"user-id": "42", **raw})


# -- a reply to the bot is recognised on its own ----------------------------------------


@pytest.mark.parametrize(
    ("raw_tags", "addressed", "relevance"),
    [
        ({"reply-parent-user-login": "noxbot"}, True, 0.6),
        ({"reply-parent-user-login": "NoxBot"}, True, 0.6),  # the server's spelling does not matter
        ({"reply-parent-user-login": "  noxbot "}, True, 0.6),
        ({"reply-parent-user-login": "viewer_02"}, False, 0.0),
        ({"reply-parent-user-login": ""}, False, 0.0),
        ({"reply-parent-msg-id": "abc"}, False, 0.0),  # a reply tag of another kind says nothing
        ({}, False, 0.0),
    ],
)
async def test_a_reply_to_the_bot_is_addressed_without_a_name_or_a_question(
    plugin: TwitchPlugin,
    events_client: FakeClient,
    raw_tags: dict[str, str],
    addressed: bool,
    relevance: float,
) -> None:
    # "genau das": no name, no question mark, no greeting - only the reply tag can address Nox.
    await plugin._on_privmsg(_tags(**raw_tags), "viewer_01", "testchannel", "genau das")
    (payload,) = _chat_events(events_client)
    assert payload["addressed_to_nox"] is addressed
    assert payload["relevance"] == pytest.approx(relevance)


async def test_without_a_bot_login_a_plain_message_is_never_a_reply_to_the_bot() -> None:
    """No credentials yet: both logins are "", and "" must not count as "the same login"."""
    client = FakeClient(bot_username=None)
    api = make_api(client, port=1, logger=RecordingLogger())
    plugin = create(api)
    await plugin._on_privmsg(_tags(), "viewer_01", "testchannel", "genau das")
    (payload,) = _chat_events(client)
    assert payload["addressed_to_nox"] is False
    assert payload["relevance"] == 0.0


async def test_the_reply_tag_is_read_from_a_real_privmsg_line() -> None:
    """From the wire to the flag: `parse_line` -> tags -> `ChatTags.reply_parent_login`."""
    from nox_plugin_twitch.protocol import parse_line

    line = (
        "@display-name=Viewer_01;user-id=42;reply-parent-user-login=NoxBot;reply-parent-msg-id=x "
        ":viewer_01!viewer_01@viewer_01.tmi.twitch.tv PRIVMSG #testchannel :genau das"
    )
    message = parse_line(line)
    assert parse_chat_tags(message.tags).reply_parent_login == "noxbot"


# -- other bots and Nox's own account are ignored ----------------------------------------


@pytest.mark.parametrize("login", ["nightbot", "NightBot", "streamelements", "noxbot", "NoxBot"])
async def test_chat_from_other_bots_and_from_the_own_account_is_dropped_completely(
    plugin: TwitchPlugin, events_client: FakeClient, sent: list[str], login: str
) -> None:
    await plugin._on_privmsg(_tags(bits="50"), login, "testchannel", "!befehle")
    await plugin._on_privmsg(_tags(), login, "testchannel", "hallo zusammen")
    assert events_client.events == []  # no chat event, no command, no award
    assert sent == []


async def test_an_ordinary_viewer_is_still_heard(
    plugin: TwitchPlugin, events_client: FakeClient, sent: list[str]
) -> None:
    await plugin._on_privmsg(_tags(), "viewer_01", "testchannel", "!befehle")
    assert len(_chat_events(events_client)) == 1
    assert len(sent) == 1


@pytest.mark.parametrize("login", ["nightbot", "NightBot", "noxbot", "NoxBot"])
@pytest.mark.parametrize(
    "msg_id", ["sub", "resub", "subgift", "submysterygift", "raid"], ids=lambda value: value
)
async def test_notices_from_other_bots_and_from_the_own_account_earn_nothing(
    plugin: TwitchPlugin, events_client: FakeClient, login: str, msg_id: str
) -> None:
    tags = {"msg-id": msg_id, "user-id": "42", "msg-param-mass-gift-count": "3"}
    await plugin._on_usernotice(tags, login, "testchannel", "")
    assert _awards(events_client) == []


async def test_a_notice_from_a_viewer_still_earns_funken(
    plugin: TwitchPlugin, events_client: FakeClient
) -> None:
    await plugin._on_usernotice({"msg-id": "sub", "user-id": "42"}, "viewer_01", "testchannel", "")
    assert [a["reason"] for a in _awards(events_client)] == ["sub"]


async def test_a_notice_without_a_login_is_not_taken_for_the_bot() -> None:
    """With no credentials the bot's login is "" - a notice with no login must not match it."""
    client = FakeClient(bot_username=None)
    plugin = create(make_api(client, port=1, logger=RecordingLogger()))
    await plugin._on_usernotice({"msg-id": "sub", "user-id": "42"}, "", "testchannel", "")
    assert [a["reason"] for a in _awards(client)] == ["sub"]


# -- the stored login -----------------------------------------------------------------------------


@pytest.mark.parametrize("stored", ["noxbot", "@NoxBot", "#noxbot", " @#NoxBot ", "# noxbot"])
async def test_an_at_sign_or_hash_in_front_of_the_stored_login_is_dropped(stored: str) -> None:
    server = FakeIrcServer()
    await server.start()
    client = FakeClient(bot_username=stored)
    plugin = create(make_api(client, port=server.port, logger=RecordingLogger()))
    await plugin.start()
    try:
        await _wait_until(lambda: plugin.client.joined)
        assert "NICK noxbot" in server.received_lines
        await plugin._on_privmsg(_tags(), "noxbot", "testchannel", "hallo")
        assert _chat_events(client) == []  # still recognised as Nox's own account
    finally:
        await plugin.stop()
        await server.stop()


@pytest.mark.parametrize("stored", ["", "@", "#", "  "])
async def test_a_stored_login_with_nothing_in_it_is_no_login(stored: str) -> None:
    plugin = create(make_api(FakeClient(bot_username=stored), port=1, logger=RecordingLogger()))
    assert await plugin._get_nick() is None


# -- Nox on the streamer's own account ------------------------------------------------------------


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def shared(sent: list[str]) -> tuple[TwitchPlugin, FakeClient, _Clock]:
    """Nox was given the streamer's account: the bot's login is the channel's name."""
    client = FakeClient(bot_username="TestChannel")
    api = make_api(
        client,
        port=1,
        logger=RecordingLogger(),
        rate_limit_min_gap_s=0.0,
        rate_limit_max_messages=100,
    )
    plugin = create(api)
    clock = _Clock()
    plugin._clock = clock

    async def record(text: str) -> None:
        sent.append(text)

    plugin.client.send_privmsg = record  # type: ignore[method-assign]
    return plugin, client, clock


async def test_the_streamer_is_still_heard_on_the_shared_account(
    shared: tuple[TwitchPlugin, FakeClient, _Clock], sent: list[str]
) -> None:
    plugin, client, _clock = shared
    await plugin._on_privmsg(_tags(), "testchannel", "testchannel", "hallo zusammen")
    await plugin._on_privmsg(_tags(), "testchannel", "testchannel", "!befehle")
    assert [c["text"] for c in _chat_events(client)] == ["hallo zusammen", "!befehle"]
    assert len(sent) == 1  # the streamer's command was answered
    assert [a["reason"] for a in _awards(client)] == ["message"]


async def test_nox_knows_his_own_words_again_on_the_shared_account(
    shared: tuple[TwitchPlugin, FakeClient, _Clock], sent: list[str]
) -> None:
    plugin, client, clock = shared
    await plugin._send("Klar, mach ich!")
    clock.now += 60.0  # at the edge of the memory: still known
    await plugin._on_privmsg(_tags(), "testchannel", "testchannel", " Klar, mach ich! ")
    assert _chat_events(client) == []
    await plugin._on_privmsg(_tags(), "viewer_01", "testchannel", "Klar, mach ich!")
    assert len(_chat_events(client)) == 1  # the same words from someone else are theirs
    clock.now += 0.1
    await plugin._on_privmsg(_tags(), "testchannel", "testchannel", "Klar, mach ich!")
    assert len(_chat_events(client)) == 2  # long enough ago: the streamer saying it


async def test_nox_remembers_his_last_40_lines(
    shared: tuple[TwitchPlugin, FakeClient, _Clock],
) -> None:
    plugin, client, _clock = shared
    for number in range(41):
        await plugin._send(f"Zeile {number}")
    await plugin._on_privmsg(_tags(), "testchannel", "testchannel", "Zeile 1")
    assert _chat_events(client) == []
    await plugin._on_privmsg(_tags(), "testchannel", "testchannel", "Zeile 0")
    assert len(_chat_events(client)) == 1  # the 41st line back is forgotten


async def test_a_notice_from_the_shared_account_is_the_streamers(
    shared: tuple[TwitchPlugin, FakeClient, _Clock],
) -> None:
    plugin, client, _clock = shared
    tags = {"msg-id": "sub", "user-id": "42"}
    await plugin._on_usernotice(tags, "testchannel", "testchannel", "")
    assert [a["reason"] for a in _awards(client)] == ["sub"]


async def test_with_an_account_of_its_own_everything_from_it_is_nox(
    plugin: TwitchPlugin, events_client: FakeClient, sent: list[str]
) -> None:
    await plugin._send("Klar, mach ich!")
    await plugin._on_privmsg(_tags(), "noxbot", "testchannel", "etwas ganz anderes")
    assert events_client.events == []


async def test_an_ignored_name_stays_ignored_even_when_it_is_the_shared_account(
    shared: tuple[TwitchPlugin, FakeClient, _Clock],
) -> None:
    plugin, client, _clock = shared
    plugin._ignored.add("testchannel")  # the streamer listed the account on purpose
    await plugin._on_privmsg(_tags(), "testchannel", "testchannel", "hallo")
    assert _chat_events(client) == []


# -- a connection that dies in the middle of a reply ----------------------------------------


class DroppingIrcServer(FakeIrcServer):
    """Closes the connection as soon as it has read a PRIVMSG line, like a network that fails
    between the bot's write and the server's answer."""

    def __init__(self) -> None:
        super().__init__()
        self.drop_next_privmsg = True

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.append(writer)
        try:
            while True:
                raw = await reader.readline()
                if not raw:
                    return
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                self.received_lines.append(line)
                if line.startswith("NICK "):
                    self._nick = line[len("NICK ") :].strip()
                elif line.startswith("JOIN "):
                    channel = line[len("JOIN ") :].strip()
                    self._joined_channel = channel
                    prefix = f"{self._nick}!{self._nick}@{self._nick}.tmi.twitch.tv"
                    await self._write(writer, f":{prefix} JOIN {channel}")
                elif line.startswith("PRIVMSG ") and self.drop_next_privmsg:
                    self.drop_next_privmsg = False
                    return  # the finally block closes the connection
        finally:
            if writer in self._writers:
                self._writers.remove(writer)
            writer.close()


def _privmsgs(server: FakeIrcServer) -> list[str]:
    return [line for line in server.received_lines if line.startswith("PRIVMSG ")]


def _joins(server: FakeIrcServer) -> int:
    return sum(1 for line in server.received_lines if line.startswith("JOIN "))


async def test_a_reply_cut_off_by_a_dropped_connection_is_not_sent_again() -> None:
    server = DroppingIrcServer()
    await server.start()
    client = FakeClient()
    plugin = create(make_api(client, port=server.port, rate_limit_min_gap_s=0.0))
    await plugin.start()
    try:
        await _wait_until(lambda: plugin.client.joined)
        await plugin._send("gg viewer_01")
        await _wait_until(lambda: len(_privmsgs(server)) == 1)
        await _wait_until(lambda: _joins(server) >= 2 and plugin.client.joined)
        # The client came back, joined again, and did not repeat the line.
        assert _privmsgs(server) == ["PRIVMSG #testchannel :gg viewer_01"]
        assert plugin.client.connected
    finally:
        await plugin.stop()
        await server.stop()


class _BrokenWriter:
    """A writer whose connection is gone: `write` is accepted, `drain` reports the reset."""

    def __init__(self) -> None:
        self.writes: list[bytes] = []
        self.drains = 0

    def write(self, data: bytes) -> None:
        self.writes.append(data)

    async def drain(self) -> None:
        self.drains += 1
        raise ConnectionResetError("connection reset by peer")


async def test_a_write_that_fails_is_reported_once_and_never_retried(
    events_client: FakeClient,
) -> None:
    api = make_api(
        events_client,
        port=1,
        logger=RecordingLogger(),
        rate_limit_max_messages=1,
        rate_limit_min_gap_s=0.0,
    )
    plugin = create(api)
    writer = _BrokenWriter()
    plugin.client._writer = writer  # type: ignore[assignment]
    plugin.client.connected = True

    with pytest.raises(ConnectionResetError):
        await plugin._send("gg viewer_01")

    assert writer.writes == [b"PRIVMSG #testchannel :gg viewer_01\r\n"]  # one attempt, one line
    assert writer.drains == 1
    # The failed attempt used the only slot of the send budget: failing does not make sending free.
    with pytest.raises(IpcError, match="rate limited"):
        await plugin._send("gg again")
    assert len(writer.writes) == 1
