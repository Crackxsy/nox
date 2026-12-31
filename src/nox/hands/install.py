"""`install(core)`: register the hands tools (shell, web, packages, mic, browser, senses).

The sandbox is built once and shared: the shell tool and, later, self-built skills and foreign MCP
servers all run through the same `Sandbox`, so there is one place where confinement and the egress
policy live. If no sandbox can be built on this machine, the factory returns None and the shell
tool refuses every call - running a command unconfined is never a fallback.

What gets registered depends on configuration, the same way the file tools do: `shell.run` and the
package tools only when the user turned them on, `web.*` whenever the web is allowed, the consent
store whenever the database is present (`mic` only once a recording backend exists), `browser.*`
and the senses (`screen.capture`, `camera.snapshot`, `vision.describe`) unless switched off. The
returned runtime closes the browser on shutdown and lets a test or the benchmark swap the capture
backends (`runtime.senses`). Old pictures are deleted even with the senses switched off: the
browser and paired devices store them too, and earlier runs may have left some.
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
import time
from collections.abc import Iterator, Set
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Protocol, cast

from nox.core.config import NoxConfig
from nox.core.events import HealthStatus
from nox.core.extension import ExtensionRuntime
from nox.core.health import Check
from nox.core.health_reasons import DETAIL_IN_LOG, note_detail
from nox.core.logging import get_logger
from nox.hands.browser import (
    BrowserSession,
    BrowserSettings,
    register_browser_data_tools,
    register_browser_tools,
)
from nox.hands.capture_files import CaptureRetention, trusted_folder
from nox.hands.consent_tools import register_consent_ipc, register_consent_tools
from nox.hands.consents import ConsentRepository
from nox.hands.mic import Indicator, Transcriber, register_mic_tool
from nox.hands.packages import register_package_tools
from nox.hands.senses import ClaudeVision, OllamaVision, Senses, register_sense_tools
from nox.hands.shell import ShellSettings, register_shell_tools
from nox.hands.web import (
    WebSettings,
    guarded_web_client,
    register_web_tools,
    search_backend_client,
)
from nox.paths import nox_home
from nox.sandbox import Sandbox, SandboxUnavailable, leftovers, make_sandbox
from nox.sandbox.netguard import NetGuard, resolve_all
from nox.tools.registry import ToolRegistry
from nox.util.proc import end_process

log = get_logger(__name__)

#: How long a removal or install asked to end may take to do so before Nox stops waiting.
PACKAGE_END_WAIT_S = 10.0

#: How long one look-up of the Home Assistant host is used before it is asked again.
HA_LOOKUP_TTL_S = 10.0

__all__ = ["install"]


class CoreLike(Protocol):
    config: NoxConfig
    tool_registry: ToolRegistry
    security: Any
    db: Any


@dataclass(slots=True)
class HandsRuntime:
    """What `install` leaves running: the browser (closed on stop) and the senses."""

    browser: BrowserSession | None = None
    senses: Senses | None = None
    #: The age limit on stored pictures, where the senses are not there to enforce it.
    retention: CaptureRetention | None = None
    #: Keeps the Home Assistant addresses current, beside the event loop.
    lookups: asyncio.Task[None] | None = None

    async def stop(self) -> None:
        if self.lookups is not None:
            self.lookups.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.lookups
        if self.senses is not None:
            self.senses.close()
        if self.retention is not None:
            self.retention.close()
        if self.browser is not None:
            await self.browser.close()


def _shell_program() -> tuple[str, ...]:
    if sys.platform == "win32":
        return (
            r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
        )
    return ("/bin/bash", "-lc")


def _today() -> date:
    return date.today()


class _HomeAssistantAddresses(Set[str]):
    """Every address the Home Assistant host has had since the start.

    The host may get another address while Nox runs (DHCP, a changed DNS record), so it is looked
    up again once the last answer is older than `HA_LOOKUP_TTL_S`. Earlier addresses stay refused,
    and a failed look-up forgets nothing. On a running event loop `keep_current` does the looking,
    so that nothing there waits for a name server; without it, whoever asks does.
    """

    def __init__(self, host: str, port: int) -> None:
        self._host = host
        self._port = port
        self._seen: set[str] = set()
        self._looked_at: float | None = None
        self._kept = False

    def _look_up(self) -> set[str]:
        with contextlib.suppress(OSError, ValueError):
            return {str(ip) for ip in resolve_all(self._host, self._port)}
        return set()

    async def keep_current(self) -> None:
        self._kept = True
        try:
            while True:
                await asyncio.sleep(HA_LOOKUP_TTL_S)
                self._seen |= await asyncio.to_thread(self._look_up)
        finally:
            self._kept = False

    def _current(self) -> set[str]:
        if not self._kept:
            now = time.monotonic()
            if self._looked_at is None or now - self._looked_at >= HA_LOOKUP_TTL_S:
                self._looked_at = now
                self._seen |= self._look_up()
        return self._seen

    def __contains__(self, address: object) -> bool:
        return address in self._current()

    def __iter__(self) -> Iterator[str]:
        return iter(tuple(self._current()))

    def __len__(self) -> int:
        return len(self._current())


def _net_guard(config: NoxConfig) -> NetGuard:
    ha_host = config.home.host.strip().lower()
    addresses = _HomeAssistantAddresses(ha_host, config.home.port)
    len(addresses)  # looked up at the start, as long as the network is as the user set it up
    # The guard only asks `in` and iterates, so the living set stands where a fixed one would.
    return NetGuard(
        home_assistant_ips=cast("frozenset[str]", addresses),
        blocked_hosts=frozenset({ha_host}),
    )


def _report_weak_sandbox(core: CoreLike) -> None:
    """Say in the log and on the health page that the weaker sandbox was asked for."""
    hands = core.config.hands
    notice = hands.weak_sandbox_notice(_today())
    if not notice:
        return
    log.warning("hands.weak_sandbox", detail=notice)
    health = getattr(core, "health", None)
    if health is None:
        return

    async def probe() -> tuple[HealthStatus, str]:
        detail = hands.weak_sandbox_notice(_today())
        return HealthStatus.LIMITED, note_detail("sandbox", DETAIL_IN_LOG, detail)

    with contextlib.suppress(ValueError):  # installed twice on the same core (tests)
        health.add_check(Check("sandbox", probe))


def _watch_leftovers(core: CoreLike) -> None:
    """Try sandbox work folders that stayed behind again, at start and with every health check."""
    health = getattr(core, "health", None)
    if health is None:
        return

    async def probe() -> tuple[HealthStatus, str]:
        left = await asyncio.to_thread(leftovers.sweep)
        if not left:
            return HealthStatus.AVAILABLE, ""
        detail = f"{left} sandbox work folders could not be removed from the temp folder"
        return HealthStatus.LIMITED, note_detail("sandbox.leftovers", DETAIL_IN_LOG, detail)

    with contextlib.suppress(ValueError):  # installed twice on the same core (tests)
        health.add_check(Check("sandbox.leftovers", probe))


def install(core: CoreLike) -> ExtensionRuntime:
    _watch_leftovers(core)
    config = core.config
    registry = core.tool_registry
    guard = _net_guard(config)

    sandbox_cache: dict[tuple[frozenset[str], bool], Sandbox | None] = {}

    def sandbox_factory() -> Sandbox | None:
        # Built anew when the Home Assistant host has moved or the weak-sandbox date has passed:
        # a sandbox keeps both for as long as it lives.
        addresses = frozenset(guard.home_assistant_ips)
        accept_weak = config.hands.weak_sandbox_accepted(_today())
        key = (addresses, accept_weak)
        if key not in sandbox_cache:
            sandbox_cache.clear()
            try:
                sandbox_cache[key] = make_sandbox(
                    home_assistant_ips=addresses,
                    blocked_hosts=guard.blocked_hosts,
                    prefer_appcontainer=config.hands.windows_appcontainer,
                    accept_weak=accept_weak,
                )
            except SandboxUnavailable as exc:
                log.warning("hands.sandbox_unavailable", error=str(exc))
                sandbox_cache[key] = None
        return sandbox_cache[key]

    register_shell_tools(
        registry,
        sandbox_factory,
        lambda: ShellSettings(
            enabled=config.hands.shell_enabled,
            shell_program=_shell_program(),
            timeout_s=config.hands.shell_timeout_s,
            trusted_dirs=tuple(config.hands.trusted_program_dirs),
        ),
    )

    if config.hands.web_enabled:
        # web.fetch may reach any public page, so it does not go through the allow-list egress
        # guard (that is default-deny); it uses a NetGuard-pinned client that blocks only the LAN
        # and pins the checked IP. The privacy engine still gates web.* to FULL/BALANCED.
        register_web_tools(
            registry,
            guard=guard,
            client_factory=lambda: guarded_web_client(guard, timeout=20.0),
            # The one LAN exception: exactly the origin the user configured as search backend.
            search_client_factory=lambda base: search_backend_client(
                base, guard, home_assistant_port=config.home.port
            ),
            settings=lambda: WebSettings(
                enabled=config.hands.web_enabled,
                searxng_base_url=config.hands.searxng_base_url,
                read_only_hosts=tuple(config.security.read_only_hosts),
            ),
        )

    if config.hands.packages_enabled:
        register_package_tools(registry, _real_package_runner)

    if getattr(core, "db", None) is not None:
        consents = ConsentRepository(core.db)
        _maybe_register_mic(
            registry, consents, getattr(getattr(core, "security", None), "privacy", None)
        )
        register_consent_tools(
            registry, consents, getattr(getattr(core, "security", None), "gate", None)
        )
        ipc = getattr(core, "registry", None)
        if ipc is not None:
            register_consent_ipc(ipc, consents, getattr(core.security, "gate", None))

    runtime = HandsRuntime()
    captures = Path(config.paths.runtime_dir) / "hands" / "captures"
    data = trusted_folder(config.paths)
    if config.hands.browser_enabled:
        runtime.browser = BrowserSession(
            lambda: BrowserSettings(
                enabled=config.hands.browser_enabled,
                profile_dir=str(nox_home() / "browser" / "profile"),
                screenshots_dir=str(captures / "browser"),
                screenshots_within=str(data),
            ),
            guard,
        )
        register_browser_tools(registry, runtime.browser)
        register_browser_data_tools(registry, runtime.browser)
        killswitch = getattr(getattr(core, "security", None), "killswitch", None)
        if killswitch is not None:  # the next page tool starts it again
            killswitch.register_stop_hook("hands.browser", runtime.browser.close)
    privacy = getattr(getattr(core, "security", None), "privacy", None)
    if config.hands.senses_enabled and privacy is not None:
        runtime.senses = _build_senses(core, captures, data, privacy)
        register_sense_tools(registry, runtime.senses)
    else:
        runtime.retention = CaptureRetention(captures, data)
        runtime.retention.start()

    # Without a loop there is nothing to hold up: the addresses are looked up where they are asked.
    with contextlib.suppress(RuntimeError):
        loop = asyncio.get_running_loop()
        addresses = cast(_HomeAssistantAddresses, guard.home_assistant_ips)
        runtime.lookups = loop.create_task(addresses.keep_current(), name="nox-ha-addresses")

    _report_weak_sandbox(core)
    log.info(
        "hands.installed",
        shell=config.hands.shell_enabled,
        web=config.hands.web_enabled,
        packages=config.hands.packages_enabled,
        browser=runtime.browser is not None,
        senses=runtime.senses is not None,
        sandbox=sandbox_factory() is not None,
    )
    return runtime


def _build_senses(core: CoreLike, captures: Path, within: Path, privacy: Any) -> Senses:
    """The senses with their real backends: mss/OpenCV grabbers, Ollama and Claude vision."""
    config = core.config
    ollama_cfg = config.ai.providers.ollama
    egress = getattr(core.security, "egress", None)

    def gpu_allowed() -> bool:
        providers = getattr(core, "ai_providers", None) or []
        if any(getattr(provider, "game_running", False) for provider in providers):
            return False
        state = getattr(getattr(core, "state", None), "state", None)
        mode = getattr(getattr(state, "assistant", None), "mode", None)
        return mode is None or str(getattr(mode, "value", mode)) in ollama_cfg.gpu_allowed_modes

    senses = Senses(captures_root=captures, within=within, privacy=privacy)
    if egress is not None and ollama_cfg.enabled:
        local = OllamaVision(
            lambda: egress.client(timeout=30.0),
            base_url=ollama_cfg.base_url,
            preferred=config.hands.vision_model,
            gpu_allowed=gpu_allowed,
        )
        senses.local_vision = local.describe
        senses.local_model = local.model

    claude = next(
        (p for p in getattr(core, "ai_providers", None) or [] if p.info.id == "claude_code"),
        None,
    )
    if claude is not None:

        def command() -> list[str]:
            return [*claude.executable(), *claude.build_args("")]

        senses.cloud_vision = ClaudeVision(
            command,
            env=claude.environment(),
            refusal=claude.billing_refusal,
            recorder=claude.recorder,
            cost=lambda: claude.cost_kind,
            guard=claude,
            allow_paid=claude.allow_paid_usage,
        ).describe

    bus = getattr(core, "bus", None)
    if bus is not None:

        async def indicator(kind: str, active: bool) -> None:
            from nox.core.events import E, Event

            state = capture_indicator_state(privacy, kind, active)
            await bus.publish(Event(name=E.PRIVACY_CAPTURE_CHANGED, payload=state.model_dump()))

        senses.indicator = indicator
    return senses


async def _real_package_runner(argv: list[str]) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await proc.communicate()
    finally:
        await _end_package_command(proc)
    return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


async def _end_package_command(proc: asyncio.subprocess.Process) -> None:
    """A cancelled install or removal does not carry on. Windows: the whole tree is killed.
    Elsewhere the program is `sudo`: it passes a termination request on to apt-get, while killing
    it would leave apt-get running, so it is only asked to end."""
    if sys.platform == "win32":
        await end_process(proc)
        return
    if proc.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), PACKAGE_END_WAIT_S)
    except TimeoutError:
        # apt-get may be in the middle of unpacking; killing it would damage the package state.
        log.warning("hands.package_command_still_running", pid=proc.pid)


def capture_indicator_state(privacy: Any, kind: str, active: bool) -> Any:
    """The `privacy.capture_changed` state the capture indicator publishes while a hand captures.

    It carries a fresh stamp, so every worker takes it as the newest state. It may therefore show
    `kind` as on only where the privacy state allows it: a kind forced to `True` beyond that would
    open the microphone or screen gates of every worker until the next change."""
    state = privacy.effective_capture()
    # Changes nothing today: the state in force already shows every allowed kind as on. It stays
    # as the one place where the indicator may mark a kind, and only an allowed one.
    if active and kind in ("microphone", "camera", "screen") and privacy.allows_capture(kind):
        state = state.model_copy(update={kind: True})
    return state


def _maybe_register_mic(
    registry: ToolRegistry,
    consents: ConsentRepository,
    privacy: Any = None,
    *,
    transcribe: Transcriber | None = None,
    indicator: Indicator | None = None,
) -> None:
    """Register `mic.record_long` with the consent and privacy gates, once there is something to
    record with: a transcriber and a recording indicator, both supplied by the voice layer. Until
    then the tool is not offered. Without the privacy service it refuses (fail closed)."""
    if transcribe is None or indicator is None:
        return
    allows_capture = None if privacy is None else (lambda: privacy.allows_capture("microphone"))
    register_mic_tool(
        registry,
        consents=consents,
        transcribe=transcribe,
        indicator=indicator,
        allows_capture=allows_capture,
    )
