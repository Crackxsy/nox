"""What a confirmation shows: the whole call, readable, with nothing invisible in it.

The text is made from the very payload the handler receives afterwards (`nox.tools.executor`), so
what is shown is what runs. The permission decision stays bound to the `target`; this text is for
the person and is never matched, logged or audited.

- Control, direction-override and zero-width characters appear as `[U+....]`.
- Secret values are hidden (`nox.core.redact.mask_secrets`); everything that decides what a call
  does stays.
- A very long call is cut in the middle, says how much is missing, and cannot be remembered.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping
from typing import Any

from nox.core.logging import is_secret_key
from nox.core.redact import HIDDEN, mask_secrets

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


#: A value hidden for its name alone: one word, not a path, nothing a shell would act on. A
#: `secret_file: /etc/x` decides what the call does and stays visible.
_OPAQUE = re.compile(r"(?i)(?:(?:bearer|basic|token)\s+)?(?![./~\\])[^\s$`;|&<>()]+")


def _hide_for_name(key: str, value: Any) -> bool:
    if value in (None, "") or not is_secret_key(key):
        return False
    return not isinstance(value, str) or _OPAQUE.fullmatch(value) is not None


def _masked(value: Any, depth: int = 0) -> Any:
    if depth > _MAX_DEPTH:
        # Never silently shorter than what runs: say it as JSON text instead of walking on.
        return mask_secrets(json.dumps(value, ensure_ascii=False, default=str))
    if isinstance(value, str):
        return mask_secrets(value)
    if isinstance(value, Mapping):
        return {
            str(key): HIDDEN if _hide_for_name(str(key), item) else _masked(item, depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [_masked(item, depth + 1) for item in value]
    return value


def describe_arguments(arguments: Mapping[str, Any]) -> str:
    """One `name: value` entry per argument. Further lines of a value are indented, so a value
    can never pass for another argument. Unset arguments are left out."""
    lines: list[str] = []
    for key, value in _masked(arguments).items():
        if value is None:
            continue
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


def confirmation_detail(arguments: Mapping[str, Any]) -> tuple[str, bool]:
    """(the text to show, whether part of it had to be left out)."""
    text = visible(describe_arguments(arguments))
    if len(text) <= MAX_DETAIL_CHARS:
        return text, False
    missing = len(text) - _HEAD_CHARS - _TAIL_CHARS
    cut = f"\n\n[... {missing} characters not shown ...]\n\n"
    return text[:_HEAD_CHARS] + cut + text[-_TAIL_CHARS:], True
