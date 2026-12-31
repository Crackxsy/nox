"""Twitch chat bot plugin (Stream Bot).

Wraps one `TwitchIrcClient` (see `nox_plugin_twitch.irc_client`) and exposes it as: two tools
(`twitch.chat.send`, `twitch.chat.status.read`), the events named in `manifest.yaml`
(`twitch.connected/disconnected`, `twitch.chat_message` scored by a `RelevanceClassifier`,
`twitch.command_invoked`, `stream.funken_awarded`, `stream.minigame_started/ended`), and the built-
in `!rps`/`!funken`/`!streamplan`/`!befehle`/`!hilfe` chat commands (English aliases `!schedule`,
`!commands`, `!help`), all answered through the same `_send` path as the `twitch.chat.send` tool
(output filter, `ModerationGate` and rate limiter, never bypassed).

Funken are requested, never booked: chat messages, cheered bits, subscriptions, gifted subs and
raids become `stream.funken_awarded` events (`delta` 0 = "use the configured rate"), and the
core's `FunkenBooking` decides - cooldown, daily cap and "only while a stream session is live"
live there.

Health is reported honestly by `TwitchPlugin.health`: AVAILABLE only once actually connected and
joined; UNAVAILABLE when the plugin has no `nox/twitch/oauth_token`/`nox/twitch/bot_username`
secret yet (no bot account exists until the operator creates one) or Twitch is unreachable.
"""

from __future__ import annotations

import time
import uuid
from collections import deque
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, Field

from nox.core.events import HealthStatus
from nox.ipc.errors import ERR_PERMISSION, ERR_RATE_LIMITED, ERR_VALIDATION, IpcError
from nox.plugins.api import PluginApi
from nox.security.model import Risk
from nox.stream.guard import ON_AIR_PATH, StreamGuard

from .irc_client import TwitchIrcClient, TwitchRejectedError, has_line_break
from .moderation import ModerationGate
from .mood import ChatMood
from .outbound import filter_outbound
from .protocol import ChatTags, non_negative_int
from .ratelimit import RateLimiter
from .relevance import RelevanceClassifier
from .rps import ALIASES as RPS_ALIASES
from .rps import GERMAN_ALIASES as RPS_GERMAN_ALIASES
from .rps import RockPaperScissors, RpsResult
from .settings import private_names, resolve_settings

TWITCH_OAUTH_SECRET = "nox/twitch/oauth_token"  # noqa: S105 - a secret *name*, not a value
TWITCH_USERNAME_SECRET = "nox/twitch/bot_username"  # noqa: S105 - a secret *name*, not a value


class EmptyInput(BaseModel):
    """Tools that take no arguments."""


class ChatSendInput(BaseModel):
    #: One chat line: CR, LF and NUL are refused here (an IRC line ends at the first CR/LF, so the
    #: rest would run as a command of its own); `TwitchIrcClient.send_privmsg` refuses them again.
    text: str = Field(..., min_length=1, max_length=500, pattern=r"^[^\r\n\x00]+$")


#: What `!befehle` lists, as `(command, German usage, English usage)`. One table, so the list
#: cannot drift from what the bot answers: `test_every_listed_command_is_handled` pins that.
LISTED_COMMANDS: tuple[tuple[str, str, str], ...] = (
    ("rps", "!rps <stein|schere|papier>", "!rps <rock|paper|scissors>"),
    ("funken", "!funken", "!funken"),
    ("streamplan", "!streamplan", "!schedule"),
    ("befehle", "!befehle", "!commands"),
)

#: Commands that only inform. A busy chat asking the same thing must not turn the bot into a
#: spammer, so each of them answers at most once per `INFO_COMMAND_COOLDOWN_S`, for everyone.
INFO_COMMANDS: frozenset[str] = frozenset(
    {"befehle", "commands", "hilfe", "help", "streamplan", "schedule"}
)
INFO_COMMAND_COOLDOWN_S = 20.0

#: A viewer's chat messages are offered to the Funken ledger at most this often (the core applies
#: its own, configured cooldown on top - this only keeps the event traffic down).
MESSAGE_AWARD_GAP_S = 30.0

#: When the bot account is the streamer's own, Nox knows his own lines again by their words: this
#: many of the last ones, for this long.
SENT_MEMORY_LINES = 40
SENT_MEMORY_S = 60.0

#: Upper bound for the units of one gift-sub bundle, so a malformed tag cannot book a fortune.
MAX_GIFT_UNITS = 100


def command_list(lang: str) -> str:
    """The `!befehle` / `!commands` answer: every listed command with its usage."""
    if lang == "de":
        return "Befehle: " + ", ".join(german for _name, german, _english in LISTED_COMMANDS)
    return "Commands: " + ", ".join(english for _name, _german, english in LISTED_COMMANDS)


class TwitchPlugin:
    def __init__(self, api: PluginApi) -> None:
        self.api = api
        self._chat_event_id = 0
        #: `stream.twitch.*` from the configuration, with the deprecated manifest keys still
        #: honoured for one release (see `nox_plugin_twitch.settings`).
        self.settings = resolve_settings(api)
        self._channel = self.settings.channel

        self.relevance = RelevanceClassifier(
            list(self.settings.bot_names), cooldown_s=self.settings.relevance_cooldown_s
        )
        self.moderation = ModerationGate(
            blocklist=[str(b) for b in api.config.get("moderation_blocklist", [])]
        )
        #: Chat is public: every line is screened, whoever wrote it. For secrets at all times,
        #: for other private data while OBS reports a stream.
        names = private_names(api)
        self.guard = StreamGuard(lambda: names)
        self.rate_limiter = RateLimiter(
            max_messages=self.settings.rate_limit_max_messages,
            window_s=self.settings.rate_limit_window_s,
            min_gap_s=self.settings.rate_limit_min_gap_s,
        )
        self.rps = RockPaperScissors(
            cooldown_s=float(api.config.get("rps_cooldown_s", 30.0)),
            win_funken=float(api.config.get("rps_win_funken", 5.0)),
        )

        host = str(api.config.get("host", "irc.chat.twitch.tv"))
        port = int(api.config.get("port", 6697))
        self.client = TwitchIrcClient(
            host,
            port,
            channel=self._channel,
            token_provider=self._get_token,
            nick_provider=self._get_nick,
            on_privmsg=self._on_privmsg,
            on_usernotice=self._on_usernotice,
            on_connected=self._on_connected,
            on_disconnected=self._on_disconnected,
            tls=bool(api.config.get("tls", True)),
            min_backoff_s=self.settings.min_backoff_s,
            max_backoff_s=self.settings.max_backoff_s,
            authorize=lambda: self.api.egress.authorize(host, port, scheme="irc"),
        )
        self._commands: dict[str, Any] = {
            "rps": self._cmd_rps,
            "funken": self._cmd_funken,
            "befehle": self._cmd_help_de,
            "hilfe": self._cmd_help_de,
            "commands": self._cmd_help,
            "help": self._cmd_help,
            "streamplan": self._cmd_schedule_de,
            "schedule": self._cmd_schedule,
        }
        #: Injectable so tests can move time without sleeping.
        self._clock: Callable[[], float] = time.monotonic
        self.mood = ChatMood()
        self._info_answered_at: dict[str, float] = {}
        self._message_award_at: dict[str, float] = {}
        self._ignored = {name.lower() for name in self.settings.ignored_chatters}
        self._login = ""
        self._sent_lines: deque[tuple[float, str]] = deque(maxlen=SENT_MEMORY_LINES)

    async def _get_token(self) -> str | None:
        return await self.api.secrets.get(TWITCH_OAUTH_SECRET)

    async def _get_nick(self) -> str | None:
        """The bot account's login from the secret store, as Twitch wants it: lower case, without
        the `@` or `#` people tend to type in front of it. None until one is stored."""
        stored = await self.api.secrets.get(TWITCH_USERNAME_SECRET)
        return (stored or "").strip().lstrip("@#").strip().lower() or None

    async def _bot_login(self) -> str:
        """The bot account's login, lower case; read once (the secret store is an IPC call and
        the answer does not change while the worker runs). Empty until credentials exist."""
        if not self._login:
            self._login = await self._get_nick() or ""
        return self._login

    # -- lifecycle ---------------------------------------------------------------------------

    async def start(self) -> None:
        self.client.start()

    async def stop(self) -> None:
        await self.client.stop()

    # -- health --------------------------------------------------------------------------------

    async def health(self) -> tuple[HealthStatus, str]:
        if not (self.client.connected and self.client.joined):
            if await self._get_token() is None or await self._get_nick() is None:
                return (
                    HealthStatus.UNAVAILABLE,
                    f"no credentials configured: {TWITCH_OAUTH_SECRET}, {TWITCH_USERNAME_SECRET}",
                )
            return HealthStatus.UNAVAILABLE, self.client.last_error or "not connected to Twitch"
        return HealthStatus.AVAILABLE, "connected"

    # -- IRC event handling ----------------------------------------------------------------------

    async def _on_connected(self) -> None:
        await self.api.events.emit("twitch.connected", {"reason": ""})

    async def _on_disconnected(self, reason: str) -> None:
        self.mood.clear()
        await self.api.events.emit(
            "twitch.disconnected", {"reason": reason, "backoff_s": self.client.backoff_s}
        )

    async def _is_ignored(self, login: str, text: str = "") -> bool:
        """Another bot, or Nox himself: never answered, never paid, never able to trigger a
        command - two bots reacting to each other's `!` lines is a loop, and so is Nox answering
        what Nox said.

        With a bot account of his own, everything from that account is Nox's. When Nox was given
        the streamer's own account (the login is the channel's name), the same login is also the
        person streaming, whose chat and commands must keep working: then only a line Nox sent
        himself a moment ago is his. (Twitch does not send a connection its own lines back, so
        this only has to catch the same words arriving by another way.)"""
        name = login.lower()
        if name in self._ignored:
            return True
        if not name or name != await self._bot_login():
            return False
        if name != self.client.channel.lower():
            return True
        return self._said_recently(text)

    def _said_recently(self, text: str) -> bool:
        now = self._clock()
        line = text.strip()
        return any(said == line and now - at <= SENT_MEMORY_S for at, said in self._sent_lines)

    async def _on_privmsg(self, tags: ChatTags, login: str, _channel: str, text: str) -> None:
        if await self._is_ignored(login, text):
            return
        self._chat_event_id += 1
        chat_event_id = self._chat_event_id
        viewer_id = tags.user_id or login

        bot_login = await self._bot_login()
        relevance, addressed = self.relevance.classify(
            viewer_id,
            text,
            replied_to_bot=bool(bot_login) and tags.reply_parent_login == bot_login,
            bot_login=bot_login,
        )
        await self.api.events.emit(
            "twitch.chat_message",
            {
                "chat_event_id": chat_event_id,
                "viewer_id": viewer_id,
                "text": text,
                "channel": "public",
                "relevance": relevance,
                "addressed_to_nox": addressed,
            },
        )
        if text.startswith("!"):
            await self._handle_command(chat_event_id, viewer_id, text)
        else:
            await self._award_message(viewer_id)
            await self._note_mood(viewer_id, text)
        if tags.bits > 0:
            await self._award(viewer_id, "bit", float(tags.bits))

    async def _note_mood(self, viewer_id: str, text: str) -> None:
        """Off unless `stream.twitch.chat_mood`; the event names no viewer and quotes nothing."""
        if self.settings.chat_mood and self.mood.observe(viewer_id, text, self._clock()):
            await self.api.events.emit(
                "twitch.chat_mood_changed", {"category": "hype", "window": "short"}
            )

    # -- Funken requests ---------------------------------------------------------------------------

    async def _award(self, viewer_id: str, reason: str, units: float = 1.0) -> None:
        """Ask the core to credit `viewer_id`; `delta` 0 means "at the configured rate"."""
        if not viewer_id or units <= 0:
            return
        await self.api.events.emit(
            "stream.funken_awarded",
            {"viewer_id": viewer_id, "delta": 0.0, "reason": reason, "units": units},
        )

    async def _award_message(self, viewer_id: str) -> None:
        now = self._clock()
        last = self._message_award_at.get(viewer_id)
        if last is not None and now - last < MESSAGE_AWARD_GAP_S:
            return
        self._message_award_at[viewer_id] = now
        await self._award(viewer_id, "message")

    async def _on_usernotice(
        self, tags: dict[str, str], login: str, _channel: str, _text: str
    ) -> None:
        """Subscriptions, gifted subs and raids earn Funken (`msg-id` says which)."""
        if await self._is_ignored(login):
            return
        kind = tags.get("msg-id", "")
        user_id = tags.get("user-id", "") or login
        if kind in ("sub", "resub"):
            await self._award(user_id, "sub")
        elif kind == "subgift":
            if tags.get("msg-param-community-gift-id"):
                # One gift of several: Twitch announced it with a `submysterygift` (counted
                # there) and then sends one `subgift` per recipient, tagged with the same id.
                return
            await self._award(user_id, "sub")  # the gifter earns; the recipient is not the actor
        elif kind == "submysterygift":
            count = non_negative_int(tags.get("msg-param-mass-gift-count", 1))
            await self._award(user_id, "sub", float(min(count, MAX_GIFT_UNITS)))
        elif kind == "raid":
            await self._award(user_id, "raid")

    async def _handle_command(self, chat_event_id: int, viewer_id: str, text: str) -> None:
        parts = text[1:].split()
        if not parts:
            return
        command, args = parts[0].lower(), parts[1:]
        await self.api.events.emit(
            "twitch.command_invoked",
            {
                "chat_event_id": chat_event_id,
                "viewer_id": viewer_id,
                "command": command,
                "args": args,
            },
        )
        handler = self._commands.get(command)
        if handler is not None and command in INFO_COMMANDS:
            now = self._clock()
            last = self._info_answered_at.get(command)
            if last is not None and now - last < INFO_COMMAND_COOLDOWN_S:
                return
            self._info_answered_at[command] = now
        if handler is not None:
            try:
                await handler(viewer_id, args)
            except Exception as exc:  # noqa: BLE001 - a blocked/rate-limited reply must never tear
                # down the IRC read loop (it would look like a disconnect and force a reconnect).
                self.api.log.warning("twitch.command_reply_failed", command=command, error=str(exc))

    # -- built-in commands -------------------------------------------------------------------------

    async def _cmd_help(self, _viewer_id: str, _args: list[str]) -> None:
        """`!help` / `!commands` - English reply. `!hilfe` / `!befehle` are wired to
        `_cmd_help_de` instead (`_commands` in `__init__`): the dispatcher only ever hands a handler
        `(viewer_id, args)`, not the alias."""
        await self._send(command_list("en"))

    async def _cmd_help_de(self, _viewer_id: str, _args: list[str]) -> None:
        """`!hilfe` / `!befehle` - German reply, see `_cmd_help`."""
        await self._send(command_list("de"))

    async def _cmd_schedule_de(self, _viewer_id: str, _args: list[str]) -> None:
        """`!streamplan` - the schedule text the streamer wrote (`stream.twitch.schedule_text`)."""
        text = self.settings.schedule_text.strip()
        await self._send(
            f"Streamplan: {text}" if text else "Es ist noch kein Streamplan hinterlegt."
        )

    async def _cmd_schedule(self, _viewer_id: str, _args: list[str]) -> None:
        """`!schedule` - the same text, English frame."""
        text = self.settings.schedule_text.strip()
        await self._send(f"Schedule: {text}" if text else "No stream schedule has been set yet.")

    async def _cmd_funken(self, _viewer_id: str, _args: list[str]) -> None:
        """Balances live in the core's Funken ledger, not here (plugins never book
        Funken). `twitch.command_invoked` was already emitted by `_handle_command`; the core answers
        `!funken` later through its own `twitch.chat.send` call. Faking a balance here would violate
        the project standards' "no fake implementations", so this is intentionally a no-op."""
        return

    async def _cmd_rps(self, viewer_id: str, args: list[str]) -> None:
        if not args:
            await self._send("Usage: !rps rock|paper|scissors (or: stein|schere|papier)")
            return
        raw_choice = args[0].lower()
        lang = "de" if raw_choice in RPS_GERMAN_ALIASES else "en"
        choice = RPS_ALIASES.get(raw_choice)
        if choice is None:
            msg = (
                "Ungültige Wahl. Nutzung: !rps stein|schere|papier"
                if lang == "de"
                else "Invalid choice. Usage: !rps rock|paper|scissors"
            )
            await self._send(msg)
            return

        remaining = self.rps.cooldown_remaining(viewer_id)
        if remaining > 0:
            msg = (
                f"Warte noch {remaining:.0f}s bis zum nächsten !rps."
                if lang == "de"
                else f"Wait {remaining:.0f}s before your next !rps."
            )
            await self._send(msg)
            return

        result = self.rps.play(viewer_id, choice)
        session_id = uuid.uuid4().hex
        await self.api.events.emit(
            "stream.minigame_started",
            {"session_id": session_id, "game_id": "rps", "participants": [viewer_id]},
        )
        await self.api.events.emit(
            "stream.minigame_ended",
            {
                "session_id": session_id,
                "game_id": "rps",
                "participants": [viewer_id],
                "result": {
                    "viewer_choice": choice,
                    "bot_choice": result.bot_choice,
                    "outcome": result.outcome,
                },
            },
        )
        await self._send(self._rps_reply(lang, result))
        if result.outcome == "win":
            await self.api.events.emit(
                "stream.funken_awarded",
                {"viewer_id": viewer_id, "delta": self.rps.win_funken, "reason": "rps_win"},
            )

    def _rps_reply(self, lang: str, result: RpsResult) -> str:
        if lang == "de":
            texts = {
                "win": f"Ich habe {result.bot_choice} gewählt - du gewinnst!",
                "lose": f"Ich habe {result.bot_choice} gewählt - ich gewinne!",
                "tie": f"Beide {result.bot_choice} - unentschieden!",
            }
        else:
            texts = {
                "win": f"I chose {result.bot_choice} - you win!",
                "lose": f"I chose {result.bot_choice} - I win!",
                "tie": f"Both {result.bot_choice} - it's a tie!",
            }
        return texts[result.outcome]

    # -- send path (shared by the tool and every built-in command reply) ------------------------

    async def _may_be_live(self) -> bool:
        """Asked for every line, so a restart or a Twitch-only stream is known. Only a sure "no"
        from the core lets the guard relax; no answer is not a "no"."""
        try:
            on_air = await self.api.state.get(ON_AIR_PATH)
        except Exception as exc:  # noqa: BLE001 - whatever went wrong, the answer is unknown
            self.api.log.warning("twitch.stream_state_unknown", error=type(exc).__name__)
            return True
        return on_air is not False

    async def _send(self, text: str, *, checked: bool = False) -> dict[str, Any]:
        # `IpcError`, not a plain exception: a plain exception raised inside a tool handler is
        # re-wrapped into a generic "handler failed" message on its way back across the worker's
        # IPC boundary (`nox.ipc.client.IpcClient._answer`'s `except Exception` branch) - only an
        # `IpcError` survives that hop with its real message and a typed code intact.
        if has_line_break(text):
            raise IpcError(ERR_VALIDATION, "chat text must be one line (no CR, LF or NUL)")
        outbound = filter_outbound(text)
        if outbound.blocked:
            # The reason and the length only: the line is the model's or a viewer-influenced text.
            self.api.log.warning(
                "twitch.outbound_blocked", reason=outbound.blocked, chars=len(text)
            )
            raise IpcError(ERR_PERMISSION, f"message blocked by output filter: {outbound.blocked}")
        if outbound.changes:
            self.api.log.info("twitch.outbound_cleaned", changes=list(outbound.changes))
        text = outbound.text
        only = None if await self._may_be_live() else frozenset({"secret", "too_long"})
        held = self.guard.check_line(text, only=only)
        if held:
            # The kinds only, never the line.
            self.api.log.warning("twitch.outbound_private", kinds=list(held))
            raise IpcError(
                ERR_PERMISSION, f"message held back by the stream guard: {', '.join(held)}"
            )
        ok, reason = self.moderation.check(text)
        if not ok:
            raise IpcError(ERR_PERMISSION, f"message blocked by moderation gate: {reason}")
        allowed, rate_reason = self.rate_limiter.try_acquire()
        if not allowed:
            raise IpcError(ERR_RATE_LIMITED, f"rate limited: {rate_reason}")
        # Remembered before it leaves, so it is known however fast it comes back.
        self._sent_lines.append((self._clock(), text))
        if not checked:
            await self.client.send_privmsg(text)
        else:
            try:
                await self.client.send_checked(text)
            except TwitchRejectedError as exc:
                raise IpcError(ERR_PERMISSION, f"Twitch refused the message: {exc}") from exc
        return {"sent": True, "text": text}

    # -- tools -------------------------------------------------------------------------------------

    async def chat_send(self, data: ChatSendInput) -> dict[str, Any]:
        """`twitch.chat.send`: low risk, rate-limited, moderation-gated."""
        return await self._send(data.text, checked=True)

    async def chat_status_read(self, _data: EmptyInput) -> dict[str, Any]:
        """`twitch.chat.status.read`: read-only connection status, never fakes "connected"."""
        return {
            "connected": self.client.connected,
            "joined": self.client.joined,
            "channel": self._channel,
            "reason": self.client.last_error,
        }


def create(api: PluginApi) -> TwitchPlugin:
    plugin = TwitchPlugin(api)
    api.tools.register(
        "twitch.chat.send",
        ChatSendInput,
        plugin.chat_send,
        Risk.LOW,
        description="Send a chat message to the configured Twitch channel.",
        side_effects=True,
        local=False,
    )
    api.tools.register(
        "twitch.chat.status.read",
        EmptyInput,
        plugin.chat_status_read,
        Risk.READ,
        description="Read the Twitch IRC connection/join status.",
        side_effects=False,
        local=False,
    )
    return plugin
