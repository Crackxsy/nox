"""`install(core)`: wires the capability catalogue onto a started core.

Returns `None`: there is nothing to shut down. Nothing is cached either - every caller gets a
report built from the state the system is in at that moment, because the honest answer to "what can
you do?" changes with the profile, the mode, the privacy state and which plugins are up.

Two things this module knows that the catalogue cannot:

* which plugin registered which tool, and which plugins are installed but off - `PluginManager`
  already carries both in its status list,
* that a registered tool can be useless for want of a credential. `home.*` exists as soon as the
  plugin runs, and does nothing at all until a token is stored. Without this, the model would read
  `home.light` in its catalogue, promise to dim the lights, and fail in front of the user.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any, Protocol

from nox.ai.tooluse import OfferedTool, Unavailable
from nox.capabilities.catalog import DEFAULT_AGENT, build_report
from nox.capabilities.ipc import register_capability_ipc
from nox.capabilities.model import Capability, CapabilityReport, CapabilityState, GapReason
from nox.capabilities.tools import register_capability_tools
from nox.core.config import NoxConfig
from nox.core.extension import ExtensionRuntime
from nox.core.health_reasons import shown_plugin_id
from nox.core.logging import get_logger
from nox.core.toolloop import ToolLoop
from nox.day.install import CALENDAR_SECRETS
from nox.home.install import ACCESS_TOKEN_SECRET as HOME_TOKEN_SECRET
from nox.ipc.dispatch import RequestRegistry
from nox.memory.capture import note_conversation_words
from nox.plugins.manager import PluginState
from nox.security.model import Decision, Risk
from nox.security.secret_names import SecretStoreError, SecretStoreUnavailableError
from nox.tools.executor import ToolExecutor
from nox.tools.registry import ToolRegistry

log = get_logger(__name__)

__all__ = ["install"]

DEFAULT_MODE = "companion"
_STORE_UNREACHABLE = (
    "the secret store cannot be read right now - unlock the keyring or sign in to the desktop, "
    "then try again; nox doctor names the store"
)
#: A file store that is there and will not be used. No path: paired devices see this line too.
_STORE_REFUSED = (
    "the secrets file is refused or damaged - `nox secrets check {name}` names the reason and "
    "what to do"
)

#: Tool prefix -> (secret name, what to tell the user). The one place where "the tool is there and
#: has no credential" is written down; the secret *name* is imported from the module that owns it,
#: so renaming it there cannot leave a stale copy here.
_SECRET_PREREQUISITES: tuple[tuple[str, tuple[str, ...], str], ...] = (
    (
        "home.",
        (HOME_TOKEN_SECRET,),
        "no Home Assistant token is stored - add it on the Settings page",
    ),
    (
        "calendar.",
        CALENDAR_SECRETS,
        "no calendar is connected - paste a private iCal URL on the Settings page",
    ),
)


class CoreLike(Protocol):
    """The subset of `NoxCore` this module needs (structural, so a test needs no real core)."""

    config: NoxConfig
    state: Any
    security: Any
    registry: RequestRegistry
    tool_registry: ToolRegistry
    tool_executor: ToolExecutor
    orchestrator: Any
    plugins: Any


def _mode(core: CoreLike) -> str:
    """Current assistant mode, defaulting to `companion` so a report is never left modeless."""
    try:
        value = core.state.get("assistant.mode")
    except Exception as exc:  # noqa: BLE001 - never let a mode lookup break a description
        log.warning("capabilities.mode_lookup_failed", error=f"{type(exc).__name__}: {exc}")
        return DEFAULT_MODE
    return str(value) if value else DEFAULT_MODE


def _secret_gap(core: CoreLike, names: tuple[str, ...], missing: str) -> str:
    """Why none of `names` can be used, or "". A store that cannot be read says so: the token may
    well be in it, and entering it again would not help."""
    failed = ""
    for name in names:
        try:
            if core.security.secrets.get(name) is not None:
                return ""
        except Exception as exc:  # noqa: BLE001 - every store raises its own types
            log.warning("capabilities.secret_read_failed", error=type(exc).__name__)
            refused = isinstance(exc, SecretStoreError) and not isinstance(
                exc, SecretStoreUnavailableError
            )
            failed = _STORE_REFUSED.format(name=name) if refused else _STORE_UNREACHABLE
    return failed or missing


def _plugin_status(core: CoreLike) -> list[Any]:
    manager = getattr(core, "plugins", None)
    if manager is None:
        return []
    try:
        return list(manager.status())
    except Exception as exc:  # noqa: BLE001 - a broken manager must not break the catalogue
        log.warning("capabilities.plugin_status_failed", error=f"{type(exc).__name__}: {exc}")
        return []


class CapabilitiesRuntime:
    """Gives other extensions the live report (`nox.skills` asks it which gaps exist)."""

    def __init__(self, report: Callable[[], CapabilityReport]) -> None:
        self.report = report

    def stop(self) -> None:
        return None


def _device_capability(capability: Capability, renamed: Mapping[str, str]) -> Capability:
    """A plugin's tool as a paired device sees it: under the plugin's shown id."""
    plugin_id, _, rest = capability.name.partition(".")
    shown = renamed.get(plugin_id)
    if shown is None or shown == plugin_id:
        return capability
    return capability.model_copy(update={"name": f"{shown}.{rest}"})


def install(core: CoreLike) -> ExtensionRuntime:
    def probe(tool_name: str) -> tuple[CapabilityState, str] | None:
        # Probes of other extensions (`nox.node`: a tool only nodes have is not offered while no
        # node with it is online).
        found = core.tool_registry.availability(tool_name)
        if found is not None:
            return found
        if tool_name.startswith("computer.") and not core.config.desktop.computer_use.enabled:
            # Not offered while off: the answer is the setting, not a dialog that cannot succeed.
            return CapabilityState.UNAVAILABLE, "off; the user can switch it on in the settings"
        for prefix, secrets, detail in _SECRET_PREREQUISITES:
            if tool_name.startswith(prefix) and (gap := _secret_gap(core, secrets, detail)):
                return CapabilityState.UNAVAILABLE, gap
        return None

    def report(*, owner: bool = True) -> CapabilityReport:
        """The live report. `owner=False` is what a paired device sees: a plugin's id only in the
        shape `/health` shows (`shown_plugin_id`) and no plugin's own failure text - those name
        folders and exceptions on the computer Nox runs on."""
        statuses = _plugin_status(core)
        shown = (lambda plugin_id: plugin_id) if owner else shown_plugin_id
        sources = {tool: shown(status.plugin_id) for status in statuses for tool in status.tools}
        #: Enabled but not running is its own answer. The tools are simply absent from the registry
        #: in that state, so without this row the capability would vanish without explanation.
        stalled: Iterable[tuple[str, str]] = [
            (
                f"{shown(status.plugin_id)}.*",
                f"the plugin is enabled but {status.state}"
                + (f": {status.reason}" if owner and status.reason else ""),
            )
            for status in statuses
            if status.enabled and status.state is not PluginState.RUNNING
        ]
        built = build_report(
            tools=core.tool_registry,
            engine=core.security.engine,
            mode=_mode(core),
            privacy_mode=core.security.privacy.mode.value,
            sources=sources,
            probe=probe,
            installed_plugins=[shown(status.plugin_id) for status in statuses],
            enabled_plugins=[shown(status.plugin_id) for status in statuses if status.enabled],
            missing_prerequisites=stalled,
        )
        if owner:
            return built
        renamed = {status.plugin_id: shown(status.plugin_id) for status in statuses}
        return built.model_copy(
            update={"capabilities": [_device_capability(c, renamed) for c in built.capabilities]}
        )

    #: The report the current offer was built from, so the caveats below come from the same
    #: snapshot and the permission preview runs once per turn, not twice.
    latest: list[CapabilityReport] = []

    def offer() -> list[OfferedTool]:
        """The tools the model is told about: what the catalogue says is usable right now.

        Built from the report rather than from the registry, so a tool the active profile denies is
        never mentioned - cheaper than offering it and refusing the call, and more honest. One that
        would ask the user first *is* offered and marked, because hiding it would take the decision
        away from the person the dialog is for.
        """
        described = core.tool_registry.describe()
        schemas = {tool.name: tool.input_schema for tool in described}
        snapshot = report()
        latest[:] = [snapshot]
        return [
            OfferedTool(
                name=capability.name,
                description=capability.description,
                schema=schemas.get(capability.name, {}),
                asks_first=capability.decision is Decision.CONFIRM,
                read_only=capability.risk is Risk.READ
                and not capability.side_effects
                and capability.local,
                private_content=(spec := core.tool_registry.get(capability.name)) is not None
                and spec.private_content,
            )
            for capability in snapshot.capabilities
            if capability.state is CapabilityState.AVAILABLE
            and capability.decision is not Decision.DENY
        ]

    def unavailable() -> list[Unavailable]:
        """What the model must not pretend to do, in as few lines as honesty allows.

        Every line rides along on every tool-enabled turn, so the shape is chosen by what the user
        can do about it: a family that is present but unreachable or forbidden gets its reason;
        a missing credential gets its own line; plugins that are merely switched off share one
        line, and what is not built or never will be is a list of names - the name says enough,
        and the catalogue tool has the details when asked.
        """
        snapshot = latest[0] if latest else report()
        items: list[Unavailable] = []
        families: dict[str, str] = {}
        for capability in snapshot.capabilities:
            if (
                capability.state is CapabilityState.AVAILABLE
                and capability.decision is not Decision.DENY
            ):
                continue
            family = capability.name.split(".", 1)[0] + ".*"
            reason = capability.reason or f"not allowed in the {snapshot.profile!r} profile"
            families.setdefault(family, reason)
        items += [Unavailable(name=name, detail=reason) for name, reason in families.items()]
        items += [
            Unavailable(name=gap.name, detail=gap.detail or gap.what)
            for gap in snapshot.gaps
            if gap.reason is GapReason.PREREQUISITE
        ]
        grouped = (
            (GapReason.DISABLED, "plugins switched off (add to plugins.enabled to use)"),
            (GapReason.MISSING, "not built"),
            (GapReason.FORBIDDEN, "never, by design"),
        )
        for reason, label in grouped:
            names = sorted({gap.name for gap in snapshot.gaps if gap.reason is reason})
            if names:
                items.append(Unavailable(name=label, detail=", ".join(names)))
        return items

    async def call(name: str, arguments: dict[str, Any]) -> Any:
        """Every tool a conversation reaches goes through the same executor as a dashboard click.

        The agent name matches the one the report was built with on purpose: if the offer were made
        for one agent and the call carried out as another, the model would be told it may do things
        that are then refused - which is exactly how the preset runner broke.
        """
        return await core.tool_executor.call(
            agent=DEFAULT_AGENT, name=name, arguments=arguments, mode=_mode(core)
        )

    def learnable() -> bool:
        extensions = getattr(core, "extensions", None) or {}
        skills = extensions.get("skills")
        service = getattr(skills, "service", None)
        return service is not None and service.builder.unavailable() is None

    register_capability_tools(core.tool_registry, report, learnable)
    register_capability_ipc(core.registry, report, device_report=lambda: report(owner=False))

    engine = getattr(core.security, "engine", None)

    def set_tainted(conversation: str, content: str | None) -> None:
        marker = getattr(engine, "mark_tainted", None)
        if marker is not None:
            marker(conversation, content)

    def user_message(conversation: str, text: str) -> None:
        note_conversation_words(conversation, text)
        note = getattr(engine, "note_user_message", None)
        if note is not None:
            note(conversation, text)

    def clear_taint(conversation: str) -> None:
        clear = getattr(engine, "clear_taint", None)
        if clear is not None:
            clear(conversation)

    def note_text(conversation: str) -> None:
        marker = getattr(engine, "mark_note_text", None)
        if marker is not None:
            marker(conversation)

    orchestrator = getattr(core, "orchestrator", None)
    if orchestrator is not None:
        orchestrator.tool_loop = ToolLoop(
            offer=offer,
            call=call,
            unavailable=unavailable,
            taint=set_tainted,
            user_message=user_message,
            clear_taint=clear_taint,
            note_text=note_text,
            heard=note_conversation_words,
        )
    else:
        log.warning("capabilities.no_orchestrator", detail="conversations will have no tools")
    log.info("capabilities.installed")
    return CapabilitiesRuntime(report)
