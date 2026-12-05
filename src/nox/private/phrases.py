"""The spoken commands for private mode.

The whole utterance has to be the command. "Das ist privat", a question about private mode or a
sentence that merely contains the words never switch anything.
"""

from __future__ import annotations

import re

__all__ = ["match_private_command"]

_PUNCTUATION = re.compile(r"[!.,;:…\"'’-]+")
_WHITESPACE = re.compile(r"\s+")
_ADDRESS = re.compile(r"^(?:(?:hey|ok|okay) )?nox | nox$")

_ON = frozenset(
    {
        "privat",
        "privat an",
        "privatmodus",
        "privatmodus an",
        "privatmodus ein",
        "private mode",
        "private mode on",
        "go private",
    }
)
_OFF = frozenset(
    {
        "privat aus",
        "privatmodus aus",
        "privatmodus beenden",
        "private mode off",
        "end private mode",
        "stop private mode",
    }
)


def match_private_command(text: str) -> bool | None:
    """True to switch private mode on, False to switch it off, None for anything else."""
    if "?" in text:
        return None
    said = _WHITESPACE.sub(" ", _PUNCTUATION.sub(" ", text.lower())).strip()
    said = _ADDRESS.sub("", said)
    if said in _ON:
        return True
    if said in _OFF:
        return False
    return None
