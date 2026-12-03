"""Recorded event shapes, how to play them back, and what keeps them fit to be public.

A recording is a newline-delimited JSON file (`.ndjson`) under `recordings/`. Every line is one
object with a `seq` and a `dir`:

- `{"dir": "note", "text": ...}` - a comment about the recording (where the shape comes from);
- `{"dir": "server", "line": "<one IRC line>"}` - what a Twitch chat server sent (Twitch);
- `{"dir": "server", "event": {"eventType": ..., "eventData": ...}}` - an obs-websocket `Event`
  (OBS).

Only `server` entries are played back; what the client sent in answer is judged by the test, not
replayed. There is no timing in a recording: lines are played in order, as fast as the receiver
reads them, so a replay never depends on how long anything takes.

The shapes follow what the services document and send; every name, id, channel, file and text in
them is invented. `check_recording` holds a recording to that, and it works from allow lists: a
login, a channel, an OBS name or a path that is not on one is a problem until someone who knows it
is invented adds it. What it looks at:

- logins wherever an IRC line carries one: the sender's prefix, `login=`, every `*-login`,
  `*-user-name` and `*display-name` / `*displayName` tag, the first word of `system-msg`, the
  target of `CLEARCHAT`, and `@mentions` in the text and in a quoted reply;
- channel names;
- in OBS events: every `...Name` value, every path, and every key naming a login or a user;
- in every text: IP addresses (v4 and v6), e-mail addresses with any ending, links and host names
  with or without a scheme (only `example.invalid` and Twitch's own chat host pass), paths of a
  real machine, and the usual shapes of credentials.

It cannot know that a word in free chat text is somebody's real name: whoever adds a recording
reads it.
"""

from __future__ import annotations

import ipaddress
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

RECORDINGS_DIR = Path(__file__).resolve().parent / "recordings"

ALLOWED_LOGINS = re.compile(r"(viewer_\d{2}|raider_\d{2}|noxbot|nightbot|streamelements)")
ALLOWED_CHANNELS = frozenset({"examplechannel"})
#: Scene, input, source and filter names an OBS recording may use.
ALLOWED_OBS_NAMES = frozenset({"Start", "Live", "Pause", "Studio Microphone"})
#: The only file paths an OBS recording may hold: relative, in these folders, named "example...".
_ALLOWED_PATH = re.compile(r"(recordings|replays)/example[\w-]*\.(mkv|mp4)")
#: Endings that make "something.ending" a file name rather than a host name.
_FILE_ENDINGS = frozenset({"mkv", "mp4", "png", "jpg"})

_CHAT_HOST = "tmi.twitch.tv"
_HOSTMASK = re.compile(r"(\w+)!\1@\1\.tmi\.twitch\.tv")
_CHAT_HOST_NAMES = re.compile(r"(?:\b\w+\.)?\btmi\.twitch\.tv\b")
_EMAIL = re.compile(r"[^\s@;=:!<>()]+@(?:[\w-]+\.)+[^\W\d_]{2,}")
_IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_IPV6_CANDIDATE = re.compile(r"(?<![\w:.])[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?![\w:])")
_URL = re.compile(r"[a-z][a-z0-9+.-]*://([^/\s\"']+)[^\s\"']*", re.IGNORECASE)
_HOST_NAME = re.compile(r"(?<![\w.-])(?:[\w-]+\.)+[^\W\d_]{2,}(?![\w-])")
_MACHINE_PATH = re.compile(
    r"(?<![A-Za-z])[A-Za-z]:[\\/]|\\\\[\w.-]+\\|(?<![\w.])/(?:home|Users|root|mnt|media)/|(?<!\w)~/"
)
_CREDENTIALS = re.compile(
    r"oauth:|password|passwd|secret|token|api[_-]?key|authorization|bearer\s|stream[_ -]?key"
    r"|\bsk-[\w-]{16,}|\bgh[pousr]_[A-Za-z0-9]{20,}|\bAKIA[0-9A-Z]{16}\b"
    r"|\beyJ[\w-]{8,}\.[\w-]{4,}|-----BEGIN|\blive_\d+_[A-Za-z0-9]{10,}|\bxox[abprs]-",
    re.IGNORECASE,
)
#: Tags whose value is somebody's login or name.
_LOGIN_TAG = re.compile(r"(^|-)(login|user-name|display-?name)$", re.IGNORECASE)
_MENTION = re.compile(r"@(\w+)")


def load(source: str | Path) -> list[dict[str, Any]]:
    """Every entry of a recording, in order: `recordings/<name>.ndjson` for a name, or a file."""
    path = source if isinstance(source, Path) else RECORDINGS_DIR / f"{source}.ndjson"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def irc_lines(name: str) -> list[str]:
    """The IRC lines a Twitch recording has the server send."""
    return [entry["line"] for entry in load(name) if entry["dir"] == "server" and "line" in entry]


def obs_events(name: str) -> list[dict[str, Any]]:
    """The `{"eventType", "eventData"}` objects an OBS recording has the server send."""
    return [entry["event"] for entry in load(name) if entry["dir"] == "server" and "event" in entry]


def check_recording(source: str | Path) -> list[str]:
    """What is wrong with a recording as a public fixture; an empty list means nothing."""
    problems: list[str] = []
    entries = load(source)
    if [entry["seq"] for entry in entries] != list(range(len(entries))):
        problems.append("seq is not 0, 1, 2, ... in order")
    for entry in entries:
        found: list[str] = []
        if entry["dir"] not in ("note", "server"):
            found.append(f"unknown dir {entry['dir']!r}")
        for key, value in _walk(entry):
            if key == "line":
                found.extend(_irc_problems(value))
            else:
                found.extend(_text_problems(value))
        for key, value in _walk(entry.get("event", {})):
            found.extend(_obs_problems(key, value))
        problems.extend(f"seq {entry['seq']}: {problem}" for problem in found)
    return problems


def _walk(value: Any, key: str = "") -> Iterator[tuple[str, str]]:
    """Every string in a JSON value, with the key it stands under."""
    if isinstance(value, dict):
        for name, item in value.items():
            yield from _walk(item, str(name))
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item, key)
    elif isinstance(value, str):
        yield key, value


def _login_problem(login: str, where: str) -> list[str]:
    if ALLOWED_LOGINS.fullmatch(login.casefold()):
        return []
    return [f"login {login!r} in {where} is not an invented one"]


def _split_irc(line: str) -> tuple[dict[str, str], str, list[str], str]:
    """`(tags, prefix, head, trailing)`; `head` is the command and its middle parameters."""
    tags: dict[str, str] = {}
    if line.startswith("@"):
        block, _, line = line.partition(" ")
        for pair in block[1:].split(";"):
            name, _, value = pair.partition("=")
            tags[name] = value.replace("\\s", " ").replace("\\:", ";")
    prefix = ""
    if line.startswith(":"):
        prefix, _, line = line[1:].partition(" ")
    head, _, trailing = line.partition(" :")
    return tags, prefix, head.split(), trailing


def _irc_problems(line: str) -> list[str]:
    tags, prefix, head, trailing = _split_irc(line)
    found: list[str] = []
    mask = _HOSTMASK.fullmatch(prefix)
    if mask:
        found += _login_problem(mask.group(1), "the prefix")
    elif prefix.endswith("." + _CHAT_HOST):
        found += _login_problem(prefix.removesuffix("." + _CHAT_HOST), "the prefix")
    elif prefix not in ("", _CHAT_HOST):
        found.append(f"prefix {prefix!r} is neither Twitch's nor an invented viewer's")
    for name, value in tags.items():
        if value and _LOGIN_TAG.search(name):
            found += _login_problem(value, f"the {name} tag")
    first_word = tags.get("system-msg", "").split(" ", 1)[0]
    if first_word and not first_word.isdigit():
        found += _login_problem(first_word, "the start of system-msg")
    for parameter in head[1:]:
        if parameter.startswith("#") and parameter[1:] not in ALLOWED_CHANNELS:
            found.append(f"channel {parameter!r} is not an invented one")
    if head[:1] == ["CLEARCHAT"] and trailing:
        found += _login_problem(trailing, "the CLEARCHAT target")
    for text in (trailing, tags.get("reply-parent-msg-body", "")):
        for name in _MENTION.findall(_EMAIL.sub(" ", text)):
            found += _login_problem(name, "a mention")
    # Twitch's own host names in the middle of a line are part of the protocol, not links.
    texts = [_CHAT_HOST_NAMES.sub(" ", _HOSTMASK.sub(" ", trailing)), " ".join(head)]
    for text in [*texts, *tags.values()]:
        found += _text_problems(text)
    return found


def _obs_problems(key: str, value: str) -> list[str]:
    found: list[str] = []
    lowered = key.lower()
    if "login" in lowered or "user" in lowered:
        found += _login_problem(value, f"the {key} field")
    elif key.endswith("Name") and value not in ALLOWED_OBS_NAMES:
        found.append(f"{key} {value!r} is not on the list of invented OBS names")
    is_path = key.endswith("Path") or "/" in value or "\\" in value
    if is_path and not _ALLOWED_PATH.fullmatch(value):
        found.append(f"path {value!r} is not an invented relative one")
    return found


def _text_problems(text: str) -> list[str]:
    """What no string of a recording may hold, wherever it stands."""
    found: list[str] = []
    if _MACHINE_PATH.search(text):
        found.append("a path of a real machine")
    if _CREDENTIALS.search(text):
        found.append("looks like a credential")
    if _IPV4.search(text) or any(_is_ip(c) for c in _IPV6_CANDIDATE.findall(text)):
        found.append("an IP address")
    if _EMAIL.search(text):
        found.append("looks like an e-mail address")
        text = _EMAIL.sub(" ", text)
    for host in _URL.findall(text):
        if not _allowed_host(host):
            found.append(f"a link to {host!r}")
    for name in _HOST_NAME.findall(_URL.sub(" ", text)):
        if name.rsplit(".", 1)[-1].lower() not in _FILE_ENDINGS and not _allowed_host(name):
            found.append(f"a link or host name: {name!r}")
    return found


def _allowed_host(host: str) -> bool:
    host = host.lower()
    return host in ("example.invalid", _CHAT_HOST) or host.endswith(".example.invalid")


def _is_ip(candidate: str) -> bool:
    try:
        ipaddress.ip_address(candidate)
    except ValueError:
        return False
    return True
