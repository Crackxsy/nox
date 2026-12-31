"""`nox pin reset`: the way back for an owner who forgot the PIN.

Only at the machine itself. There is no IPC request for it, so nothing that talks to Nox can ask
for it. It asks for a terminal, Nox stopped, a typed confirmation, and writes an audit entry before
the PIN goes. It releases no stop. These are guards against mistakes and remote callers, not a
boundary against a program running in the same user account, which can make a terminal of its own
or edit the secret store directly.
"""

from __future__ import annotations

import socket
import sqlite3
from collections.abc import Callable
from pathlib import Path

from nox.core.config import NoxConfig
from nox.data.db import Database
from nox.ipc.server import read_runtime_info
from nox.lan.terminal import interactive_terminal
from nox.security.audit import SqliteAuditLog
from nox.security.model import SecretStore
from nox.security.pin_attempts import SqlitePinAttemptStore
from nox.security.secret_names import SecretStoreError
from nox.security.secrets import PIN_SECRET_NAME, open_secret_store
from nox.settings.layers import UserConfigError
from nox.settings.pin_removal import save_switched_off

__all__ = ["CONFIRM_WORD", "PinResetError", "nox_is_running", "reset_pin"]

CONFIRM_WORD = {"de": "PIN ENTFERNEN", "en": "REMOVE PIN"}

_TEXT = {
    "de": {
        "no_terminal": "nox pin reset geht nur in einem Terminal, in dem du selbst tippst, an "
        "dem Rechner, auf dem Nox läuft (über SSH: ssh -t).",
        "running": "Erst Nox beenden (Tray: Beenden; Pi: sudo systemctl stop nox), dann noch "
        "einmal.",
        "none": "Es ist keine PIN gesetzt.",
        "warning": "WARNUNG: Die PIN wird ohne Abfrage der alten entfernt. Bis du eine neue "
        "setzt, kann jeder an diesem Rechner einen Sicherheits-Stopp aufheben und Einstellungen "
        "ändern, die sonst die PIN verlangen. Netzwerkzugriff und Computersteuerung werden "
        "ausgeschaltet. Der Vorgang steht im Audit-Protokoll.",
        "confirm": "Zum Bestätigen {word} eintippen",
        "aborted": "Nicht bestätigt. Nichts geändert.",
        "unrecorded": "Das lässt sich nicht im Audit-Protokoll festhalten ({error}). Nichts "
        "geändert.",
        "store": "Die PIN lässt sich nicht entfernen: {error}",
        "config": "Die Einstellungen lassen sich nicht speichern ({error}). Nichts geändert.",
        "done": "Die PIN ist entfernt, Netzwerkzugriff und Computersteuerung sind aus. Jetzt Nox "
        "starten, bei Bedarf fortsetzen und sofort eine neue PIN setzen: im Dashboard unter "
        "Einstellungen, Privatsphäre und Sicherheit (oder nox pin set).",
    },
    "en": {
        "no_terminal": "nox pin reset only works in a terminal you type into yourself, on the "
        "computer Nox runs on (over SSH: ssh -t).",
        "running": "Stop Nox first (tray: Quit; Pi: sudo systemctl stop nox), then try again.",
        "none": "No PIN is set.",
        "warning": "WARNING: this removes the PIN without asking for the old one. Until you set a "
        "new one, anyone at this computer can lift a security stop and change settings that "
        "otherwise ask for the PIN. Network access and computer control are switched off. It is "
        "written to the audit log.",
        "confirm": "Type {word} to confirm",
        "aborted": "Not confirmed. Nothing changed.",
        "unrecorded": "This cannot be written to the audit log ({error}). Nothing changed.",
        "store": "The PIN cannot be removed: {error}",
        "config": "The settings cannot be saved ({error}). Nothing changed.",
        "done": "The PIN is removed; network access and computer control are off. Now start "
        "Nox, lift a stop if there is one, and set a new PIN at once: in the dashboard under "
        "Settings, Privacy and security (or nox pin set).",
    },
}


class PinResetError(RuntimeError):
    """Why the PIN was not removed, as a sentence for the owner."""


def _listens(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1.0):
            return True
    except OSError:
        return False


def nox_is_running(config: NoxConfig) -> bool:
    """Whether a core or a supervisor of this installation answers on its port."""
    targets = {
        (config.ipc.host, config.ipc.port),
        (config.supervisor.control_host, config.supervisor.control_port),
    }
    info = read_runtime_info(Path(config.paths.runtime_dir))
    if isinstance(info.get("ws_port"), int):
        targets.add((str(info.get("host", "127.0.0.1")), info["ws_port"]))
    return any(_listens(host, port) for host, port in targets)


def reset_pin(
    config: NoxConfig,
    *,
    language: str,
    ask: Callable[[str], str],
    say: Callable[[str], None] = print,
    interactive: Callable[[], bool] = interactive_terminal,
    running: Callable[[NoxConfig], bool] = nox_is_running,
    secrets: SecretStore | None = None,
) -> None:
    text = _TEXT.get(language, _TEXT["en"])
    word = CONFIRM_WORD.get(language, CONFIRM_WORD["en"])
    if not interactive():
        raise PinResetError(text["no_terminal"])
    if running(config):
        raise PinResetError(text["running"])
    store = secrets if secrets is not None else open_secret_store(config.security.secret_store)
    try:
        missing = store.get(PIN_SECRET_NAME) is None
    except SecretStoreError as exc:
        raise PinResetError(text["store"].format(error=exc)) from exc
    # A PIN that was set and is not in this store still holds: this is the way out of that.
    if missing and not _pin_recorded(config):
        say(text["none"])
        return
    say(text["warning"])
    if ask(text["confirm"].format(word=word)).strip() != word:
        raise PinResetError(text["aborted"])
    if running(config):  # started while the question was open
        raise PinResetError(text["running"])
    _remove(config, store, text)
    say(text["done"])


def _pin_recorded(config: NoxConfig) -> bool:
    path = Path(config.paths.database_dir) / "nox.db"
    if not path.is_file():
        return False
    try:
        database = Database(path)
    except (OSError, sqlite3.Error):
        return False
    try:
        return SqlitePinAttemptStore(database.connection, lock=database.lock).pin_recorded()
    except sqlite3.Error:
        return False
    finally:
        database.close()


def _remove(config: NoxConfig, store: SecretStore, text: dict[str, str]) -> None:
    def record(audit: SqliteAuditLog, result: str) -> None:
        audit.append(
            actor="owner-terminal",
            tool="security",
            action="pin.reset",
            target="pin",
            decision="allow",
            result=result,
        )

    try:
        database = Database(Path(config.paths.database_dir) / "nox.db")
    except (OSError, sqlite3.Error) as exc:
        raise PinResetError(text["unrecorded"].format(error=type(exc).__name__)) from exc
    try:
        try:
            audit = SqliteAuditLog(database.connection, lock=database.lock)
            record(audit, "ok")  # before the PIN goes: without the entry there is no reset
        except sqlite3.Error as exc:
            raise PinResetError(text["unrecorded"].format(error=type(exc).__name__)) from exc
        try:
            save_switched_off()  # before the PIN goes: what needs one must not stay on
        except (OSError, UserConfigError) as exc:
            record(audit, "failed")
            raise PinResetError(text["config"].format(error=type(exc).__name__)) from exc
        try:
            store.delete(PIN_SECRET_NAME)
        except SecretStoreError as exc:
            record(audit, "failed")
            raise PinResetError(text["store"].format(error=exc)) from exc
        attempts = SqlitePinAttemptStore(database.connection, lock=database.lock)
        attempts.clear()  # a lockout too
        attempts.forget_devices()
        attempts.record_pin(False)
    finally:
        database.close()
