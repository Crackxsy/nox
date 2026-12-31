"""Native confirmation dialog for `security.permission_requested` (Process Model, shell duties).

The dialog only collects a decision; the core enforces it. Voice never confirms here.

It says what the dashboard's permission prompt says (`ui/dashboard/src/PermissionPrompt.tsx`), in
the same words: the title is the yes/no question ("Darf Nox etwas löschen?"), then one sentence
with the device on its own ("Nox möchte auf **Laptop** löschen: Archiv/neu.zip"), the risk as a
word and the time left ("Risiko hoch · Noch 60 Sekunden. Ohne Antwort tut Nox es nicht."), a
countdown, "Für 8 Stunden erlauben" where the core keeps such a grant, and the security PIN only
while Nox controls a paired PC. Identifiers go under the details ("Technische Angaben").
"""

from __future__ import annotations

import html
from datetime import UTC, datetime
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QTextOption
from PySide6.QtWidgets import QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QWidget

from nox.shell.logic import (
    permission_device,
    permission_reply,
    rememberable,
    screen_check_line,
    voice_satellite_line,
)

#: The dashboard's question per action (`QUESTION_KEYS`); anything else asks "Darf Nox das?".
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

#: The dashboard's action words (`audit_action_*`); an unknown action keeps its identifier.
_ACTIONS = {
    "de": {
        "read": "lesen",
        "write": "schreiben",
        "delete": "löschen",
        "move": "verschieben",
        "list": "auflisten",
        "process_start": "Programm starten",
        "process_stop": "Programm beenden",
        "type_text": "Text eintippen",
        "input_send": "Tasten oder Maus senden",
        "screen_capture": "Bildschirm aufnehmen",
        "software_install": "Software installieren",
        "settings": "Einstellungen ändern",
        "set": "setzen",
        "start": "starten",
    },
    "en": {
        "read": "read",
        "write": "write",
        "delete": "delete",
        "move": "move",
        "list": "list",
        "process_start": "start a program",
        "process_stop": "stop a program",
        "type_text": "type text",
        "input_send": "send keys or mouse",
        "screen_capture": "capture the screen",
        "software_install": "install software",
        "settings": "change settings",
        "set": "set",
        "start": "start",
    },
}

_RISKS = {
    "de": {
        "read": "nur lesen",
        "low": "gering",
        "medium": "mittel",
        "high": "hoch",
        "critical": "kritisch",
    },
    "en": {
        "read": "read only",
        "low": "low",
        "medium": "medium",
        "high": "high",
        "critical": "critical",
    },
}

_TEXT = {
    "de": {
        "title": "Darf Nox das?",
        "sentence": "Nox möchte {action}: {target}",
        "sentence_none": "Nox möchte {action}.",
        "sentence_device": "Nox möchte auf {device} {action}: {target}",
        "sentence_device_none": "Nox möchte auf {device} {action}.",
        "risk": "Risiko {risk}",
        "left": "Noch {n} Sekunden. Ohne Antwort tut Nox es nicht.",
        "over": "Die Zeit ist um – ohne Antwort tut Nox es nicht.",
        "remember_hours": "Für {n} Stunden erlauben",
        "remember_hour": "Für 1 Stunde erlauben",
        "remember_minutes": "Für {n} Minuten erlauben",
        "remember_minute": "Für 1 Minute erlauben",
        "allow": "Erlauben",
        "deny": "Ablehnen",
        "pin": "Sicherheits-PIN",
        "pin_hint": (
            "Nox steuert gerade Maus und Tastatur auf einem PC: Erlauben braucht jetzt die PIN."
        ),
        "detail": "Genau das passiert",
        "detail_cut": "Zu lang, um alles zu zeigen: ein Teil fehlt. Nur Ablehnen ist möglich.",
        "detail_masked": "Geheime Werte sind verdeckt ([hidden]). Ausgeführt wird mit ihnen.",
        "agent": "Wer fragt",
        "tool": "Werkzeug",
        "action": "Aktion",
        "target": "Ziel",
        "device": "Gerät",
        "mode": "Modus",
    },
    "en": {
        "title": "May Nox do this?",
        "sentence": "Nox wants to {action}: {target}",
        "sentence_none": "Nox wants to {action}.",
        "sentence_device": "On {device}, Nox wants to {action}: {target}",
        "sentence_device_none": "On {device}, Nox wants to {action}.",
        "risk": "Risk {risk}",
        "left": "{n} seconds left. Without an answer, Nox will not do it.",
        "over": "Time is up – without an answer, Nox will not do it.",
        "remember_hours": "Allow for {n} hours",
        "remember_hour": "Allow for 1 hour",
        "remember_minutes": "Allow for {n} minutes",
        "remember_minute": "Allow for 1 minute",
        "allow": "Allow",
        "deny": "Deny",
        "pin": "Security PIN",
        "pin_hint": "Nox is controlling mouse and keyboard on a PC: allowing now needs the PIN.",
        "detail": "Exactly this happens",
        "detail_cut": "Too long to show in full: part is missing. It can only be denied.",
        "detail_masked": "Secret values are hidden ([hidden]). What runs contains them.",
        "agent": "Asked by",
        "tool": "Tool",
        "action": "Action",
        "target": "Target",
        "device": "Device",
        "mode": "Mode",
    },
}


def _lang(language: str) -> str:
    return "de" if language.startswith("de") else "en"


def question(request: dict[str, Any], language: str = "de") -> str:
    """The dialog's title: the dashboard's yes/no question for this action."""
    lang = _lang(language)
    return _QUESTIONS[lang].get(str(request.get("action", "")), _TEXT[lang]["title"])


def sentence(request: dict[str, Any], language: str = "de", *, rich: bool = False) -> str:
    """'Nox möchte auf Laptop löschen: Archiv/neu.zip' - the device in bold when `rich` (then
    everything else is escaped: names and targets are never markup)."""
    lang = _lang(language)
    t = _TEXT[lang]
    action_id = str(request.get("action", ""))
    action = _ACTIONS[lang].get(action_id, action_id or "?")
    device, target = permission_device(request)
    if request.get("detail") and target.startswith("complex:"):
        target = ""  # only the fingerprint of the command line, which is shown below

    def esc(text: str) -> str:
        return html.escape(text) if rich else text

    if device:
        named = f"<b>{esc(device)}</b>" if rich else device
        key = "sentence_device" if target else "sentence_device_none"
        return t[key].format(device=named, action=esc(action), target=esc(target))
    key = "sentence" if target else "sentence_none"
    return t[key].format(action=esc(action), target=esc(target))


def seconds_left(request: dict[str, Any], now: datetime | None = None) -> int | None:
    """Whole seconds until the core gives up on this question; None when it did not say."""
    raw = request.get("expires_at")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        expires = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=UTC)
    left = (expires - (now or datetime.now(UTC))).total_seconds()
    return max(0, int(left + 0.999))


def risk_line(request: dict[str, Any], language: str = "de", left: int | None = None) -> str:
    """'Risiko hoch · Noch 60 Sekunden. Ohne Antwort tut Nox es nicht.'"""
    lang = _lang(language)
    t = _TEXT[lang]
    parts = []
    risk = str(request.get("risk", ""))
    if risk:
        parts.append(t["risk"].format(risk=_RISKS[lang].get(risk, risk)))
    if left is not None:
        parts.append(t["left"].format(n=left) if left > 0 else t["over"])
    return " · ".join(parts)


def remember_label(request: dict[str, Any], language: str = "de") -> str | None:
    """'Für 8 Stunden erlauben', from how long the core keeps the grant (the dashboard's
    `rememberLabel`); None when it keeps none - high or critical risk, or the core did not say -
    and then it is not offered. Never "always"."""
    if not rememberable(request):
        return None
    try:
        seconds = float(request.get("remember_ttl_s") or 0)
    except (TypeError, ValueError):
        return None
    if seconds <= 0:
        return None
    t = _TEXT[_lang(language)]
    if seconds >= 3600 and seconds % 3600 == 0:
        hours = int(seconds // 3600)
        return t["remember_hour"] if hours == 1 else t["remember_hours"].format(n=hours)
    minutes = max(1, round(seconds / 60))
    return t["remember_minute"] if minutes == 1 else t["remember_minutes"].format(n=minutes)


_STOP_FAILURES = {
    "failed": {
        "de": (
            "Stopp fehlgeschlagen: {why} Nox läuft vielleicht noch. Drücke den Stopp noch "
            "einmal; hilft das nicht, melde dich ab oder starte den Rechner neu."
        ),
        "en": (
            "Stop failed: {why} Nox may still be running. Press Stop again; if that does not "
            "help, sign out or restart the computer."
        ),
    },
    "incomplete": {
        "de": (
            "Stopp unvollständig: {why} Beende Nox über sein Symbol (\u201eBeenden\u201c); "
            "läuft dann noch etwas, melde dich ab oder starte den Rechner neu."
        ),
        "en": (
            "Stop incomplete: {why} Quit Nox from its icon (Quit); if something still runs, "
            "sign out or restart the computer."
        ),
    },
}
_STOP_CAUSES = {
    "no_token": {
        "de": "der Zugang zum Wächterprozess fehlt.",
        "en": "the key to the watchdog is missing.",
    },
    "unreachable": {
        "de": "der Wächterprozess antwortet nicht.",
        "en": "the watchdog does not answer.",
    },
    "refused": {
        "de": "der Wächterprozess hat ihn nicht bestätigt.",
        "en": "the watchdog did not confirm it.",
    },
    "unfinished": {
        "de": "nicht alles ließ sich anhalten.",
        "en": "not everything could be stopped.",
    },
}


def stop_failure_text(cause: str, language: str) -> str:
    """What the person reads when the stop did not work, and what to do then."""
    lang = _lang(language)
    kind = "incomplete" if cause == "unfinished" else "failed"
    why = _STOP_CAUSES[cause][lang]
    return _STOP_FAILURES[kind][lang].format(why=why[0].upper() + why[1:])


def stop_failure_box(text: str, parent: QWidget | None = None) -> QMessageBox:
    """A warning that stays until the person closes it; not modal, so the stop stays usable."""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Critical)
    box.setWindowTitle("Nox")
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(text)
    box.setWindowModality(Qt.WindowModality.NonModal)
    box.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
    return box


class PermissionDialog:
    """Wraps a QMessageBox so tests can inspect it offscreen without exec."""

    def __init__(
        self,
        request: dict[str, Any],
        *,
        language: str = "de",
        parent: QWidget | None = None,
        node_control: bool = False,
    ) -> None:
        self.request = request
        self.language = language
        t = _TEXT[_lang(language)]
        self.box = QMessageBox(parent)
        self.box.setIcon(QMessageBox.Icon.Question)
        self.box.setWindowTitle(question(request, language))
        self.box.setTextFormat(Qt.TextFormat.RichText)
        self.box.setText(sentence(request, language, rich=True))
        self._extra = "\n".join(
            x
            for x in (
                voice_satellite_line(request, language),
                screen_check_line(request, language),
            )
            if x
        )
        self.update_left()
        device, target = permission_device(request)
        details = [
            f"{t['agent']}: {request.get('agent', '?')}",
            f"{t['tool']}: {request.get('tool', '?')}",
            f"{t['action']}: {request.get('action', '?')}",
        ]
        if device:
            details.append(f"{t['device']}: {device}")
        if target:
            details.append(f"{t['target']}: {target}")
        if request.get("mode"):
            details.append(f"{t['mode']}: {request['mode']}")
        self.box.setDetailedText("\n".join(details))
        # While Nox controls mouse and keyboard on a paired PC, "allow" needs the security PIN
        # (`nox.node.hub.session_access.NodeSessionCondition`); otherwise there is no field at all.
        self.node_control = node_control
        #: Somebody else answered the question while this dialog was open.
        self.dismissed = False
        self.detail: QPlainTextEdit | None = None
        shown = request.get("detail")
        if isinstance(shown, str) and shown:
            heading = t["detail"]
            if request.get("detail_truncated"):
                heading = f"{heading}\n{t['detail_cut']}"
            if request.get("detail_masked"):
                heading = f"{heading}\n{t['detail_masked']}"
            self._add_rows(QLabel(heading), self._detail_box(shown, heading))
        self.pin_label = QLabel(t["pin"])
        self.pin = QLineEdit()
        self.pin.setEchoMode(QLineEdit.EchoMode.Password)
        self.pin.setToolTip(t["pin_hint"])
        self.pin_label.setBuddy(self.pin)
        if node_control:
            self._add_rows(self.pin_label, self.pin)
        else:
            self.pin_label.setVisible(False)
            self.pin.setVisible(False)
        self.allow_button = self.box.addButton(t["allow"], QMessageBox.ButtonRole.AcceptRole)
        self.deny_button = self.box.addButton(t["deny"], QMessageBox.ButtonRole.RejectRole)
        # A call with its middle left out is never allowed: nobody can read what would run.
        cut = bool(request.get("detail_truncated"))
        self.allow_button.setEnabled(not cut)
        label = None if cut else remember_label(request, language)
        # As long as the core keeps the grant - never "always", never at high risk.
        self.remember_button = (
            self.box.addButton(label, QMessageBox.ButtonRole.YesRole) if label else None
        )
        self.box.setDefaultButton(self.deny_button)
        self.box.setEscapeButton(self.deny_button)
        self.timer = QTimer(self.box)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self._tick)

    def _detail_box(self, text: str, name: str) -> QPlainTextEdit:
        """The whole call: plain text (never markup), wrapped anywhere, scrollable to the end."""
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setPlainText(text)
        self.detail.setAccessibleName(name)
        self.detail.setTabChangesFocus(True)
        self.detail.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.detail.setMinimumSize(480, 120)
        self.detail.setMaximumHeight(260)
        return self.detail

    def _add_rows(self, *widgets: QWidget) -> None:
        # The grid inside QMessageBox: full-width rows below its own text.
        layout: Any = self.box.layout()
        if layout is None:
            return
        for widget in widgets:
            layout.addWidget(widget, layout.rowCount(), 0, 1, layout.columnCount())

    def update_left(self, now: datetime | None = None) -> int | None:
        """Refresh the risk and countdown line; returns the seconds left (None: not known)."""
        left = seconds_left(self.request, now)
        line = risk_line(self.request, self.language, left)
        self.box.setInformativeText("\n".join(x for x in (self._extra, line) if x))
        return left

    def _tick(self) -> None:
        if self.update_left() == 0:
            # The core has said no by itself: there is nothing left to answer.
            self.timer.stop()
            self.box.reject()

    def dismiss(self) -> None:
        """Take the dialog away: the question is decided, so this one sends no answer."""
        self.dismissed = True
        self.timer.stop()
        self.box.done(0)

    def decision(self, allowed: bool, *, remember: bool = False) -> dict[str, Any]:
        """Reply payload for the chosen answer."""
        return permission_reply(
            self.request,
            allow=allowed,
            remember=remember,
            pin=self.pin.text() if self.node_control else "",
        )

    def run(self) -> dict[str, Any] | None:
        """Modal; returns the `security.permission.reply` payload. Closing the box means deny;
        None when the question was decided elsewhere (`dismiss`)."""
        if seconds_left(self.request) is not None:
            self.timer.start()
        self.box.exec()
        self.timer.stop()
        if self.dismissed:
            return None
        clicked = self.box.clickedButton()
        if self.remember_button is not None and clicked is self.remember_button:
            return self.decision(True, remember=True)
        return self.decision(clicked is self.allow_button)
