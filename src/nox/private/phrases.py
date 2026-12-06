"""The spoken commands for private mode.

The whole utterance has to be the command. "Das ist privat", a question about private mode or a
sentence that merely contains the words never switch anything.
"""

from __future__ import annotations

import re

__all__ = ["mentions_private_mode", "match_private_command"]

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
_MODE = r"(?:(?:den|der|dein|deinen) )?(?:privatmodus|private mode)"
_PLEASE = r"(?:bitte )?"
_VERB_PLEASE = r" (?:bitte )?"
#: Phrasings with a verb, German and English. Whole utterance only, like the short ones above.
_ON_SENTENCES = re.compile(
    rf"^{_PLEASE}(?:"
    rf"{_MODE} (?:einschalten|anschalten|aktivieren|starten|an|ein|on)"
    rf"|(?:schalte|schalt|mach|mache|aktiviere|starte){_VERB_PLEASE}{_MODE}(?: (?:ein|an))?"
    rf"|(?:turn|switch) (?:on {_MODE}|{_MODE}(?: on)?)"
    rf"|(?:turn|switch) (?:to|into) {_MODE}"
    rf"|(?:enable|start|activate|go into|enter) {_MODE}"
    rf")(?: bitte)?$"
)
_OFF_SENTENCES = re.compile(
    rf"^{_PLEASE}(?:"
    rf"{_MODE} (?:ausschalten|abschalten|ausmachen|deaktivieren|beenden|verlassen|aus|off)"
    rf"|(?:schalte|schalt|mach|mache){_VERB_PLEASE}{_MODE} (?:aus|ab)"
    rf"|(?:deaktiviere|beende|verlasse){_VERB_PLEASE}{_MODE}"
    rf"|(?:turn|switch) (?:off {_MODE}|{_MODE} off)"
    rf"|(?:disable|end|leave|exit|stop|deactivate) {_MODE}"
    rf")(?: bitte)?$"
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


#: Speech recognition writes the word many ways: "Privat-Modus", "privater Modus", "im privaten
#: Modus". All of them mean the same thing and are folded into "privatmodus" before matching.
_SPELLINGS = re.compile(r"\bprivat(?:e[nmrs]?)? modus\b")


def _said(text: str) -> str:
    said = _WHITESPACE.sub(" ", _PUNCTUATION.sub(" ", text.lower())).strip()
    return _ADDRESS.sub("", _SPELLINGS.sub("privatmodus", said))


def match_private_command(text: str) -> bool | None:
    """True to switch private mode on, False to switch it off, None for anything else."""
    if "?" in text:
        return None
    said = _said(text)
    if said in _ON or _ON_SENTENCES.match(said):
        return True
    if said in _OFF or _OFF_SENTENCES.match(said):
        return False
    return None


def mentions_private_mode(text: str) -> bool:
    """Whether the sentence names private mode without being a command: a question, a request
    in other words, a remark. It switches nothing and is not sent to a model."""
    return re.search(r"\b(?:privatmodus|private mode)\b", _said(text)) is not None
