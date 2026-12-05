"""What a confirmation shows: the whole call, readable, with nothing invisible in it.

The text is made from the very payload the handler receives afterwards (`nox.tools.executor`), so
what is shown is what runs. The permission decision stays bound to the `target`; this text is for
the person and is never matched, logged or audited.

- Control, direction-override and zero-width characters appear as `[U+....]`.
- Secret values are hidden only when they cannot be a program or a destination
  (`nox.core.redact.mask_for_prompt`); in doubt they are shown. Structures are always walked into,
  never hidden as a whole.
- A call with something hidden says so and cannot be remembered.
- A very long call is cut in the middle, says how much is missing, and cannot be remembered.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping
from typing import Any, NamedTuple

from nox.core.logging import is_secret_key
from nox.core.redact import HIDDEN, mask_for_prompt

MAX_DETAIL_CHARS = 20_000
_HEAD_CHARS = 15_000
_TAIL_CHARS = 4_000
_MAX_DEPTH = 8

#: Characters that print as nothing (or as a blank) although Unicode files them as letters,
#: marks or symbols.
_BLANK: frozenset[int] = frozenset(
    {0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x2800, 0x3164, 0xFFA0}
    | set(range(0x180B, 0x1810))
    | set(range(0xFE00, 0xFE10))
    | set(range(0xE0100, 0xE01F0))
)


def visible(text: str, *, keep_newlines: bool = True) -> str:
    """`text` with every character that could hide or reorder something written out."""
    out: list[str] = []
    for char in text.replace("\r\n", "\n") if keep_newlines else text:
        if char == " " or char == "\t" or (char == "\n" and keep_newlines):
            out.append(char)
            continue
        category = unicodedata.category(char)
        if category[0] in "CZ" or ord(char) in _BLANK:
            out.append(f"[U+{ord(char):04X}]")
        else:
            out.append(char)
    return "".join(out)


#: A value hidden for its name alone: one word that cannot be a path, a host, an address or an
#: option (no dot, slash, backslash or colon), and nothing a shell would act on. `auth:
#: login.example` or `secret: keys/prod` decide what the call does and stay visible.
_OPAQUE = re.compile(
    r"(?i)(?:(?:bearer|basic|token)[ \t]+)?(?![~\-])(?!localhost\Z)[^\s./\\:$`;|&<>(){}*?]+"
)


class Detail(NamedTuple):
    """What a confirmation shows, and what it could not show."""

    text: str
    #: Part of it was left out for length.
    truncated: bool
    #: A value was hidden: the person does not see everything that runs.
    masked: bool


def _hide_for_name(key: str, value: Any) -> bool:
    """Only a single value is ever hidden for its name: a structure is walked into, and a switch
    (`auth: false`) decides what happens."""
    if isinstance(value, bool) or not is_secret_key(key):
        return False
    if isinstance(value, int | float):
        return True
    return isinstance(value, str) and _OPAQUE.fullmatch(value) is not None


class _Masker:
    def __init__(self) -> None:
        self.hid_something = False

    def text(self, text: str) -> str:
        shown = mask_for_prompt(text)
        self.hid_something = self.hid_something or shown != text
        return shown

    def value(self, value: Any, depth: int = 0) -> Any:
        if depth > _MAX_DEPTH:
            # Never silently shorter than what runs: say it as JSON text instead of walking on.
            return self.text(json.dumps(value, ensure_ascii=False, default=str))
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, Mapping):
            shown: dict[str, Any] = {}
            for key, item in value.items():
                if _hide_for_name(str(key), item):
                    self.hid_something = True
                    shown[str(key)] = HIDDEN
                else:
                    shown[str(key)] = self.value(item, depth + 1)
            return shown
        if isinstance(value, list | tuple):
            return [self.value(item, depth + 1) for item in value]
        return value


def describe_arguments(arguments: Mapping[str, Any]) -> str:
    """One `name: value` entry per argument. Further lines of a value are indented, so a value
    can never pass for another argument. Unset arguments are left out."""
    lines: list[str] = []
    for key, value in arguments.items():
        if value is None:
            continue
        # A name with a line break in it could write further argument lines of its own.
        key = visible(str(key), keep_newlines=False)
        if isinstance(value, str):
            text = value.replace("\r\n", "\n")
        else:
            text = json.dumps(value, ensure_ascii=False)
        if "\n" in text:
            lines.append(f"{key}:")
            lines.extend(f"    {line}" for line in text.split("\n"))
        else:
            lines.append(f"{key}: {text}")
    return "\n".join(lines)


def confirmation_detail(arguments: Mapping[str, Any]) -> Detail:
    """The text to show for a call with these arguments."""
    masker = _Masker()
    text = visible(describe_arguments(masker.value(arguments)))
    if len(text) <= MAX_DETAIL_CHARS:
        return Detail(text, False, masker.hid_something)
    missing = len(text) - _HEAD_CHARS - _TAIL_CHARS
    cut = f"\n\n[... {missing} characters not shown ...]\n\n"
    return Detail(text[:_HEAD_CHARS] + cut + text[-_TAIL_CHARS:], True, masker.hid_something)
