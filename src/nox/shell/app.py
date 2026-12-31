"""Shell composition root (the component model: `nox.shell.app` wires everything).

Flow: read runtime files -> create IPC bridge (role shell) -> pet window + tray + hotkeys -> ping
loop decides `connected` -> events update ShellModel -> tray/pet refresh. Every user action is a
typed request; when the core is offline the kill switch goes to the supervisor control port. "Quit"
always goes through the supervisor (`sup.stop`), not just a local exit: the supervisor stops the
core gracefully, then the shell process, then itself.
"""

from __future__ import annotations

import os
import webbrowser
from collections.abc import Callable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication, QMessageBox

from nox.core.state import PrivacyMode, SystemLevel
from nox.ipc.tokens import role_token
from nox.shell.control_banner import ControlBanner
from nox.shell.dialogs import PermissionDialog, stop_failure_box, stop_failure_text
from nox.shell.hotkeys import GlobalHotkeys, HotkeyTracker
from nox.shell.ipc_bridge import BridgeFactory, BridgeUnavailableError, IpcBridge, create_bridge
from nox.shell.logic import (
    WORKER_DOWN,
    HotkeyAction,
    ShellModel,
    dashboard_url,
    hotkey_map,
    kill_path,
    pet_url,
    stop_complete,
    toggle_privacy,
    voice_problem,
    voice_problem_text,
    ws_url,
)
from nox.shell.logutil import get_logger
from nox.shell.pet_quiet import (
    Observed,
    QuietSettings,
    decide,
    frames_message,
    observe,
    watched_games,
)
from nox.shell.pet_window import PetWindow
from nox.shell.runtime import (
    IpcEndpoints,
    ShellState,
    load_config,
    load_shell_state,
    read_ipc_endpoints,
    read_session_token,
    read_supervisor_token,
    resolve_runtime_dir,
    save_shell_state,
)
from nox.shell.supervisor_client import (
    SupervisorUnavailableError,
    kill_confirmed,
    send_supervisor_kill,
    send_supervisor_resume,
    send_supervisor_stop,
)
from nox.shell.tray import TrayController
from nox.supervisor.messages import ENV_SAFE_MODE

log = get_logger(__name__)

SUBSCRIPTIONS = [
    "security.*",
    "privacy.*",
    "system.*",
    "voice.*",
    "state.changed",
    #: Every health round: the shell says out loud when Nox can neither speak nor hear.
    "health.report",
    #: Nox controls mouse and keyboard on a paired PC: "allow" then needs the PIN (the dialog
    #: shows the field only then).
    "desktop.computer_use",
    #: `config.set pet.variant` publishes this; the shell reloads the pet page with the new
    # variant so the setting takes effect without restarting Nox.
    "settings.changed",
    #: Safety notices go to the tray as well: a panic hides the pet, and the dashboard may be shut.
    "proactive.notification",
]
#: The answer to `node.computer.status`, fed through the event path (`_on_status`).
NODE_STATUS = "node.computer.status"
#: The same question about this PC, asked of the desktop tools.
OWN_STATUS = "desktop.computer.status"
#: Answers from the bridge thread, handed to the main thread under these names.
SYSTEM_LEVEL = "shell.system_level"
RESUME_REFUSED = "shell.resume_refused"
PING_INTERVAL_MS = 5000
RECONNECT_INTERVAL_MS = 3000
PING_FAILURES_BEFORE_RECONNECT = 2
PING_TIMEOUT_S = 3.0
CLIENT_ID = "shell:main"
#: How often the shell looks for a game or a full-screen program (it reads the process list).
QUIET_POLL_INTERVAL_MS = 3000
#: `settings.changed` paths that change how the pet behaves around games or where it sits.
QUIET_SETTING_PATHS = frozenset(
    {"pet.hide_in_fullscreen", "pet.fps_target", "pet.fps_in_game", "pet.default_monitor"}
)

PermissionHandler = Callable[[dict[str, Any]], dict[str, Any] | None]
#: Looks at the machine for the watched games and returns what it saw (`pet_quiet.observe`).
Observer = Callable[[Iterable[str]], Observed]
SupervisorKill = Callable[[str, int, str], dict[str, Any]]
SupervisorStop = Callable[[str, int, str], dict[str, Any]]


class _Signals(QObject):
    event_received = Signal(object)  # envelope dict, emitted from the bridge thread
    hotkey = Signal(object, bool)  # (HotkeyAction, pressed), emitted from pynput thread
    ping = Signal(bool)
    kill_unanswered = Signal()  # the core did not take a stop, from the bridge thread
    kill_incomplete = Signal()  # the core could not stop everything, from the bridge thread
    reconnected = Signal()  # the client came back on its own, emitted from the bridge thread
    observed = Signal(object)  # an `Observed`, emitted from the observer thread


class ShellApp:
    """Runs inside an existing QApplication. Construct, `start`, then run the Qt loop."""

    def __init__(
        self,
        *,
        runtime_dir: Path | None = None,
        config: dict[str, Any] | None = None,
        bridge_factory: BridgeFactory = create_bridge,
        permission_handler: PermissionHandler | None = None,
        supervisor_kill: SupervisorKill | None = None,
        supervisor_stop: SupervisorStop | None = None,
        supervisor_resume: SupervisorKill | None = None,
        open_url: Callable[[str], object] = webbrowser.open,
        enable_hotkeys: bool = True,
        create_pet_window: bool = True,
        observer: Observer = observe,
        watch_games: bool = True,
        pet_window_factory: Callable[..., PetWindow] = PetWindow,
    ) -> None:
        self.runtime_dir = runtime_dir or resolve_runtime_dir()
        # Re-read on `settings.changed` only when we own the file (tests inject a dict instead).
        self._config_from_disk = config is None
        self.config = config if config is not None else load_config()
        self.language = str(self.config.get("identity", {}).get("ui_language", "de"))
        self.model = ShellModel()
        self.state: ShellState = load_shell_state(self.runtime_dir)
        self.model.pet_visible = self.state.visible
        self.model.click_through = self.state.click_through

        self.token: str | None = read_session_token(self.runtime_dir)
        self.endpoints: IpcEndpoints | None = read_ipc_endpoints(self.runtime_dir)
        self.bridge: IpcBridge | None = None
        self._bridge_factory = bridge_factory
        self._permission_handler = permission_handler or self._native_permission_dialog
        self._supervisor_kill = supervisor_kill or self._default_supervisor_kill
        self._supervisor_stop = supervisor_stop or self._default_supervisor_stop
        self._supervisor_resume = supervisor_resume or send_supervisor_resume
        self._open_url = open_url
        self.calls: list[tuple[str, dict[str, Any]]] = []  # last requests (debug/tests)
        #: The permission dialogs on screen, by the id of their question.
        self._open_dialogs: dict[str, PermissionDialog] = {}

        self._signals = _Signals()
        self._signals.event_received.connect(self._on_event_main)
        self._signals.reconnected.connect(self._ask_again)
        self._signals.hotkey.connect(self._on_hotkey_main)
        self._signals.ping.connect(self._on_ping_result)
        self._signals.kill_unanswered.connect(self._kill_via_supervisor)
        self._signals.kill_incomplete.connect(partial(self._stop_failed, "unfinished"))
        #: The warning about a stop that did not work, while the person has not closed it.
        self.stop_failure_box: QMessageBox | None = None
        self._signals.observed.connect(self._on_observed)
        # The pet steps aside and slows down around games (`pet_quiet`). `_quiet_hidden` is only
        # the automatic part: the user's own show/hide choice stays in `model.pet_visible`.
        self._observer = observer
        self._watch_games = watch_games
        self._quiet_hidden = False
        self._observing = False
        self._observer_pool: ThreadPoolExecutor | None = None

        self.tray = TrayController(
            on_toggle_pet=self.toggle_pet,
            on_privacy=self.set_privacy,
            on_mute=self.toggle_mute,
            on_dashboard=self.open_dashboard,
            on_kill=self._kill_from_tray,
            on_quit=self.quit,
            on_click_through=self.set_click_through,
            on_obs_overlay=self.setup_obs_overlay,
            on_resume=self.resume_after_stop,
            on_size=self.set_pet_size if create_pet_window else None,
            language=self.language,
        )
        self.tray.show_size(self.state.size)
        # On screen while Nox uses mouse and keyboard, whatever the pet does.
        self.control_banner: ControlBanner | None = None
        #: The session token of the core that reported those sessions.
        self._control_token: str | None = None
        self.pet: PetWindow | None = None
        if create_pet_window:
            self.pet = pet_window_factory(
                self.state,
                on_moved=self._on_pet_moved,
                default_monitor=self._default_monitor(),
                on_menu=self.tray.size_menu.popup,
            )
            settings = self._quiet_settings()
            self.pet.set_frames(frames_message(settings, decide(settings, Observed())))

        self._hotkeys: GlobalHotkeys | None = None
        if enable_hotkeys:
            tracker = HotkeyTracker(hotkey_map(self.config))
            self._hotkeys = GlobalHotkeys(tracker, self._on_hotkey_thread)

        self._ping_timer = QTimer()
        self._ping_timer.setInterval(PING_INTERVAL_MS)
        self._ping_timer.timeout.connect(self._ping)
        # The supervisor restarts the core with a fresh session token; the shell must follow
        # (re-read the runtime files, rebuild the bridge, reload the pet page) instead of
        # staying offline for the rest of the session (2026-09-15).
        self._reconnect_timer = QTimer()
        self._reconnect_timer.setInterval(RECONNECT_INTERVAL_MS)
        self._reconnect_timer.timeout.connect(self._retry_bridge)
        self._ping_failures = 0
        self._worker_down_reports = 0
        self._pet_page_stale = True
        self._pet_page_token: str | None = None
        self._quiet_timer = QTimer()
        self._quiet_timer.setInterval(QUIET_POLL_INTERVAL_MS)
        self._quiet_timer.timeout.connect(self._poll_quiet)

    # -- lifecycle -------------------------------------------------------------------------------

    def start(self) -> None:
        self.tray.show()
        # The supervisor relaunches the shell like this after it had to terminate the core.
        if os.environ.get(ENV_SAFE_MODE) == "1":
            self._on_system_level(SystemLevel.SAFE_MODE.value)
        if self.pet is not None:
            self._load_pet_page()
        self._connect_bridge()
        if self.pet is not None:
            self._sync_pet_visibility()
            if self._watch_games:
                self._quiet_timer.start()
                self._poll_quiet()
            if self.model.click_through:
                self.model.click_through = self.pet.set_click_through(True)
        if self._hotkeys is not None and not self._hotkeys.start():
            self.tray.notify("Nox", "Hotkeys unavailable (pynput missing)")
        self._ping_timer.start()
        self._ping()
        self.tray.refresh(self.model)
        log.info("shell.started", runtime_dir=str(self.runtime_dir), connected=self.model.connected)

    def quit(self) -> None:
        """: ask the supervisor to stop core, shell and itself before this process exits."""
        self._request_supervisor_stop()
        self._ping_timer.stop()
        self._reconnect_timer.stop()
        self._quiet_timer.stop()
        if self._observer_pool is not None:
            self._observer_pool.shutdown(wait=False, cancel_futures=True)
        if self._hotkeys is not None:
            self._hotkeys.stop()
        if self.bridge is not None:
            try:
                self.bridge.stop()
            except Exception:
                log.exception("shell.bridge_stop_failed")
        self._persist_state()
        if self.control_banner is not None:
            self.control_banner.hide()
        if self.stop_failure_box is not None:
            self.stop_failure_box.hide()
        self.tray.hide()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _connect_bridge(self) -> None:
        # Re-read on every attempt: the core rewrites session.token and ipc.json at each boot.
        self.token = read_session_token(self.runtime_dir)
        self.endpoints = read_ipc_endpoints(self.runtime_dir)
        if self.token is None or self.endpoints is None:
            log.warning("shell.core_unreachable", reason="session.token or ipc.json missing")
            self._schedule_reconnect()
            return
        try:
            bridge = self._bridge_factory(
                ws_url(self.endpoints.ws_port, self.endpoints.host), self.token, "shell", CLIENT_ID
            )
            bridge.on_event(self._on_event_thread)
            bridge.on_reconnect(self._signals.reconnected.emit)
            bridge.start()
        except BridgeUnavailableError as exc:
            log.warning("shell.bridge_unavailable", reason=str(exc))
            return  # the client module itself is missing: retrying cannot help
        except Exception as exc:  # noqa: BLE001 - core down or still booting: retry, no traceback
            log.warning("shell.bridge_start_failed", error=str(exc))
            self._schedule_reconnect()
            return
        self.bridge = bridge
        if self._control_token not in (None, self.token):
            # A restarted core holds no session: whatever still runs is reported anew.
            self.model.own_control = False
            self.model.node_control = []
            self._sync_control_banner()
            self.tray.refresh(self.model)
        self._control_token = self.token
        self._ping_failures = 0
        self._reconnect_timer.stop()
        self._subscribe()
        # Shell and core start together: the page may have been loaded with the previous
        # run's token (the pet's own socket is then denied: `ipc_auth_denied role=pet`).
        if self.pet is not None and (self._pet_page_stale or self._pet_page_token != self.token):
            self._load_pet_page()

    def _schedule_reconnect(self) -> None:
        if not self._reconnect_timer.isActive():
            self._reconnect_timer.start()

    def _retry_bridge(self) -> None:
        if self.bridge is None:
            self._connect_bridge()

    def _drop_bridge(self) -> None:
        """The core stopped answering pings: discard the bridge (its token is stale after a core
        restart) and let `_retry_bridge` build a new one from the fresh runtime files."""
        bridge, self.bridge = self.bridge, None
        self._pet_page_stale = True
        if bridge is not None:
            try:
                bridge.stop()
            except Exception as exc:  # noqa: BLE001
                log.warning("shell.bridge_stop_failed", error=str(exc))
        log.warning("shell.bridge_dropped", ping_failures=self._ping_failures)
        self._schedule_reconnect()

    def _subscribe(self) -> None:
        self._request("ipc.subscribe", {"patterns": SUBSCRIPTIONS})
        self._ask_again()

    def _ask_again(self) -> None:
        """What was announced while nobody listened: the running sessions and a stop."""
        self._ask_who_is_controlled()
        # A core that started stopped announced it before anybody listened.
        level = self._request("state.get", {"path": "system.level"})
        if level is not None:
            level.add_done_callback(self._on_level_answer)

    def _on_level_answer(self, fut: Future[Any]) -> None:
        """Bridge thread, like `_on_status`."""
        if fut.exception() is None and isinstance(fut.result(), dict):
            self._signals.event_received.emit({"name": SYSTEM_LEVEL, "payload": fut.result()})

    def _on_system_level(self, level: object) -> None:
        if level not in {known.value for known in SystemLevel}:
            return
        newly = level == SystemLevel.SAFE_MODE.value != self.model.system_level.value
        self.model.apply_event("state.changed", {"path": "system.level", "new": level})
        self.tray.refresh(self.model)
        if newly:
            self._notify_stopped()

    def _notify_stopped(self) -> None:
        stopped = (
            "Gestoppt – Nox tut nichts mehr. Zum Aufheben: Rechtsklick auf sein Symbol, "
            "„Fortsetzen“."
            if self.language.startswith("de")
            else "Stopped – Nox does nothing. To lift it: right-click its icon, Resume."
        )
        self.tray.notify("Nox", stopped, critical=True)

    def _ask_who_is_controlled(self) -> None:
        """Which PCs Nox controls right now; later changes arrive as events."""
        for status in (NODE_STATUS, OWN_STATUS):
            fut = self._request(status, {})
            if fut is not None:
                fut.add_done_callback(partial(self._on_status, status))

    def _on_status(self, name: str, fut: Future[Any]) -> None:
        """Bridge thread: hand the answer to the main thread like an event."""
        if fut.exception() is not None:
            return
        result = fut.result()
        if isinstance(result, dict):
            self._signals.event_received.emit({"name": name, "payload": result})

    def _load_pet_page(self) -> None:
        assert self.pet is not None
        if self.token is not None and self.endpoints is not None:
            variant = self._pet_variant()
            token = role_token(self.token, "pet")  # never the shell's own
            self.pet.load(
                pet_url(self.endpoints.http_port, token, self.endpoints.host, variant=variant)
            )
            self._pet_page_stale = False
            self._pet_page_token = self.token
        else:
            self.pet.show_offline_page()

    # -- connectivity ----------------------------------------------------------------------------

    def _ping(self) -> None:
        if self.bridge is None:
            self._set_connected(False)
            return
        try:
            fut = self.bridge.call("ipc.ping", {})
        except Exception:
            log.exception("shell.ping_failed")
            self._set_connected(False)
            return
        fut.add_done_callback(self._ping_done)

    def _ping_done(self, fut: Future[Any]) -> None:
        ok = fut.exception(timeout=0) is None if fut.done() else False
        self._signals.ping.emit(ok)

    def _on_ping_result(self, ok: bool) -> None:
        if ok:
            self._ping_failures = 0
        else:
            self._ping_failures += 1
            if self.bridge is not None and self._ping_failures >= PING_FAILURES_BEFORE_RECONNECT:
                self._drop_bridge()
        self._set_connected(ok)

    def _set_connected(self, connected: bool) -> None:
        if self.model.set_connected(connected):
            log.info("shell.connection_changed", connected=connected)
            if connected:
                self._subscribe()
                self._open_dashboard_on_first_start()
            self.tray.refresh(self.model)

    # -- events ----------------------------------------------------------------------------------

    def _on_event_thread(self, envelope: dict[str, Any]) -> None:
        self._signals.event_received.emit(envelope)

    def _on_event_main(self, envelope: object) -> None:
        if not isinstance(envelope, dict):
            return
        self.handle_event(envelope)

    def handle_event(self, envelope: dict[str, Any]) -> None:
        """Main-thread event dispatch (public so tests can drive it directly)."""
        name = str(envelope.get("name", ""))
        payload = envelope.get("payload") or {}
        if not isinstance(payload, dict):
            return
        if name == SYSTEM_LEVEL:
            self._on_system_level(payload.get("value"))
            return
        if name == RESUME_REFUSED:
            self._on_resume_refused()
            return
        if name == "security.permission_requested":
            self._handle_permission(payload)
            return
        if name == "security.permission_decided":
            # Answered in the dashboard, on a phone or by the timeout: nothing left to ask.
            dialog = self._open_dialogs.get(str(payload.get("request_id", "")))
            if dialog is not None:
                dialog.dismiss()
        if name == "settings.changed":
            self._apply_settings_changed(payload)
        if name == "health.report":
            self._watch_voice(payload)
        if name == "proactive.notification" and payload.get("priority") == "security":
            self.tray.notify("Nox", str(payload.get("text", "")), critical=True)
        changed = self.model.apply_event(name, payload)
        if changed:
            self.tray.refresh(self.model)
        if changed & {"own_control", "node_control"}:
            self._sync_control_banner()
        if name == "security.kill_switch":
            self._notify_stopped()

    def _sync_control_banner(self) -> None:
        if self.control_banner is None:
            if not self.model.controlling:
                return
            self.control_banner = ControlBanner(
                on_stop=self._kill_from_banner, language=self.language
            )
        self.control_banner.set_control(
            here=self.model.own_control, node=bool(self.model.node_control)
        )

    def _apply_settings_changed(self, payload: dict[str, Any]) -> None:
        """: apply a changed `pet.variant` by reloading the pet page with the new variant.

        `settings.changed` carries paths only, never values (Event Model), so the value is re-read
        from the configuration. The pet page subscribes to the same event and swaps the variant in
        place when it can read the new value from the core; this reload is the fallback that works
        regardless, and is also what applies a variant change while the page is showing the offline
        placeholder.
        """
        paths = payload.get("paths")
        if not isinstance(paths, list):
            return
        variant_changed = "pet.variant" in paths
        quiet_changed = any(p in QUIET_SETTING_PATHS for p in paths if isinstance(p, str))
        if not (variant_changed or quiet_changed):
            return
        if self._config_from_disk:
            self.config = load_config()
        if self.pet is None:
            return
        if quiet_changed:
            self.pet.set_default_monitor(self._default_monitor())
            self._poll_quiet()  # applies the new settings to what is on screen right now
        if variant_changed:
            log.info("shell.pet_variant_changed", variant=self._pet_variant())
            self._load_pet_page()

    def _pet_variant(self) -> str:
        pet = self.config.get("pet")
        return str(pet.get("variant", "neutral")) if isinstance(pet, dict) else "neutral"

    def _default_monitor(self) -> str:
        pet = self.config.get("pet")
        configured = pet.get("default_monitor", "left") if isinstance(pet, dict) else "left"
        return str(configured)

    def _quiet_settings(self) -> QuietSettings:
        return QuietSettings.from_config(self.config)

    # -- quiet around games ----------------------------------------------------------------------

    def _poll_quiet(self) -> None:
        """Look at the machine on a worker thread (the process list is slow) and apply the result
        on the main thread. A look still under way is not started twice."""
        if self.pet is None or self._observing:
            return
        self._observing = True
        if self._observer_pool is None:
            self._observer_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pet-quiet")
        watched = watched_games(self.config)
        self._observer_pool.submit(self._observe_once, watched)

    def _observe_once(self, watched: Iterable[str]) -> None:
        try:
            observed = self._observer(watched)
        except Exception:  # noqa: BLE001 - the pet must stay as it is rather than lose its thread
            log.exception("shell.observe_failed")
            observed = None
        self._signals.observed.emit(observed)

    def _on_observed(self, observed: object) -> None:
        self._observing = False
        if isinstance(observed, Observed):
            self.apply_observation(observed)

    def apply_observation(self, observed: Observed) -> None:
        """Hide or show the pet and set its frame budget for what was seen (public for tests)."""
        if self.pet is None:
            return
        settings = self._quiet_settings()
        presence = decide(settings, observed)
        self.pet.set_frames(frames_message(settings, presence))
        if presence.hidden != self._quiet_hidden:
            self._quiet_hidden = presence.hidden
            log.info("shell.pet_quiet_changed", hidden=presence.hidden)
            self._sync_pet_visibility()

    def _sync_pet_visibility(self) -> None:
        """The pet shows when the user wants it and nothing full-screen is in the way."""
        if self.pet is not None:
            self.pet.setVisible(self.model.pet_visible and not self._quiet_hidden)

    def _handle_permission(self, payload: dict[str, Any]) -> None:
        """Every question the core asks is put to the person. "Allow for later" is a grant of the
        core, bound to what it was given for; the shell never answers from a memory of its own."""
        reply = self._permission_handler(payload)
        if reply is not None:
            self._request("security.permission.reply", reply)

    def _native_permission_dialog(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        try:
            dialog = PermissionDialog(
                payload, language=self.language, node_control=bool(self.model.node_control)
            )
            key = str(payload.get("request_id") or payload.get("grant_id") or "")
            self._open_dialogs[key] = dialog
            try:
                return dialog.run()  # modal, but events keep arriving
            finally:
                self._open_dialogs.pop(key, None)
        except ValueError:
            log.warning("shell.permission_request_invalid")
            return None

    # -- actions ---------------------------------------------------------------------------------

    def set_privacy(self, mode: PrivacyMode) -> None:
        self._request(
            "privacy.set",
            {"mode": mode.value},
            failure_text="Privatsphäre-Modus nicht bestätigt",
        )

    def toggle_mute(self) -> None:
        self._request(
            "voice.mute",
            {"muted": not self.model.muted},
            failure_text="Mikrofon nicht umgeschaltet",
        )

    def setup_obs_overlay(self) -> None:
        """Tray: create/update the OBS browser source. The core asks for confirmation through the
        same permission dialog as any other change to OBS."""
        self._request(
            "stream.overlay.setup",
            {},
            failure_text=(
                "OBS-Overlay nicht eingerichtet"
                if self.language.startswith("de")
                else "OBS overlay not set up"
            ),
        )

    def ptt(self, pressed: bool) -> None:
        self._request("voice.ptt", {"pressed": pressed})

    def toggle_pet(self) -> None:
        self.model.pet_visible = not self.model.pet_visible
        self._sync_pet_visibility()
        self.state.visible = self.model.pet_visible
        self._persist_state()

    def set_click_through(self, enabled: bool) -> None:
        if self.pet is not None:
            enabled = self.pet.set_click_through(enabled)
        self.model.click_through = enabled
        self.state.click_through = enabled
        self._persist_state()
        self.tray.refresh(self.model)

    def set_pet_size(self, name: str) -> None:
        if self.pet is not None:
            self.pet.set_size(name)
        self.state.size = name
        self._persist_state()
        self.tray.show_size(name)

    def open_dashboard(self) -> bool:
        """Open the dashboard in the browser; False when that did not work, and it is said."""
        de = self.language.startswith("de")
        if self.token is None or self.endpoints is None:
            self.tray.notify(
                "Nox",
                "Nox startet noch. Versuche es gleich noch einmal."
                if de
                else "Nox is still starting. Try again in a moment.",
            )
            return False
        token = role_token(self.token, "dashboard")  # a browser never gets the shell's own
        url = dashboard_url(self.endpoints.http_port, token, self.endpoints.host)
        try:
            opened = self._open_url(url) is not False  # `webbrowser.open` answers False
        except Exception:  # noqa: BLE001 - whatever the browser does, the shell stays
            log.exception("shell.dashboard_open_failed")
            opened = False
        if not opened:
            self.tray.notify(
                "Nox",
                "Dein Browser ließ sich nicht öffnen. Klicke mit rechts auf das Nox-Symbol und "
                "wähle „Dashboard öffnen“."
                if de
                else "Your browser could not be opened. Right-click the Nox icon and choose "
                "“Open dashboard”.",
            )
        return opened

    def _open_dashboard_on_first_start(self) -> None:
        """Once per installation: a first start that shows nothing but a tray icon leaves the
        user without the guided steps, and without a way to find them. Done only once the browser
        really opened; until then the next connection or start tries again."""
        if not self.state.first_start_pending or self.token is None or self.endpoints is None:
            return
        if self.open_dashboard():
            self.state.first_start_pending = False
            self._persist_state()

    def _watch_voice(self, payload: dict[str, Any]) -> None:
        """Notify once when Nox cannot speak or hear; the tray tooltip keeps saying it."""
        components = payload.get("components")
        voice = components.get("voice") if isinstance(components, dict) else None
        if not isinstance(voice, dict):
            return
        reason = str(voice.get("reason", ""))
        # A worker that is not running can be a moment during startup: only the second report in
        # a row counts.
        self._worker_down_reports = self._worker_down_reports + 1 if reason == WORKER_DOWN else 0
        if reason == WORKER_DOWN and self._worker_down_reports < 2:
            return
        problem = voice_problem(reason)
        if problem == self.model.voice_problem:
            return
        self.model.voice_problem = problem
        if problem:
            self.tray.notify("Nox", voice_problem_text(problem, self.language))
        self.tray.refresh(self.model)

    def kill_switch(self, origin: str) -> str:
        """Kill via core when connected, else via supervisor. Returns the path used.

        A core that looks connected and does not answer is stopped by the supervisor."""
        path = kill_path(self.model)
        if path == "core":
            de = self.language.startswith("de")
            fut = self._request(
                "security.kill",
                {"reason": "user", "origin": origin},
                failure_text="Stopp nicht ausgelöst" if de else "Stop not sent",
            )
            if fut is None:
                return self._kill_via_supervisor()
            fut.add_done_callback(self._after_core_kill)
            return path
        return self._kill_via_supervisor()

    def _after_core_kill(self, fut: Future[Any]) -> None:
        """Bridge thread, like `_on_status`."""
        if fut.cancelled() or fut.exception() is not None:
            self._signals.kill_unanswered.emit()
        elif not stop_complete(fut.result()):
            log.error("shell.kill_incomplete")
            self._signals.kill_incomplete.emit()

    def _stop_failed(self, cause: str) -> None:
        """Say it in the tray and in a warning that stays until it is closed."""
        text = stop_failure_text(cause, self.language)
        self.tray.notify("Nox", text, critical=True)
        if self.stop_failure_box is None:
            self.stop_failure_box = stop_failure_box(text)
        self.stop_failure_box.setText(text)
        self.stop_failure_box.show()

    def _kill_via_supervisor(self) -> str:
        sup_token = read_supervisor_token(self.runtime_dir)
        host = self.endpoints.host if self.endpoints else "127.0.0.1"
        port = (
            self.endpoints.supervisor_port
            if self.endpoints
            else IpcEndpoints.model_fields["supervisor_port"].default
        )
        if sup_token is None:
            log.error("shell.kill_no_supervisor_token")
            self._stop_failed("no_token")
            return "failed"
        try:
            reply = self._supervisor_kill(host, port, sup_token)
        except SupervisorUnavailableError as exc:
            log.error("shell.kill_supervisor_unreachable", reason=str(exc))
            self._stop_failed("unreachable")
            return "failed"
        if not kill_confirmed(reply):
            log.error("shell.kill_not_confirmed")
            self._stop_failed("refused")
            return "failed"
        # The core that held this PC's session is stopped and sends no notice about it.
        self.model.own_control = False
        self._sync_control_banner()
        self.tray.refresh(self.model)
        if self.stop_failure_box is not None:
            self.stop_failure_box.hide()
        self._notify_stopped()
        return "supervisor"

    def _kill_from_tray(self) -> None:
        self.kill_switch("tray")

    def resume_after_stop(self) -> None:
        """The tray's "Resume": the core releases the stop. Without a core, the supervisor starts
        one first - still stopped."""
        de = self.language.startswith("de")
        if not (self.model.connected and self.bridge is not None):
            self._resume_via_supervisor()
            return
        failure = "Fortsetzen nicht möglich" if de else "Resume failed"
        fut = self._request("security.resume", {}, failure_text=failure)
        if fut is not None:
            fut.add_done_callback(self._on_resume_answer)

    def _on_resume_answer(self, fut: Future[Any]) -> None:
        """Bridge thread, like `_on_status`."""
        if fut.exception() is None and isinstance(fut.result(), dict):
            if fut.result().get("ok") is False:
                self._signals.event_received.emit({"name": RESUME_REFUSED, "payload": {}})

    def _on_resume_refused(self) -> None:
        """A security stop or a panic: the PIN is typed into the dashboard, not into the tray."""
        self.tray.notify(
            "Nox",
            "Dafür braucht es die PIN: im Dashboard „Fortsetzen“."
            if self.language.startswith("de")
            else "This needs the PIN: press Resume in the dashboard.",
        )
        self.open_dashboard()

    def _resume_via_supervisor(self) -> None:
        de = self.language.startswith("de")
        token = read_supervisor_token(self.runtime_dir)
        host = self.endpoints.host if self.endpoints else "127.0.0.1"
        port = (
            self.endpoints.supervisor_port
            if self.endpoints
            else IpcEndpoints.model_fields["supervisor_port"].default
        )
        try:
            if token is None:
                raise SupervisorUnavailableError("no supervisor token")
            reply = self._supervisor_resume(host, port, token)
        except SupervisorUnavailableError as exc:
            log.warning("shell.resume_supervisor_unreachable", reason=str(exc))
            self.tray.notify(
                "Nox",
                "Nox beenden, neu starten, dann noch einmal „Fortsetzen“."
                if de
                else "Quit Nox, start it again, then choose Resume once more.",
            )
            return
        if reply.get("payload", {}).get("ok") is False:
            text = (
                "Der Kern startet gerade. Gleich noch einmal „Fortsetzen“."
                if de
                else "The core is starting. Choose Resume again in a moment."
            )
        else:
            text = (
                "Nox startet neu und ist noch gestoppt. Danach noch einmal „Fortsetzen“."
                if de
                else "Nox is restarting and still stopped. Then choose Resume once more."
            )
        self.tray.notify("Nox", text)

    def _kill_from_banner(self) -> None:
        self.kill_switch("banner")

    def _default_supervisor_kill(self, host: str, port: int, token: str) -> dict[str, Any]:
        return send_supervisor_kill(host, port, token, reason="user", origin="shell")

    def _request_supervisor_stop(self) -> None:
        """: "Quit" always asks the supervisor, whether or not the core is reachable."""
        sup_token = read_supervisor_token(self.runtime_dir)
        if sup_token is None:
            log.warning("shell.quit_no_supervisor_token")
            return
        host = self.endpoints.host if self.endpoints else "127.0.0.1"
        port = (
            self.endpoints.supervisor_port
            if self.endpoints
            else IpcEndpoints.model_fields["supervisor_port"].default
        )
        try:
            self._supervisor_stop(host, port, sup_token)
        except SupervisorUnavailableError as exc:
            log.warning("shell.quit_supervisor_unreachable", reason=str(exc))

    def _default_supervisor_stop(self, host: str, port: int, token: str) -> dict[str, Any]:
        return send_supervisor_stop(host, port, token, reason="user_quit")

    # -- hotkeys ---------------------------------------------------------------------------------

    def _on_hotkey_thread(self, action: HotkeyAction, pressed: bool) -> None:
        self._signals.hotkey.emit(action, pressed)

    def _on_hotkey_main(self, action: object, pressed: bool) -> None:
        if isinstance(action, HotkeyAction):
            self.apply_hotkey(action, pressed)

    def apply_hotkey(self, action: HotkeyAction, pressed: bool) -> None:
        if action == HotkeyAction.PTT:
            self.ptt(pressed)
        elif not pressed:
            return
        elif action == HotkeyAction.MUTE:
            self.toggle_mute()
        elif action == HotkeyAction.PRIVACY:
            self.set_privacy(toggle_privacy(self.model))
        elif action == HotkeyAction.KILL:
            self.kill_switch("hotkey")
        elif action == HotkeyAction.TOGGLE_PET:
            self.toggle_pet()

    # -- helpers ---------------------------------------------------------------------------------

    def _request(
        self, name: str, payload: dict[str, Any], *, failure_text: str = ""
    ) -> Future[Any] | None:
        """Send a request to the core. Returns None when it could not even be sent.

        `failure_text` is what the user is told when the request cannot be sent or comes back as
        an error. A user action that quietly does nothing is the failure mode this exists to
        prevent; background traffic passes no text and stays in the log.
        """
        self.calls.append((name, payload))
        if self.bridge is None:
            log.warning("shell.request_dropped_offline", name=name)
            de = self.language.startswith("de")
            self._notify_failure(failure_text, "Kern nicht erreichbar" if de else "no core")
            return None
        try:
            fut = self.bridge.call(name, payload)
        except Exception:
            log.exception("shell.request_failed", name=name)
            de = self.language.startswith("de")
            detail = "Anfrage nicht möglich" if de else "the request could not be sent"
            self._notify_failure(failure_text, detail)
            return None
        fut.add_done_callback(lambda f: self._on_result(name, f, failure_text))
        return fut

    def _notify_failure(self, failure_text: str, detail: str) -> None:
        if not failure_text:
            return
        self.tray.notify("Nox", f"{failure_text}: {detail}")

    def _on_result(self, name: str, fut: Future[Any], failure_text: str) -> None:
        exc = fut.exception() if fut.done() else None
        if exc is None:
            return
        log.warning("shell.request_error", name=name, error=type(exc).__name__)
        self._notify_failure(failure_text, type(exc).__name__)

    def _on_pet_moved(self, x: int, y: int) -> None:
        self.state.x, self.state.y = x, y
        self._persist_state()

    def _persist_state(self) -> None:
        if self.pet is not None:
            self.state.x, self.state.y = self.pet.x(), self.pet.y()
        try:
            save_shell_state(self.runtime_dir, self.state)
        except OSError:
            log.warning("shell.state_save_failed")


def run(argv: list[str] | None = None, *, runtime_dir: Path | None = None) -> int:
    import os
    import sys

    # /pet_window.py docstring: force Chromium's software compositor when requested. Must be set
    # before QApplication() is constructed, which is why this lives here and not in pet_window.py.
    if os.environ.get("NOX_PET_SOFTWARE_RENDER") == "1":
        flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
        if "--disable-gpu-compositing" not in flags:
            os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = f"{flags} --disable-gpu-compositing".strip()

    existing = QApplication.instance()
    app = existing if isinstance(existing, QApplication) else QApplication(argv or sys.argv)
    app.setQuitOnLastWindowClosed(False)
    shell = ShellApp(runtime_dir=runtime_dir)
    shell.start()
    return int(app.exec())
