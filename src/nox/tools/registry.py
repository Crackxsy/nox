"""ToolSpec / ToolRegistry: declarative tool catalogue (Tool Model "Tool definition").

Tools are registered once at composition time (core boot, plugin load) and looked up by name at
call time by `nox.tools.executor.ToolExecutor`. The registry never runs anything itself and never
knows about permissions; it only stores specs and can describe them (name/description/schema/risk)
for the model prompt and the dashboard, without exposing handlers.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from nox.capabilities.model import CapabilityState
from nox.core.hooks import NamedHooks
from nox.security.model import CaptureKind, Risk

Handler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
Targets = Callable[[dict[str, Any]], str]
#: Says why a registered tool cannot be used right now (`(state, reason)`), or `None` when the
#: probe has nothing to say about it.
AvailabilityProbe = Callable[[str], tuple[CapabilityState, str] | None]


@dataclass(frozen=True, slots=True)
class CallScope:
    """The permission `action` and `risk` of one particular call.

    Most tools have one risk whatever they are asked to do. A generic tool does not: an OBS
    request that reads the scene list and one that deletes a scene go through the same tool, and
    must not share one decision - nor one remembered "allow". `action` is what the permission
    request, the audit entry and a session grant carry, so a distinct action per kind of call is
    also what keeps a remembered answer to that kind.
    """

    action: str
    risk: Risk
    #: What the confirmation dialog and the audit entry name as the call's target; empty means
    #: the tool's own `targets`.
    target: str = ""
    #: Further places the call changes (a move's destination). Each is checked like `target`,
    #: and the strictest answer decides.
    other_targets: tuple[str, ...] = ()
    #: True: `other_targets` are the items `target` lists, so only they are checked and `target`
    #: is what the dialog and the audit entry show.
    each_target: bool = False
    #: The node the call runs on (`nox.node.hub.router`); "" for this core.
    device: str = ""
    #: High risk on a node: the person at that device confirms it there,
    #: so the core does not ask anyone itself. A refusal by the core's rules still refuses.
    confirm_on_device: bool = False
    #: False: no "remember" answer for this call, whatever the tool allows otherwise (a write on
    #: a node is asked every time).
    rememberable: bool = True
    #: The device's name as the confirmation shows it, set by the router from its registry -
    #: never from model or tool text: the node's label for a call on a node, this core's
    #: computer name for a call here while nodes are paired ("" otherwise). Shown only, never
    #: matched like `target`.
    device_name: str = ""


Scope = Callable[[dict[str, Any]], CallScope]


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolSpec:
    """One row of the tool catalogue (Tool Model table).

    `targets` derives the permission `target` (path, scene name, host, ...) from the validated
    input; `None` means the tool carries no meaningful target (e.g. `time.now`). `local=True` means
    the tool never leaves the machine (dashboard/description metadata only - the permission engine
    goes by `network`).
    """

    name: str
    description: str
    input_model: type[BaseModel]
    risk: Risk
    handler: Handler
    side_effects: bool = True
    local: bool = True
    #: Whether a CONFIRM on this tool may be remembered as a session grant. False for tools where
    #: "always allow" would be dangerous however scoped: `package.*`, `mic.record_long`, `skill.*`.
    #: `shell.run` stays True but remembers per command pattern (a `cmd:` grant), not the tool.
    rememberable: bool = True
    targets: Targets | None = None
    #: Whether a call sends data off the machine (a declared egress, a download). True, or a
    #: function of the validated input. The permission engine treats such a call like a cloud tool:
    #: refused in privacy mode OFFLINE/PRIVATE, and confirmed again once the conversation holds
    #: untrusted content (exfiltration). None: the tool's row in `nox.tools.effects`, and without
    #: one it counts as a network call.
    network: bool | Callable[[dict[str, Any]], bool] | None = None
    #: Whether a call stores words of the conversation where they outlast it. None: as above, and
    #: without a row it does unless it only reads.
    persists_content: bool | None = None
    #: What a call takes a picture or sound of; "" means the tool's row, and without one nothing.
    captures: CaptureKind = ""
    #: The call's free text (query, URL, argv) that the permission engine compares with the
    #: untrusted content of a tainted conversation, to let a user-directed lookup run without a
    #: confirmation (`nox.security.taint`). Only `web.search`, `web.fetch` and a curated read-only
    #: `shell.run` can benefit; for every other tool it is ignored.
    lookup: Targets | None = None
    #: How long one call may take, when the executor's default is too short by design - a coding
    #: session takes minutes. None means the executor's default.
    timeout_s: float | None = None
    #: The limit for one call, decided from its payload after `scope` (a call routed to another
    #: device waits for the person there); None from it means `timeout_s`.
    call_timeout_s: Callable[[dict[str, Any]], float | None] | None = None
    #: Derives the permission action and risk from the validated input, for a tool whose risk
    #: depends on what it is asked to do (see `CallScope`). None means the tool's own action
    #: (the part of its name after the first dot) and `risk`. Only core code supplies one: a
    #: plugin cannot lower the risk of its own calls.
    scope: Scope | None = None
    #: Awaited before `scope`, bounded by the tool itself: lets state the scope reads settle
    #: first (a device that has just connected and is still announcing its tools).
    prepare: Callable[[dict[str, Any]], Awaitable[None]] | None = None
    #: What a confirmation shows instead of the raw arguments - only to hide something that
    #: neither a name nor a pattern can tell is secret. None shows the arguments as they are.
    preview: Callable[[dict[str, Any]], Mapping[str, Any]] | None = None
    #: The result can carry the user's notes, memory or files: closed while Nox is on air.
    private_content: bool = False


class ToolDescription(BaseModel):
    """What the model/dashboard get for one tool - never the handler."""

    name: str
    description: str
    input_schema: dict[str, Any]
    risk: Risk
    side_effects: bool
    local: bool


class ToolRegistry:
    """In-memory catalogue of `ToolSpec`s. Not thread-safe (single event loop, like the bus)."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}
        #: Tools wrapped by a route (`wrap`): name -> the wrapper, and the spec of this core's
        #: own that registered under that name (None while there is none).
        self._wrappers: dict[str, Callable[[ToolSpec | None], ToolSpec]] = {}
        self._own: dict[str, ToolSpec | None] = {}
        self._probes: NamedHooks[AvailabilityProbe] = NamedHooks("availability probe")

    def add_availability_probe(self, name: str, probe: AvailabilityProbe) -> None:
        """Let an extension say that a tool it routes is not usable right now (a tool only paired
        devices have, while none is online). Probes are asked in the order they registered. A name
        registers once: a second registration under it raises `DuplicateHookError`."""
        self._probes.add(name, probe)

    def availability(self, tool_name: str) -> tuple[CapabilityState, str] | None:
        """The first probe's answer that is not `None`: the state and the reason the tool is not
        usable, or `None` when no probe objects."""
        for probe in self._probes:
            found = probe(tool_name)
            if found is not None:
                return found
        return None

    def register(self, spec: ToolSpec) -> None:
        # `-` is the wire form of `.` (`nox.tools.names`); a name containing it would make the
        # mapping ambiguous, and a model could reach one tool by spelling another.
        if "-" in spec.name:
            raise ValueError(f"tool names may not contain '-': {spec.name!r}")
        wrapper = self._wrappers.get(spec.name)
        if wrapper is not None:
            if self._own.get(spec.name) is not None:
                raise ValueError(f"tool already registered: {spec.name!r}")
            # A plugin's tool under a routed name (`obs.request` while OBS may run on a node):
            # it becomes the route's "on this core", the route stays the one tool the model sees.
            self._own[spec.name] = spec
            self._tools[spec.name] = wrapper(spec)
            return
        if spec.name in self._tools:
            raise ValueError(f"tool already registered: {spec.name!r}")
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def own(self, name: str) -> ToolSpec | None:
        """This core's own spec of `name`: under a route, what registered beneath it."""
        if name in self._wrappers:
            return self._own.get(name)
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def unregister(self, name: str) -> None:
        wrapper = self._wrappers.get(name)
        if wrapper is not None:
            # The plugin went away: the route stays, now for paired devices only.
            self._own[name] = None
            self._tools[name] = wrapper(None)
            return
        self._tools.pop(name, None)

    def wrap(self, name: str, wrapper: Callable[[ToolSpec | None], ToolSpec]) -> None:
        """Route `name`: from now on the registry holds `wrapper(own)`, where `own` is this
        core's spec of that name - the one registered now, or one registered (and unregistered)
        later. For tools that come and go with a plugin while the route stays."""
        current = self._own.get(name) if name in self._wrappers else self._tools.get(name)
        self._wrappers[name] = wrapper
        self._own[name] = current
        self._tools[name] = wrapper(current)

    def describe(self) -> list[ToolDescription]:
        """List for the model prompt / dashboard. Never includes handlers."""
        return [
            ToolDescription(
                name=spec.name,
                description=spec.description,
                input_schema=spec.input_model.model_json_schema(),
                risk=spec.risk,
                side_effects=spec.side_effects,
                local=spec.local,
            )
            for spec in (self._tools[name] for name in sorted(self._tools))
        ]

    def __len__(self) -> int:
        return len(self._tools)

    def __contains__(self, name: object) -> bool:
        return name in self._tools
