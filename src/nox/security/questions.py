"""The yes/no question of a confirmation, in the dashboard's words (`QUESTION_KEYS`).

One table for the shell's dialog and for the voice that says the question aloud. It names the
action only: never a target, a path or an argument.
"""

from __future__ import annotations

__all__ = ["action_question"]

_QUESTIONS = {
    "de": {
        "process_start": "Darf Nox ein Programm starten?",
        "process_stop": "Darf Nox ein Programm beenden?",
        "delete": "Darf Nox etwas löschen?",
        "write": "Darf Nox etwas speichern?",
        "move": "Darf Nox etwas verschieben?",
        "read": "Darf Nox etwas lesen?",
        "type_text": "Darf Nox Maus und Tastatur benutzen?",
        "input_send": "Darf Nox Maus und Tastatur benutzen?",
        "screen_capture": "Darf Nox den Bildschirm ansehen?",
        "software_install": "Darf Nox etwas installieren?",
        "settings": "Darf Nox eine Einstellung ändern?",
        "set": "Darf Nox eine Einstellung ändern?",
        "request": "Darf Nox ins Internet?",
    },
    "en": {
        "process_start": "May Nox start a program?",
        "process_stop": "May Nox close a program?",
        "delete": "May Nox delete something?",
        "write": "May Nox save something?",
        "move": "May Nox move something?",
        "read": "May Nox read something?",
        "type_text": "May Nox use mouse and keyboard?",
        "input_send": "May Nox use mouse and keyboard?",
        "screen_capture": "May Nox look at the screen?",
        "software_install": "May Nox install something?",
        "settings": "May Nox change a setting?",
        "set": "May Nox change a setting?",
        "request": "May Nox go online?",
    },
}
_ANY = {"de": "Darf Nox das?", "en": "May Nox do this?"}


def action_question(action: str, language: str) -> str:
    """The question for `action`; the general one for an action this table does not know."""
    lang = "de" if language.startswith("de") else "en"
    return _QUESTIONS[lang].get(action, _ANY[lang])
