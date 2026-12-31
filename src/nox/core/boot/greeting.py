"""What Nox says when it is ready - including when it is not at its best.

The greeting used to be "Hallo, ich bin Nox. Ich bin bereit." whatever the state. In a real-world
install, Claude Code's login had expired, every answer came from the small local
model, and nothing said so: the answers were simply worse and Nox seemed broken. When the preferred
AI backend is not available at start, the greeting now says which brain is answering instead, why,
and - where there is one - what fixes it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Protocol

from nox.core.events import HealthStatus
from nox.core.health_reasons import provider_reason_code

__all__ = ["GREETING", "greeting_text"]

GREETING = {"de": "Hallo, ich bin Nox. Ich bin bereit.", "en": "Hi, I am Nox. I am ready."}

_NAMES = {
    "claude_code": {"de": "Claude", "en": "Claude"},
    "ollama": {"de": "das lokale Modell", "en": "the local model"},
    "rules": {"de": "feste Regeln", "en": "fixed rules"},
}

_LOGIN = {
    "de": "Die Anmeldung ist abgelaufen. Starte einmal claude in einer Konsole und gib "
    "slash login ein.",
    "en": "The login has expired. Run claude in a terminal once and type slash login.",
}
_NOT_INSTALLED = {
    "de": "Claude Code ist auf diesem Rechner nicht installiert.",
    "en": "Claude Code is not installed on this computer.",
}
_PAID = {
    "de": "Claude ist mit einem bezahlten Zugang angemeldet. Den nutze ich nicht, weil er extra "
    "kostet.",
    "en": "Claude is signed in with a paid account. I do not use it, because it costs extra.",
}
_NO_CONNECTION = {
    "de": "Es kommt gerade keine Verbindung zustande.",
    "en": "It cannot be reached right now.",
}

#: Health codes (`nox.core.health_reasons`) -> what the user can do about them. Looked up exactly,
#: never as part of a word: `login_unverified` ("could not be verified") is not an expired login,
#: and advising a new login for it would send the user to fix what is not broken. A code not listed
#: here is not paraphrased into advice.
_FIXES: Mapping[str, Mapping[str, str]] = {
    "login_required": _LOGIN,
    "not_installed": _NOT_INSTALLED,
    "paid_login_blocked": _PAID,
    "unreachable": _NO_CONNECTION,
    "probe_timeout": _NO_CONNECTION,
}


class _Health(Protocol):
    @property
    def status(self) -> HealthStatus: ...
    @property
    def reason(self) -> str: ...


def _pick(table: Mapping[str, str], language: str) -> str:
    return table["de"] if language.startswith("de") else table["en"]


def _name(provider: str, language: str) -> str:
    return _pick(_NAMES.get(provider, {"de": provider, "en": provider}), language)


def _fix_for(status: HealthStatus, reason: str, language: str) -> str:
    # A reason in a provider's own words (not through `HealthService`) is turned into its code
    # first, by whole words; the advice is then looked up by the exact code.
    fix = _FIXES.get(provider_reason_code(status, reason.strip()))
    return _pick(fix, language) if fix is not None else ""


_OFFER_SETUP = {
    "de": "Wenn du magst, sag „Nox, richte dich ein“.",
    "en": "If you like, say “Nox, set yourself up”.",
}


def greeting_text(
    language: str,
    health: Mapping[str, _Health],
    chain: Sequence[str],
    *,
    offer_setup: bool = False,
) -> str:
    """The spoken greeting for the current health of the backends in `chain`, best first.

    The first backend that is available answers; if that is not the first in the chain, the
    greeting says so. A backend whose health is not known yet is not reported as down.
    """
    text = _backend_greeting(language, health, chain)
    return f"{text} {_pick(_OFFER_SETUP, language)}" if offer_setup else text


def _backend_greeting(language: str, health: Mapping[str, _Health], chain: Sequence[str]) -> str:
    base = _pick(GREETING, language)
    if not chain:
        return base
    preferred = chain[0]
    state = health.get(f"ai.{preferred}")
    if state is None or state.status is HealthStatus.AVAILABLE:
        return base
    answering = next(
        (
            name
            for name in chain[1:]
            if (h := health.get(f"ai.{name}")) is not None and h.status is HealthStatus.AVAILABLE
        ),
        None,
    )
    german = language.startswith("de")
    if german:
        head = f"Hallo, ich bin Nox. {_name(preferred, language)} ist gerade nicht erreichbar"
        tail = "."
        if answering == "claude_code":
            tail = ", ich antworte erstmal über Claude aus deinem Abo."
        elif answering is not None:
            tail = (
                f", ich antworte erstmal über {_name(answering, language)} - das kann einfacher "
                "klingen."
            )
    else:
        head = f"Hi, I am Nox. {_name(preferred, language)} is not available right now"
        tail = "."
        if answering == "claude_code":
            tail = ", so Claude from your subscription is answering for now."
        elif answering is not None:
            tail = f", so {_name(answering, language)} is answering for now - it may sound simpler."
    fixes = [_fix_for(state.status, state.reason, language)]
    cloud = health.get("ai.claude_code")
    if preferred != "claude_code" and cloud is not None and cloud.reason == "paid_login_blocked":
        fixes.append(_pick(_PAID, language))
    return " ".join([f"{head}{tail}", *(fix for fix in fixes if fix)])
