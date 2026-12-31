"""Routing a tool call to a device: the core itself or one of its nodes.

A routable tool is still *one* tool for the model (the offer budget stays as it is), with an
optional `device` argument: "core" or a node's name. When it is left out, in order:

1. what the user said, resolved by the model into `device`;
2. the per-tool default in `devices.defaults` (`core`, `origin` - the node linked to the browser
   device the request came from - or a device name);
3. exactly one device (the core counts) has the tool -> that one;
4. a READ tool may fall back to the core; a tool with side effects **never guesses**: it answers
   `needs_device` with the candidates, and the model asks.

The device is resolved once, in the call's permission scope, and written into the call: the
permission request names it (`device:<id> <target>`), the audit carries it, a remembered grant
is bound to it - and the handler runs exactly there. If that device went offline in between, the
call fails fast with `device_offline`; nothing is queued and no other device is substituted.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, create_model

from nox.core.logging import get_logger
from nox.node.hub.policy import group_of
from nox.node.hub.registry import RISKS, SESSION_RESULT_KEY, NodeEntry, NodeRegistry, offline_error
from nox.node.wire.offload import off_loop
from nox.node.wire.protocol import CONFIRM_TIMEOUT_S
from nox.security.model import Risk
from nox.security.taint import current_conversation
from nox.tools.registry import CallScope, ToolRegistry, ToolSpec

log = get_logger(__name__)

__all__ = [
    "CORE",
    "CannotShow",
    "DEVICE_KEY",
    "Resolution",
    "core_only_spec",
    "origin_device",
    "resolve",
    "routed_spec",
    "install_routes",
]

CORE = "core"
DEVICE_KEY = "device"
#: Where a refused resolution travels from the scope to the handler, inside the call's payload.
ROUTE_ERROR_KEY = "_route_error"
#: A node call's text check, run in `prepare` off the event loop ("" when it passed).
ROUTE_PRECHECK_KEY = "_route_precheck"
#: Risk and delegation as decided in the permission scope - computed once, so the handler and the
#: node act on exactly what the executor decided on (no second look at changing registry state).
ROUTE_RISK_KEY = "_route_risk"
ROUTE_DELEGATE_KEY = "_route_delegate"
#: How long a node call may take before the core gives up on it.
NODE_CALL_TIMEOUT_S = 30.0
#: The executor's limit for a routed tool: the node call, the device's dialog, and some slack.
ROUTED_TIMEOUT_S = NODE_CALL_TIMEOUT_S + CONFIRM_TIMEOUT_S + 10.0
_CORE_WORDS = frozenset({"core", "dieser core", "this core", "hier", "here"})
_HERE_WORDS = frozenset({"hier", "here"})


#: `around(entry, arguments, call)`: `call(blob=...)` runs the call on the node.
NodeCall = Callable[..., Awaitable[dict[str, Any]]]
NodeAround = Callable[[NodeEntry, dict[str, Any], NodeCall], Awaitable[dict[str, Any]]]


class CannotShow(ValueError):  # noqa: N818 - a refusal, named for what it says
    """A node call cannot be put before anyone: its target would not fit a confirmation in
    full, or the node would refuse it anyway (`error` says which). The call is refused."""

    def __init__(self, message: str, *, error: str = "cannot_show_in_full") -> None:
        super().__init__(message)
        self.error = error


@dataclass(frozen=True)
class Resolution:
    #: "core", a node's device id, or "" when the call cannot run anywhere.
    device: str
    error: dict[str, Any] | None = None


#: The origin of a turn spoken to a node's voice satellite (`voice:node:<id>#...`): that node.
NODE_ORIGIN = "node:"
VOICE_NODE_CHANNEL = "voice:node:"


def origin_device() -> str | None:
    """Where the current turn came from: the paired browser device of a `chat:device:<id>#...`
    conversation (`nox.core.orchestrator.conversation_for`), or - for a question asked at a
    node's voice satellite (`voice:node:<id>#...`) - `node:<id>`, that node itself."""
    conversation = current_conversation()
    for prefix, mark in (("chat:device:", ""), (VOICE_NODE_CHANNEL, NODE_ORIGIN)):
        if conversation.startswith(prefix):
            device = conversation[len(prefix) :].split("#", 1)[0]
            return f"{mark}{device}" if device else None
    return None


def _at_origin(entries: list[NodeEntry], origin: str | None) -> list[NodeEntry]:
    """The node the user is at: the one asked through its voice satellite, or the one linked to
    the browser the request came from."""
    if origin is None:
        return []
    if origin.startswith(NODE_ORIGIN):
        node = origin[len(NODE_ORIGIN) :]
        return [e for e in entries if e.device_id == node]
    return [e for e in entries if e.linked_device_id == origin]


def _matches(entries: list[NodeEntry], wanted: str) -> list[NodeEntry]:
    key = wanted.strip().casefold()
    return [e for e in entries if key in (e.device_id, e.name.casefold(), e.label.casefold())]


def _match(entries: list[NodeEntry], wanted: str) -> NodeEntry | None:
    found = _matches(entries, wanted)
    return found[0] if len(found) == 1 else None


def waits_for(
    requested: str | None,
    *,
    entries: list[NodeEntry],
    core_has: bool,
    default: str | None,
    origin: str | None,
) -> list[str]:
    """The devices a call may have to wait for before it is resolved (`NodeRegistry.settle`):
    those `resolve` could pick, when they have just connected. A call that stays on the core
    waits for none; a call that names a device, or whose default names one, waits only for that
    one; only a call that could land anywhere waits for every device still announcing its tools.
    """
    connecting = {e.device_id for e in entries if e.connecting}
    if not connecting:
        return []

    def only(chosen: list[NodeEntry]) -> list[str]:
        return [e.device_id for e in chosen if e.device_id in connecting]

    wanted = requested.strip() if requested is not None and requested.strip() else None
    if wanted is not None:  # (1) the user's choice decides alone
        word = wanted.casefold()
        if word in _HERE_WORDS and origin is not None:
            linked = _at_origin(entries, origin)
            if len(linked) == 1:
                return only(linked)
        if word in _CORE_WORDS:
            return []
        return only(_matches(entries, wanted))
    if default == CORE and core_has:  # (2) the default, when it decides
        return []
    if default == "origin":
        linked = _at_origin(entries, origin)
        if len(linked) == 1:
            return only(linked)
    elif default and default not in (CORE, "auto"):
        named = _matches(entries, default)
        if len(named) == 1:
            return only(named)
    return sorted(connecting)  # (3)/(4) every device could be the one


def resolve(
    tool: str,
    requested: str | None,
    *,
    entries: list[NodeEntry],
    core_has: bool,
    side_effects: bool,
    default: str | None,
    origin: str | None,
) -> Resolution:
    """Pure: the device for one call. See the module docstring for the order."""
    online = [e for e in entries if e.offers(tool)]
    candidates = (["core"] if core_has else []) + [e.label for e in online]

    def needs(reason: str = "needs_device") -> Resolution:
        return Resolution("", {"error": reason, "tool": tool, "candidates": candidates})

    def at(entry: NodeEntry) -> Resolution:
        if entry.offers(tool):
            return Resolution(entry.device_id)
        if entry.online and entry.listing_failed:
            # Connected, but its tool list did not arrive yet (it is retried): say so.
            return Resolution(
                "",
                {
                    "error": "device_listing",
                    "device": entry.label,
                    "tool": tool,
                    "hint": "das Gerät meldet seine Werkzeuge noch – gleich noch einmal",
                },
            )
        if not entry.online or entry.connecting:
            return Resolution("", offline_error(entry))
        if not entry.compatible:
            return Resolution("", {"error": "update_needed", "device": entry.label})
        if entry.narrowed_out(tool):
            # Switched off in the dashboard, not on the device: it can be switched on there again.
            return Resolution(
                "",
                {
                    "error": "narrowed_on_core",
                    "device": entry.label,
                    "tool": tool,
                    "hint": "im Dashboard ausgeschaltet – dort wieder einschaltbar",
                },
            )
        # Online, but this device does not offer the tool: only the device itself can change that.
        return Resolution(
            "",
            {
                "error": "not_enabled_on_device",
                "device": entry.label,
                "tool": tool,
                "hint": "nur am Gerät freischaltbar: nox-node allow "
                + (group_of(tool) or "<Gruppe>"),
            },
        )

    # (1) the user's (the model's) choice
    if requested is not None and requested.strip():
        word = requested.strip().casefold()
        if word in _HERE_WORDS and origin is not None:
            # "hier" from a browser on a PC with a node means that PC.
            linked = _at_origin(entries, origin)
            if len(linked) == 1:
                return at(linked[0])
        if word in _CORE_WORDS:
            return Resolution(CORE) if core_has else needs("not_on_core")
        found = _matches(entries, requested)
        if len(found) > 1:
            # Two devices answer to that name: never pick one of them.
            return needs("ambiguous_device")
        if not found:
            return needs("unknown_device")
        return at(found[0])
    # (2) the configured default
    if default:
        if default == CORE and core_has:
            return Resolution(CORE)
        if default == "origin":
            # The PC the user is at: its node, online or not - never another one instead.
            linked = _at_origin(entries, origin)
            if len(linked) == 1:
                return at(linked[0])
            if side_effects and candidates:
                # Not linked (or not asked from a browser): where the user is, is unknown.
                return needs()
        elif default not in (CORE, "origin", "auto"):  # `auto`: as if nothing was configured
            entry = _match(entries, default)
            if entry is not None:
                # The configured device, or why not - never quietly another one.
                return at(entry)
    # (3) exactly one device has it
    if len(candidates) == 1:
        return Resolution(CORE) if core_has else Resolution(online[0].device_id)
    if not candidates:
        return needs("no_device")
    # (4) a read may stay here; a side effect is never guessed onto a device
    if not side_effects and core_has:
        return Resolution(CORE)
    return needs()


def _routed_model(base: type[BaseModel] | None, tool: str) -> type[BaseModel]:
    field = (
        str | None,
        Field(
            default=None,
            max_length=64,
            description="Which device: 'core' or a device name from the 'Geräte' line. "
            "Leave it out only when the user did not say.",
        ),
    )
    if base is None:
        return create_model(
            f"Routed_{tool.replace('.', '_')}",
            __config__=ConfigDict(extra="forbid"),
            device=field,
        )
    return create_model(
        f"Routed_{base.__name__}",
        __base__=base,
        device=field,
    )


def _may_delegate(registry: NodeRegistry, device_id: str) -> bool:
    try:
        return bool(registry.may_delegate(device_id))
    except Exception:  # noqa: BLE001 - cannot tell: the core asks itself
        return False


def core_where(registry: NodeRegistry) -> str:
    """This core's computer name for a confirmation while nodes are paired (`device_name`, with
    `device_id: "core"`), so a question about this machine never reads like one about a paired
    PC; "" while no node is paired."""
    try:
        if not registry.known() and not registry.entries():
            return ""
        return str(registry.core_name())[:96]
    except Exception:  # noqa: BLE001 - a name is a courtesy
        return ""


def _max_risk(a: Risk, b: str) -> Risk:
    order = list(RISKS)
    other = Risk(b) if b in order else Risk.HIGH
    return a if order.index(a.value) >= order.index(other.value) else other


def _core_scope(core: ToolSpec, payload: dict[str, Any], device_name: str) -> CallScope:
    """The core tool's own scope. A routed spec has no `targets` of its own, so a scope that
    names none takes the core tool's: the rules must see what the call touches."""
    assert core.scope is not None
    own = core.scope(payload)
    target = own.target or (core.targets(payload) if core.targets is not None else "")
    return dataclasses.replace(own, target=target, device_name=device_name)


def routed_spec(
    *,
    name: str,
    description: str,
    risk: Risk,
    side_effects: bool,
    registry: NodeRegistry,
    core: ToolSpec | None = None,
    input_model: type[BaseModel] | None = None,
    defaults: Callable[[], Mapping[str, str]] = dict,
    rememberable: bool = True,
    node_target: Callable[[dict[str, Any]], str] | None = None,
    network: bool | Callable[[dict[str, Any]], bool] | None = None,
    node_risk: Callable[[dict[str, Any]], Risk] | None = None,
    remember_on_node: bool = True,
    precheck: Callable[[dict[str, Any]], str | None] | None = None,
    around: NodeAround | None = None,
    node_action: Callable[[dict[str, Any]], str] | None = None,
    private_content: bool = False,
) -> ToolSpec:
    """One routable tool: the core's own spec (if the core has the tool) plus every node that
    offers it. `input_model` describes the arguments when the core has no spec of its own.

    `node_target` names what a call on a node does, for the confirmation and the audit - the
    core's own `targets` may describe this machine (`shell.run` resolves programs here), so it
    is used for a node only when no `node_target` is given. A `node_target` that cannot show the
    call in full raises `CannotShow`, and the call is refused (`cannot_show_in_full`).
    `node_risk` raises a node call's risk from its arguments (a write that replaces a file);
    `remember_on_node=False` never lets a "remember" answer cover a call on a node.
    `around` wraps the call on a node: it may refuse before the call (a privacy rule of this
    core), and it turns the node's answer into what the model sees (a capture stored here). It
    runs in the handler - always after `precheck`, which refuses in the scope before anyone is
    asked; a call `precheck` refused never reaches `around`.
    `node_action` names a node call's permission action from its arguments, for a generic tool
    whose calls must not share one decision or one remembered answer (`obs.request`: one action
    per request type, as on the core).
    `network` overrides the template's
    (a download is network whether or not the core has the tool itself)."""
    base = core.input_model if core is not None else input_model
    model = _routed_model(base, name)

    def inner(payload: dict[str, Any]) -> dict[str, Any]:
        hidden = (
            DEVICE_KEY,
            ROUTE_ERROR_KEY,
            ROUTE_RISK_KEY,
            ROUTE_DELEGATE_KEY,
            ROUTE_PRECHECK_KEY,
        )
        return {k: v for k, v in payload.items() if k not in hidden}

    def scope(payload: dict[str, Any]) -> CallScope:
        resolution = resolve(
            name,
            payload.get(DEVICE_KEY),
            entries=registry.entries(),
            core_has=core is not None,
            side_effects=side_effects,
            default=defaults().get(name),
            origin=origin_device(),
        )
        _tool, _, action = name.partition(".")
        if resolution.error is not None:
            # Nothing will run: no confirmation for a call that only reports why not.
            payload[DEVICE_KEY] = ""
            payload[ROUTE_ERROR_KEY] = resolution.error
            return CallScope(action=action, risk=Risk.READ, target="device:none")
        payload[DEVICE_KEY] = resolution.device
        if resolution.device == CORE:
            assert core is not None
            if core.scope is not None:
                return _core_scope(core, inner(payload), core_where(registry))
            target = core.targets(inner(payload)) if core.targets is not None else ""
            return CallScope(
                action=action, risk=core.risk, target=target, device_name=core_where(registry)
            )
        entry = next(e for e in registry.entries() if e.device_id == resolution.device)
        node_risk_ = _max_risk(risk, entry.tools.get(name, "high"))
        if node_risk is not None:
            node_risk_ = _max_risk(node_risk_, node_risk(inner(payload)).value)
        early = payload.get(ROUTE_PRECHECK_KEY)
        if early is None and precheck is not None:
            early = precheck(inner(payload)) or ""  # without `prepare` (a direct call): here
        if early:
            # The node would refuse this text anyway: nobody is asked, nothing is sent.
            payload[DEVICE_KEY] = ""
            payload[ROUTE_ERROR_KEY] = {"error": early, "tool": name}
            return CallScope(action=action, risk=Risk.READ, target="device:none")
        if node_target is not None:
            try:
                base_target = node_target(inner(payload))
            except CannotShow as exc:
                # Never a shortened target: nothing runs, nobody is asked about half a call.
                payload[DEVICE_KEY] = ""
                payload[ROUTE_ERROR_KEY] = {
                    "error": exc.error,
                    "tool": name,
                    "detail": str(exc)[:200],
                }
                return CallScope(action=action, risk=Risk.READ, target="device:none")
        else:
            base_target = core.targets(inner(payload)) if core is not None and core.targets else ""
        # Left to the device only when it can ask, and - while Nox controls a PC - only when it
        # is that PC; otherwise the core asks itself, under the session's PIN rule
        # (and the node still refuses high risk it cannot confirm, unless trusted there).
        delegate = (
            node_risk_ is Risk.HIGH and entry.confirmer and _may_delegate(registry, entry.device_id)
        )
        payload[ROUTE_RISK_KEY] = node_risk_.value
        payload[ROUTE_DELEGATE_KEY] = delegate
        # The device travels in its own field: the permission request, the audit and a
        # remembered grant carry it; the target stays what the tool says (shown with the name).
        return CallScope(
            action=node_action(inner(payload)) if node_action is not None else action,
            risk=node_risk_,
            target=f"{entry.label}: {base_target or name}",
            device=resolution.device,
            device_name=entry.label,
            confirm_on_device=delegate,
            rememberable=remember_on_node,
        )

    async def handler(payload: dict[str, Any]) -> dict[str, Any]:
        error = payload.get(ROUTE_ERROR_KEY)
        if isinstance(error, dict):
            return error
        device = payload.get(DEVICE_KEY)
        if device == CORE:
            assert core is not None
            return await core.handler(inner(payload))
        entry = next((e for e in registry.entries() if e.device_id == device), None)
        if entry is None:
            return {"error": "unknown_device", "tool": name}
        # Exactly what the scope decided - the registry may have changed since (a node
        # reconnected without its dialog, reported another risk): never re-decide here.
        decided_risk = payload.get(ROUTE_RISK_KEY)
        if decided_risk not in ("read", "low", "medium", "high"):
            return {"error": "not_routed", "tool": name}
        arguments = inner(payload)

        async def on_node(*, blob: bool = False) -> dict[str, Any]:
            extra: dict[str, Any] = {"blob": True} if blob else {}
            return await registry.call(
                entry,
                name,
                arguments,
                risk=str(decided_risk),
                timeout_s=NODE_CALL_TIMEOUT_S,
                confirm_on_device=bool(payload.get(ROUTE_DELEGATE_KEY)),
                **extra,
            )

        answer = await around(entry, arguments, on_node) if around is not None else await on_node()
        answer.pop(SESSION_RESULT_KEY, None)  # the node's report is for the core, not the model
        return answer

    template = core or ToolSpec(
        name=name,
        description=description,
        input_model=model,
        risk=risk,
        handler=handler,
        side_effects=side_effects,
    )

    async def prepare(payload: dict[str, Any]) -> None:
        await registry.settle(
            waits_for(
                payload.get(DEVICE_KEY),
                entries=registry.known(),  # from memory: no database read per call
                core_has=core is not None,
                default=defaults().get(name),
                origin=origin_device(),
            )
        )
        if precheck is not None:
            # The text check of a call for a node, before the scope and before anyone is
            # asked - in a worker thread with a time limit, never on the core's event loop.
            try:
                payload[ROUTE_PRECHECK_KEY] = await off_loop(precheck, inner(payload)) or ""
            except TimeoutError:
                payload[ROUTE_PRECHECK_KEY] = "check_timeout"
        if core is not None and core.prepare is not None and runs_here(payload):
            # What the core tool finds out before the question (the page a click is for, a
            # path as it resolves) is found out for its routed form too. It adds to the
            # payload itself.
            await core.prepare(payload)

    def runs_here(payload: dict[str, Any]) -> bool:
        resolution = resolve(
            name,
            payload.get(DEVICE_KEY),
            entries=registry.entries(),
            core_has=True,
            side_effects=side_effects,
            default=defaults().get(name),
            origin=origin_device(),
        )
        return resolution.error is None and resolution.device == CORE

    return dataclasses.replace(
        template,
        description=description,
        input_model=model,
        handler=handler,
        risk=risk if core is None else core.risk,
        side_effects=side_effects,
        rememberable=rememberable and template.rememberable,
        private_content=private_content or template.private_content,
        targets=None,
        scope=scope,
        prepare=prepare,
        local=False,
        network=template.network if network is None else network,
        # A call on a node may wait for the person at the device (`CONFIRM_TIMEOUT_S`): the
        # executor must not give up before the node call itself does. A call that stays on
        # this core keeps its own limit.
        call_timeout_s=lambda payload: (
            max(template.timeout_s or 0.0, ROUTED_TIMEOUT_S)
            if payload.get(DEVICE_KEY) not in (None, "", CORE)
            else None
        ),
    )


#: Error for a core-only tool asked to run on a paired device.
NOT_AVAILABLE_ON_DEVICE = "not_available_on_device"


def core_only_spec(core: ToolSpec, registry: NodeRegistry) -> ToolSpec:
    """A tool that exists on this core only (`package.*`: it cannot work in a node's sandbox
    yet) with a `device` field that names this core and nothing else. A call that names a paired
    device is refused (`not_available_on_device`) before anyone is asked - never run here
    instead - and the confirmation names this machine while nodes are paired."""
    model = create_model(
        f"CoreOnly_{core.input_model.__name__}",
        __base__=core.input_model,
        device=(
            str | None,
            Field(
                default=None,
                max_length=64,
                description="Only 'core': this tool runs on this machine and on no paired "
                "device. Leave it out.",
                json_schema_extra={"enum": [CORE]},
            ),
        ),
    )
    _tool, _, action = core.name.partition(".")

    def inner(payload: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in payload.items() if k not in (DEVICE_KEY, ROUTE_ERROR_KEY)}

    def scope(payload: dict[str, Any]) -> CallScope:
        wanted = payload.get(DEVICE_KEY)
        word = wanted.strip().casefold() if isinstance(wanted, str) else ""
        # "hier" from a browser on a PC with a node means that PC, not this machine.
        here_is_a_node = word in _HERE_WORDS and bool(
            _at_origin(registry.entries(), origin_device())
        )
        if word and (word not in _CORE_WORDS or here_is_a_node):
            payload[ROUTE_ERROR_KEY] = {
                "error": NOT_AVAILABLE_ON_DEVICE,
                "tool": core.name,
                "device": str(wanted).strip()[:64],
                "hint": "läuft nur auf diesem Rechner (core), auf keinem gekoppelten Gerät",
            }
            return CallScope(action=action, risk=Risk.READ, target="device:none")
        if core.scope is not None:
            return _core_scope(core, inner(payload), core_where(registry))
        target = core.targets(inner(payload)) if core.targets is not None else ""
        return CallScope(
            action=action, risk=core.risk, target=target, device_name=core_where(registry)
        )

    async def handler(payload: dict[str, Any]) -> dict[str, Any]:
        error = payload.get(ROUTE_ERROR_KEY)
        if isinstance(error, dict):
            return error
        return await core.handler(inner(payload))

    return dataclasses.replace(
        core,
        input_model=model,
        handler=handler,
        targets=None,
        scope=scope,
        description=core.description + " On this machine only (never on a paired device).",
    )


def install_routes(tools: ToolRegistry, specs: list[ToolSpec]) -> list[str]:
    """Register each spec as routable, replacing the core's own spec of the same name."""
    names: list[str] = []
    for spec in specs:
        if spec.name in tools:
            tools.unregister(spec.name)
        tools.register(spec)
        names.append(spec.name)
    log.info("node.routes", tools=names)
    return names
