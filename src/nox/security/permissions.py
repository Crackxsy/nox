"""The permission engine: every tool call passes through it before it runs.

`evaluate()` is the whole policy, and it is pure - given a request, the active profile, a privacy
snapshot, the live grants and the time, it always returns the same decision, with no I/O and no
events. The guards in `EVALUATION_GUARDS` run in order and the first one that answers wins: hard
prohibitions, safe mode, the privacy constraints, critical risk, temporary grants, the profile's
restrictions, the profile's rules, and finally the default for the request's risk level. A new
rule is a new guard function in that list, not another branch in a long function.

`check()` wraps `evaluate()` with auditing. Confirmation is a second step:
`request_confirmation()` registers the question and emits it, `reply()` answers it, and
`await_confirmation()` waits (a timeout denies). `remember=True` turns an allow into a
session-scoped grant for that tool and action - except for high risk, which is asked every time.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import posixpath
import re
import sys
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from fnmatch import fnmatchcase
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from nox.core.events import E, EventBus, PermissionDecided, PermissionRequested
from nox.core.globbing import value_matches, value_matches_any
from nox.core.hooks import NamedHooks
from nox.core.state import PrivacyMode
from nox.security._events import publish, publish_nowait
from nox.security._logging import get_logger
from nox.security.audit_sink import SafeAuditLog
from nox.security.display import visible
from nox.security.model import (
    AuditLog,
    Decision,
    PermissionRequest,
    PermissionResult,
    Profile,
    ProfileRule,
    Risk,
    TemporaryGrant,
)
from nox.security.profiles import ProfileProvider
from nox.security.prohibitions import hard_prohibition_for
from nox.security.taint import LookupKind, TaintLedger, result_taints

log = get_logger(__name__)

Clock = Callable[[], datetime]

RISK_ORDER: dict[Risk, int] = {
    Risk.READ: 0,
    Risk.LOW: 1,
    Risk.MEDIUM: 2,
    Risk.HIGH: 3,
    Risk.CRITICAL: 4,
}
DEFAULT_BY_RISK: dict[Risk, Decision] = {
    Risk.READ: Decision.ALLOW,
    Risk.LOW: Decision.ALLOW,
    Risk.MEDIUM: Decision.CONFIRM,
    Risk.HIGH: Decision.CONFIRM,
    Risk.CRITICAL: Decision.DENY,
}

# Tool-id classes used by privacy and profile constraints, next to what the request itself says a
# call does (`network`, `persists_content`, `captures`). Tool ids arrive as "filesystem" or
# "fs.read" style names, so every class lists both the bare id and the dotted prefix.
CLOUD_TOOL_PATTERNS: tuple[str, ...] = (
    "cloud",
    "cloud.*",
    "*.cloud",
    "*.cloud.*",
    "web",
    "web.*",
    "browser",
    "browser.*",
    "network",
    "network.*",
    "net",
    "net.*",
    "http",
    "http.*",
    "twitch",
    "twitch.*",
    "telegram",
    "telegram.*",
    "ai.cloud*",
)
CLOUD_ACTION_PATTERNS: tuple[str, ...] = ("*cloud*", "upload*", "publish*", "send_external*")
CAPTURE_TOOL_PATTERNS: tuple[str, ...] = (
    "capture",
    "capture.*",
    "screenshot",
    "screenshot.*",
    "screen",
    "screen.*",
    "camera",
    "camera.*",
    "microphone",
    "microphone.*",
    "mic",
    "mic.*",
    "clipboard",
    "clipboard.*",
    "vision",
    "vision.*",
)
SCREENSHOT_TOOL_PATTERNS: tuple[str, ...] = (
    "screenshot",
    "screenshot.*",
    "screen",
    "screen.*",
    "capture.screen*",
    "vision",
    "vision.*",
)
#: The tools that take a picture of the screen itself (not ones that look at a given image).
SCREEN_CAPTURE_TOOL_PATTERNS: tuple[str, ...] = (
    "screen",
    "screen.*",
    "screenshot",
    "screenshot.*",
    "capture.screen*",
)
MEMORY_TOOL_PATTERNS: tuple[str, ...] = ("memory", "memory.*", "vault", "vault.*")
FILESYSTEM_TOOL_PATTERNS: tuple[str, ...] = (
    "filesystem",
    "filesystem.*",
    "fs",
    "fs.*",
    "file",
    "file.*",
)
READ_ACTIONS: frozenset[str] = frozenset(
    {"read", "search", "get", "list", "query", "stat", "exists", "now", "recall"}
)

_DRIVE = re.compile(r"^[a-zA-Z]:[/\\]")


# ---- injected state -----------------------------------------------------------------------------


class PrivacySnapshot(BaseModel):
    """What the engine needs to know about privacy and system level at decision time."""

    model_config = ConfigDict(frozen=True)
    mode: PrivacyMode = PrivacyMode.BALANCED
    zone_active: bool = False
    safe_mode: bool = False
    panic: bool = False
    private_session: bool = False
    #: Capture kinds ("microphone", "camera", "screen") the user switched off
    #: (`privacy.capture.*`). A tool of that kind is refused below the model.
    capture_disabled: frozenset[str] = frozenset()


#: Tool-id patterns per capture kind, for the `privacy.capture.*` switches.
CAPTURE_KIND_PATTERNS: dict[str, tuple[str, ...]] = {
    "microphone": ("microphone", "microphone.*", "mic", "mic.*"),
    "camera": ("camera", "camera.*"),
    "screen": ("screen", "screen.*", "screenshot", "screenshot.*", "capture", "capture.*"),
}


class PrivacyStateProvider(Protocol):
    def snapshot(self) -> PrivacySnapshot: ...


class GrantStore(Protocol):
    def add(self, grant: TemporaryGrant) -> None: ...
    def remove(self, grant_id: str) -> bool: ...
    def get(self, grant_id: str) -> TemporaryGrant | None: ...
    def active(self, now: datetime) -> list[TemporaryGrant]: ...
    def remove_scope_prefix(self, prefix: str) -> int: ...
    def remove_device(self, device_id: str) -> int: ...


def _inner_scope(scope: str) -> str:
    """A grant's scope without a node binding: every revocation by scope (session end, `cmd:`
    after a privacy change, the kill switch or taint, an MCP server or skill removed) covers the
    grants remembered on a node exactly like those on the core."""
    return split_device_scope(scope)[1]


class GrantRepository(Protocol):
    """Persistence adapter (Data Model `temporary_grants`); implemented by the memory/db package."""

    def load_all(self) -> list[TemporaryGrant]: ...
    def save(self, grant: TemporaryGrant) -> None: ...
    def delete(self, grant_id: str) -> None: ...


class InMemoryGrantStore:
    def __init__(self, grants: Iterable[TemporaryGrant] = ()) -> None:
        self._grants: dict[str, TemporaryGrant] = {g.grant_id: g for g in grants}

    def add(self, grant: TemporaryGrant) -> None:
        self._grants[grant.grant_id] = grant

    def remove(self, grant_id: str) -> bool:
        return self._grants.pop(grant_id, None) is not None

    def get(self, grant_id: str) -> TemporaryGrant | None:
        return self._grants.get(grant_id)

    def active(self, now: datetime) -> list[TemporaryGrant]:
        expired = [gid for gid, g in self._grants.items() if g.expires_at <= now]
        for gid in expired:
            del self._grants[gid]
        return list(self._grants.values())

    def remove_scope_prefix(self, prefix: str) -> int:
        doomed = [
            gid for gid, g in self._grants.items() if _inner_scope(g.scope).startswith(prefix)
        ]
        for gid in doomed:
            del self._grants[gid]
        return len(doomed)

    def remove_device(self, device_id: str) -> int:
        """Every grant bound to one node (`device:<id>|...`)."""
        doomed = [
            gid for gid, g in self._grants.items() if split_device_scope(g.scope)[0] == device_id
        ]
        for gid in doomed:
            del self._grants[gid]
        return len(doomed)


class RepositoryGrantStore(InMemoryGrantStore):
    """In-memory cache in front of a `GrantRepository` (loads on construction, writes through)."""

    def __init__(self, repository: GrantRepository) -> None:
        self._repository = repository
        super().__init__(repository.load_all())

    def add(self, grant: TemporaryGrant) -> None:
        super().add(grant)
        self._repository.save(grant)

    def remove(self, grant_id: str) -> bool:
        removed = super().remove(grant_id)
        if removed:
            self._repository.delete(grant_id)
        return removed

    def active(self, now: datetime) -> list[TemporaryGrant]:
        before = set(self._grants)
        alive = super().active(now)
        for gid in before.difference(self._grants):
            self._repository.delete(gid)
        return alive

    def remove_scope_prefix(self, prefix: str) -> int:
        doomed = [
            gid for gid, g in self._grants.items() if _inner_scope(g.scope).startswith(prefix)
        ]
        for gid in doomed:
            self.remove(gid)
        return len(doomed)

    def remove_device(self, device_id: str) -> int:
        doomed = [
            gid for gid, g in self._grants.items() if split_device_scope(g.scope)[0] == device_id
        ]
        for gid in doomed:
            self.remove(gid)
        return len(doomed)


#: Risk levels a "remember for this session" answer never turns into a grant: a hard-to-reverse
#: action (deleting a scene, starting a broadcast) is confirmed every single time.
NEVER_REMEMBERED: frozenset[Risk] = frozenset({Risk.HIGH, Risk.CRITICAL})


def never_remembered(risk: Risk) -> bool:
    """Whether a confirmed request of this risk is asked again next time, whatever the reply."""
    return risk in NEVER_REMEMBERED


#: The grant part of a SIMPLE `shell.run` target: `cmd:<resolved path>#<16 hex file digest>
#: argv=<32 hex argv digest>` (`nox.hands.shell.argv_digest`). This is what a remembered grant
#: stores and the only `cmd:` scope `grant_matches` honours.
_SHELL_GRANT_KEY = r"cmd:[^\s#][^#\x00-\x1f\x7f]*#[0-9a-f]{16} argv=[0-9a-f]{32}"
_SHELL_GRANT_SCOPE = re.compile(rf"^{_SHELL_GRANT_KEY}\Z")
#: The exact shape of a SIMPLE `shell.run` target: the grant key, then the readable command
#: (program and arguments, the characters `SIMPLE_ALLOWLIST` accepts) for the confirmation, and no
#: declared network. Anything else - `complex:`, `readonly:`, a hand-written `cmd:git push`, the
#: pre-argv-digest `cmd:<path>#<digest> <subcommand>`, an `egress=` suffix - does not match.
_SIMPLE_SHELL_TARGET = re.compile(
    rf"^(?P<key>{_SHELL_GRANT_KEY}) [A-Za-z0-9._+/-]+(?: [A-Za-z0-9._+/-]+)*\Z"
)


def shell_grant_scope(target: str) -> str | None:
    """The `cmd:` grant scope a SIMPLE shell target maps to (its hashes, without the readable
    command), or None for any other target."""
    match = _SIMPLE_SHELL_TARGET.match(target)
    return None if match is None else match.group("key")


def shell_grant_label(target: str) -> str:
    """The readable command of a SIMPLE shell target (`du -sh docs`), or empty."""
    match = _SIMPLE_SHELL_TARGET.match(target)
    return "" if match is None else target[match.end("key") + 1 :]


def is_simple_shell_target(request: PermissionRequest) -> bool:
    """Whether this is a `shell.run` request for a command the strict allowlist classified SIMPLE
    (the only high-risk request a confirmation may be remembered for, and only for the session).

    `shell.run` builds the target itself (`targets()`), so an agent cannot choose it; this check
    additionally pins the exact format, so a malformed or egress-carrying `cmd:` never qualifies.
    """
    return (
        request.tool == "shell"
        and request.action == "run"
        and request.risk is Risk.HIGH
        and request.rememberable
        and _SIMPLE_SHELL_TARGET.match(request.target) is not None
    )


# ---- matching helpers ----------------------------------------------------------------------------


def _case_blind(path: str) -> bool:
    """Whether two spellings of `path` that differ only in case name the same file. Windows paths
    (a drive or a share) do wherever they are seen - a node may be a Windows computer."""
    if sys.platform in ("win32", "darwin"):
        return True
    return bool(_DRIVE.match(path)) or path.startswith("//")


def normalise_path(value: str) -> str:
    """One comparable form of a filesystem target: forward slashes, no `..`, and lowercase where
    the file system does not tell case apart."""
    text = value.strip().replace("\\", "/")
    if _case_blind(text):
        text = text.lower()
    if not text:
        return ""
    normalised = posixpath.normpath(text)
    return normalised.rstrip("/") if len(normalised) > 1 else normalised


def looks_like_path(target: str) -> bool:
    return bool(target) and ("/" in target or "\\" in target or bool(_DRIVE.match(target)))


def under_roots(target: str, roots: Sequence[str]) -> bool:
    path = normalise_path(target)
    for root in roots:
        root_n = normalise_path(root)
        if root_n and (path == root_n or path.startswith(root_n + "/")):
            return True
    return False


def target_matches(target: str, pattern: str, *, any_case: bool = True) -> bool:
    """Match a rule's `target` glob, normalising both sides when the target is a filesystem path.

    Without the normalisation, `C:/Users/me/../../Windows/System32` matched a rule scoped to
    `C:/Users/*` - the very traversal `under_roots` has always normalised away. URLs keep their
    literal form, because collapsing `https://` would break every host rule.

    `any_case=False` is for a rule that allows: on Linux it must not reach a folder that only
    looks like the one it names. A rule that denies or asks keeps catching every spelling.
    """
    if looks_like_path(target) and not target.lower().startswith(("http://", "https://")):
        path, glob = normalise_path(target), normalise_path(pattern)
        if any_case or pattern == "*" or _case_blind(path):
            return value_matches(path, glob)
        return fnmatchcase(path, glob)
    return value_matches(target.replace("\\", "/"), pattern.replace("\\", "/"))


def rule_matches(rule: ProfileRule, request: PermissionRequest) -> bool:
    return (
        value_matches(request.agent, rule.agent)
        and value_matches(request.tool, rule.tool)
        and value_matches(request.action, rule.action)
        and value_matches(request.mode, rule.mode)
        and value_matches(request.risk.value, rule.risk)
        and target_matches(
            request.target, rule.target, any_case=rule.decision is not Decision.ALLOW
        )
    )


def is_memory_write(request: PermissionRequest) -> bool:
    return (
        value_matches_any(request.tool, MEMORY_TOOL_PATTERNS)
        and request.risk is not Risk.READ
        and request.action.lower() not in READ_ACTIONS
    )


def is_capture(request: PermissionRequest) -> bool:
    return bool(request.captures) or value_matches_any(request.tool, CAPTURE_TOOL_PATTERNS)


def is_filesystem(request: PermissionRequest) -> bool:
    return value_matches_any(request.tool, FILESYSTEM_TOOL_PATTERNS)


def is_screenshot_to_cloud(request: PermissionRequest) -> bool:
    if not value_matches_any(request.tool, SCREENSHOT_TOOL_PATTERNS):
        return False
    return value_matches_any(
        request.action, CLOUD_ACTION_PATTERNS
    ) or request.target.lower().startswith("http")


def is_scoped_prefix(value: str, prefix: str) -> bool:
    """`value` is `prefix` itself or lies below it - never merely starts with the same letters.

    A grant scoped to project `a` used to match every target beginning with `a`, `api-keys`
    included.
    """
    return bool(prefix) and (value == prefix or value.startswith(prefix + "/"))


#: A grant remembered for a call on a node carries that node in front of its scope. Only
#: `_remember_scope` writes one, from `PermissionRequest.device` - never from free text.
_DEVICE_SCOPE = re.compile(r"^device:(?P<id>[0-9a-f]{32})\|(?P<rest>.+)$", re.DOTALL)


#: A remembered answer: `session:<tool>/<action>#<target digest>`.
_BOUND_SESSION = re.compile(r"^(?P<head>.*)#(?P<digest>[0-9a-f]{32})\Z", re.DOTALL)


def target_digest(request: PermissionRequest) -> str:
    """What a remembered answer for this request is bound to: its target and its arguments."""
    encoded = json.dumps([request.target, request.binding])
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]


def split_device_scope(scope: str) -> tuple[str | None, str]:
    match = _DEVICE_SCOPE.match(scope)
    return (match["id"], match["rest"]) if match else (None, scope)


def grant_matches(grant: TemporaryGrant, request: PermissionRequest, now: datetime) -> bool:
    """Scope grammar: task:<id> | project:<id> | repo:<path> | session:<tool-glob>/*
    | session:<tool>/<action>#<target digest> | cmd:<path>#<digest> argv=<digest>
    | site:<browser action>@<origin>, each optionally bound to one node as `device:<id>|<scope>`.

    Device-scoped both ways: a grant remembered for a call on the laptop covers only the laptop,
    and a grant remembered on the core never covers a node."""
    grant_device, inner_scope = split_device_scope(grant.scope)
    if (grant_device or "") != request.device:
        return False
    if grant_device is not None:
        grant = grant.model_copy(update={"scope": inner_scope})
    return _grant_matches(grant, request, now)


def _grant_matches(grant: TemporaryGrant, request: PermissionRequest, now: datetime) -> bool:
    if grant.expires_at <= now:
        return False
    if request.risk is Risk.CRITICAL or RISK_ORDER[request.risk] > RISK_ORDER[grant.max_risk]:
        return False
    kind, _, value = grant.scope.partition(":")
    if not value:
        return False
    if kind == "task":
        return request.task_id == value
    if kind == "project":
        return is_scoped_prefix(request.target, value) or is_scoped_prefix(
            request.task_id or "", value
        )
    if kind == "repo":
        return looks_like_path(request.target) and under_roots(request.target, [value])
    if kind == "session":
        bound = _BOUND_SESSION.match(value)
        tool_glob, _, action_glob = (bound["head"] if bound else value).partition("/")
        if bound is None:
            # Without a target only a consent for the whole tool counts.
            if action_glob not in ("", "*"):
                return False
        elif bound["digest"] != target_digest(request):
            return False
        return value_matches(request.tool, tool_glob) and value_matches(
            request.action, action_glob or "*"
        )
    if kind == "cmd":
        # A remembered shell command: one resolved, hashed executable with one exact argv.
        # `shell.run` encodes a SIMPLE command as `cmd:<path>#<digest> argv=<digest> <readable>`;
        # a command with a shell operator, an env prefix or an interpreter is encoded differently
        # and so can never match. A scope in any other shape - a hand-written `cmd:git push`, the
        # older `cmd:<path>#<digest> <subcommand>` that ignored the arguments - matches nothing.
        return (
            request.tool == "shell"
            and _SHELL_GRANT_SCOPE.match(grant.scope) is not None
            and shell_grant_scope(request.target) == grant.scope
        )
    if kind == "site":
        # A remembered browser action on one origin (`site:click@https://shop.example`). The
        # target is `origin:<origin>` from `browser.*`'s own `targets()`, so the grant covers
        # exactly that action on exactly that origin - never another site, never another action.
        action, _, origin = value.partition("@")
        return (
            request.tool == "browser"
            and bool(action)
            and bool(origin)
            and request.action == action
            and request.target == f"origin:{origin}"
        )
    return False


# ---- evaluation guards ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EvaluationContext:
    """Everything a guard may look at. Frozen, so a guard cannot influence the ones after it."""

    request: PermissionRequest
    profile: Profile
    snapshot: PrivacySnapshot
    grants: Sequence[TemporaryGrant]
    now: datetime
    #: Pre-computed, because four guards ask the same two questions.
    cloud: bool
    memory_write: bool
    #: True once a tool result Nox did not author entered this request's conversation
    #: (`nox.security.taint`). While it is, a remembered grant above LOW no longer silently allows,
    #: and an allowed call that sends data off the machine is turned into a confirmation.
    tainted: bool = False
    #: True when text of the user's notes is in the conversation (`mark_note_text`). Narrower
    #: than `tainted`: only calls that keep words ask.
    note_text: bool = False
    #: True when the conversation is tainted but this call is a read-only lookup whose free text
    #: is demonstrably taken from what the user said in this conversation, not from untrusted
    #: content (`TaintLedger.user_directed`). Such a call is treated as if it were clean.
    user_directed: bool = False


#: A guard answers the request, or returns None to let the next one decide.
Guard = Callable[[EvaluationContext], PermissionResult | None]


def _hard_prohibition(ctx: EvaluationContext) -> PermissionResult | None:
    hard = hard_prohibition_for(ctx.request.tool, ctx.request.action)
    if hard is None:
        return None
    return PermissionResult(
        decision=Decision.DENY,
        rule_id=f"hard.{hard}",
        reason="hard prohibition; not overridable by any layer",
    )


def _safe_mode(ctx: EvaluationContext) -> PermissionResult | None:
    if not (ctx.snapshot.safe_mode or ctx.snapshot.panic) or ctx.request.risk is Risk.READ:
        return None
    return PermissionResult(
        decision=Decision.DENY,
        rule_id="safe_mode",
        reason="kill switch engaged: no side effects until manual resume",
    )


def _privacy_cloud(ctx: EvaluationContext) -> PermissionResult | None:
    mode = ctx.snapshot.mode
    if mode not in (PrivacyMode.PRIVATE, PrivacyMode.OFFLINE) or not ctx.cloud:
        return None
    return PermissionResult(
        decision=Decision.DENY,
        rule_id=f"privacy.{mode.value}.cloud",
        reason=f"cloud tools are disabled in privacy mode {mode.value}",
    )


def _privacy_memory_write(ctx: EvaluationContext) -> PermissionResult | None:
    if ctx.snapshot.mode is not PrivacyMode.PRIVATE or not ctx.memory_write:
        return None
    return PermissionResult(
        decision=Decision.DENY,
        rule_id="privacy.private.memory_write",
        reason="PRIVATE mode keeps everything session-only",
    )


#: Nox's own tools that put words from the conversation somewhere they stay. Refused in private
#: mode, like every request that says it does (`persists_content`), whatever a request of theirs
#: says. The matching delete and read tools stay available.
PRIVATE_SESSION_WRITE_TOOLS: frozenset[str] = frozenset(
    {
        "clip.tag",
        "consent.grant",
        "extend.propose",
        "file.write",
        "memory.write",
        "plans.propose",
        "plans.start",
        "pm.story.create",
        "reminder.set",
        "skill.learn",
        "vault.append_inbox",
        "watch.create",
    }
)


def _keeps_words(ctx: EvaluationContext) -> bool:
    """Whether the call puts words somewhere they stay. A request carries the tool and the action
    apart (`split_tool_action`); the list names both."""
    return ctx.memory_write or _keeps_request_words(ctx.request)


def _keeps_request_words(request: PermissionRequest) -> bool:
    name = f"{request.tool}.{request.action}" if request.action else request.tool
    return (
        request.persists_content or is_memory_write(request) or name in PRIVATE_SESSION_WRITE_TOOLS
    )


def _note_text_would_stay(ctx: EvaluationContext) -> bool:
    """Whether the call would keep words of a conversation that holds note text."""
    return ctx.note_text and _keeps_words(ctx)


def _private_session_write(ctx: EvaluationContext) -> PermissionResult | None:
    if not ctx.snapshot.private_session or not _keeps_words(ctx):
        return None
    return PermissionResult(
        decision=Decision.DENY,
        rule_id="privacy.private_session.write",
        reason="private mode is on: nothing from this conversation is saved",
    )


def _privacy_screen_local(ctx: EvaluationContext) -> PermissionResult | None:
    """Screen capture only in FULL and BALANCED - PRIVATE and OFFLINE never look at the screen.

    The same rule the creative-app screenshot follows. `vision.*` is not caught here: it can run
    on a local model in any mode, and decides where an image may go itself.
    """
    if ctx.snapshot.mode not in (PrivacyMode.PRIVATE, PrivacyMode.OFFLINE):
        return None
    by_name = value_matches_any(ctx.request.tool, SCREEN_CAPTURE_TOOL_PATTERNS)
    if ctx.request.captures != "screen" and not by_name:
        return None
    mode = ctx.snapshot.mode.value
    return PermissionResult(
        decision=Decision.DENY,
        rule_id=f"privacy.{mode}.screen",
        reason=f"privacy mode {mode} does not capture the screen",
    )


def _privacy_zone(ctx: EvaluationContext) -> PermissionResult | None:
    if not ctx.snapshot.zone_active or not (is_capture(ctx.request) or ctx.memory_write):
        return None
    return PermissionResult(
        decision=Decision.DENY,
        rule_id="privacy.zone_active",
        reason="a privacy zone is in the foreground",
    )


def capture_kind(request: PermissionRequest) -> str | None:
    if request.captures:
        return request.captures
    for kind, patterns in CAPTURE_KIND_PATTERNS.items():
        if value_matches_any(request.tool, patterns):
            return kind
    return None


def _privacy_capture_flag(ctx: EvaluationContext) -> PermissionResult | None:
    kind = capture_kind(ctx.request)
    if kind is None or kind not in ctx.snapshot.capture_disabled:
        return None
    return PermissionResult(
        decision=Decision.DENY,
        rule_id=f"privacy.capture.{kind}",
        reason=f"{kind} capture is switched off in the privacy settings",
    )


def _critical_risk(ctx: EvaluationContext) -> PermissionResult | None:
    if ctx.request.risk is not Risk.CRITICAL:
        return None
    return PermissionResult(
        decision=Decision.DENY,
        rule_id="risk.critical",
        requires_pin=True,
        reason="critical actions need the PIN flow, never a tool call",
    )


def _temporary_grant(ctx: EvaluationContext) -> PermissionResult | None:
    for grant in ctx.grants:
        if not grant_matches(grant, ctx.request, ctx.now):
            continue
        burdened = ctx.tainted or _note_text_would_stay(ctx)
        if burdened and RISK_ORDER[ctx.request.risk] > RISK_ORDER[Risk.LOW]:
            # Untrusted content is in the turn; a remembered grant above LOW must not act on its
            # own. Skip it so the request falls through to a fresh confirmation.
            log.info("security.taint_grant_fallback", tool=ctx.request.tool, scope=grant.scope)
            return None
        return PermissionResult(
            decision=Decision.ALLOW,
            rule_id=f"grant.{grant.scope}",
            reason="temporary grant",
            grant_id=grant.grant_id,
        )
    return None


def _shell_curated_readonly(ctx: EvaluationContext) -> PermissionResult | None:
    """A curated, read-only shell command runs in the sandbox without a confirmation.

    `shell.run` classifies the command and, when it is one of the vetted read-only commands given in
    `argv` form (`df`, `ls`/`dir`, `git status`, `uname`, ...), sets the target to
    `readonly:<pattern>`. Only `shell` can produce that prefix - the target comes from the tool's
    own `targets()`, not the model - so no other tool can borrow this allowance. Confirmation
    fatigue is a UX bug, and these commands change nothing.

    This guard runs **last**, after every prohibition, privacy, safe-mode, grant and profile guard,
    so it can only lift the HIGH *default* for `shell.run` - never an explicit profile DENY/CONFIRM
    (those return first), and never privacy, safe mode or the kill switch. If a profile has any rule
    that decides `shell`, that rule has already answered and this is not reached. A tainted turn
    drops the exception too.
    """
    if ctx.request.tool != "shell" or not ctx.request.target.startswith("readonly:"):
        return None
    if ctx.tainted and not ctx.user_directed:
        return None
    return PermissionResult(
        decision=Decision.ALLOW,
        rule_id="shell.curated_readonly",
        reason="curated read-only command, run in the sandbox without confirmation",
    )


def _profile_cloud(ctx: EvaluationContext) -> PermissionResult | None:
    if ctx.profile.cloud_allowed or not ctx.cloud:
        return None
    return PermissionResult(
        decision=Decision.DENY,
        rule_id=f"{ctx.profile.id}.cloud_disabled",
        reason="profile forbids cloud tools",
    )


def _profile_memory_writes(ctx: EvaluationContext) -> PermissionResult | None:
    if ctx.profile.memory_writes_allowed or not ctx.memory_write:
        return None
    return PermissionResult(
        decision=Decision.DENY,
        rule_id=f"{ctx.profile.id}.memory_writes_disabled",
        reason="profile forbids memory and vault writes",
    )


def _profile_screenshots_to_cloud(ctx: EvaluationContext) -> PermissionResult | None:
    if ctx.profile.screenshots_to_cloud or not is_screenshot_to_cloud(ctx.request):
        return None
    return PermissionResult(
        decision=Decision.DENY,
        rule_id=f"{ctx.profile.id}.screenshots_to_cloud",
        reason="profile forbids sending screenshots to the cloud",
    )


def _profile_tool_allowlist(ctx: EvaluationContext) -> PermissionResult | None:
    allowed = ctx.profile.tools_allowed
    if not allowed or value_matches_any(ctx.request.tool, allowed):
        return None
    return PermissionResult(
        decision=Decision.DENY,
        rule_id=f"{ctx.profile.id}.tool_not_allowed",
        reason="tool is not in the profile allow-list",
    )


def _profile_filesystem_roots(ctx: EvaluationContext) -> PermissionResult | None:
    roots = ctx.profile.filesystem_roots
    target = ctx.request.target
    if not roots or not is_filesystem(ctx.request) or not looks_like_path(target):
        return None
    if under_roots(target, roots):
        return None
    return PermissionResult(
        decision=Decision.DENY,
        rule_id=f"{ctx.profile.id}.filesystem_roots",
        reason="target is outside the profile's filesystem roots",
    )


def device_rule_applies(rule: ProfileRule, request: PermissionRequest) -> bool:
    """Profiles were written for this core. A rule that names a device (`device:`) applies only
    to calls on matching nodes; one that does not still applies to a node when it narrows
    (confirm, deny) - but never allows a call on a node (`tool: file*, decision: allow` must not
    let Nox write on another PC without asking)."""
    if rule.device:
        if rule.decision is Decision.ALLOW:
            return bool(request.device) and request.device == rule.device  # exact, no glob
        return bool(request.device) and value_matches(request.device, rule.device)
    return not request.device or rule.decision is not Decision.ALLOW


def _profile_rules(ctx: EvaluationContext) -> PermissionResult | None:
    for rule in ctx.profile.rules:
        if rule_matches(rule, ctx.request) and device_rule_applies(rule, ctx.request):
            return PermissionResult(decision=rule.decision, rule_id=rule.id, reason=rule.reason)
    return None


#: The policy, in order. The first guard that answers decides; if none does, the request falls
#: through to `DEFAULT_BY_RISK`.
EVALUATION_GUARDS: tuple[Guard, ...] = (
    _hard_prohibition,
    _safe_mode,
    _privacy_cloud,
    _private_session_write,  # before the level's rule: it names the mode the user switched on
    _privacy_memory_write,
    _privacy_screen_local,
    _privacy_zone,
    _privacy_capture_flag,
    _critical_risk,
    _temporary_grant,
    _profile_cloud,
    _profile_memory_writes,
    _profile_screenshots_to_cloud,
    _profile_tool_allowlist,
    _profile_filesystem_roots,
    _profile_rules,
    # Last: the curated read-only exception may only lift the HIGH default for shell.run, never an
    # explicit profile DENY/CONFIRM (which returned above), nor privacy/safe-mode/kill-switch.
    _shell_curated_readonly,
)


def _lookup_kind(request: PermissionRequest) -> LookupKind | None:
    """Which read-only lookup this is, if it is one that may be user-directed. Only these three:
    a search goes to the user's own configured backend, a fetch only to a URL the user typed, and
    a curated command changes nothing and runs in the strong sandbox."""
    if request.tool == "web" and request.action in ("search", "fetch"):
        return "search" if request.action == "search" else "fetch"
    if request.tool == "shell" and request.target.startswith("readonly:"):
        return "shell"
    return None


def tainted_escalation(ctx: EvaluationContext, result: PermissionResult) -> PermissionResult:
    """Turn an ALLOW into a CONFIRM when the conversation is tainted and the call could act on
    injected instructions without the user seeing it.

    Applied after the guards, so it can only tighten: a DENY stays a DENY, a CONFIRM stays one.
    Two cases: a call that sends data off the machine (a cloud/network tool such as `web.fetch`,
    or a declared egress) - injected text could have chosen the URL or query to exfiltrate what is
    in the context - and the curated read-only shell exception, which exists to save a click, not
    to let a web page run commands.

    A third one stays on the machine but lasts: a call that keeps words (the tools private mode
    refuses) would carry injected text into later conversations, so it is confirmed too.

    Note text in the conversation (`EvaluationContext.note_text`) is the narrow case: only the
    calls that keep words ask.

    A user-directed lookup (`EvaluationContext.user_directed`) is exempt: its query, URL or
    arguments come from what the user said this turn, so injected text did not choose them.
    """
    if result.decision is not Decision.ALLOW:
        return result
    if not ctx.tainted and _note_text_would_stay(ctx):
        reason = "the conversation holds text from your notes and this call would keep it"
        return PermissionResult(decision=Decision.CONFIRM, rule_id="taint.note_text", reason=reason)
    if not ctx.tainted or ctx.user_directed:
        return result
    request = ctx.request
    if ctx.cloud or request.network:
        reason = "the conversation holds untrusted content and this call sends data out"
        return PermissionResult(decision=Decision.CONFIRM, rule_id="taint.egress", reason=reason)
    if _keeps_words(ctx):
        reason = "the conversation holds untrusted content and this call would keep it"
        return PermissionResult(
            decision=Decision.CONFIRM, rule_id="taint.memory_write", reason=reason
        )
    if request.tool == "shell" and request.target.startswith("readonly:"):
        reason = "the conversation holds untrusted content; even read-only commands ask"
        return PermissionResult(
            decision=Decision.CONFIRM, rule_id="taint.shell_readonly", reason=reason
        )
    return result


# ---- engine --------------------------------------------------------------------------------------


@dataclass
class _Pending:
    request: PermissionRequest
    future: asyncio.Future[tuple[Decision, bool, str]]
    created_at: datetime
    #: Whether "remember" could create a grant when the question was asked (taint included).
    #: A "remember" answer counts only if this AND the same check at answer time say yes: a
    #: conversation whose taint was cleared meanwhile ("new conversation", idle timeout) cannot
    #: turn a question untrusted content prompted into a remembered grant.
    can_remember: bool = False


class DefaultPermissionEngine:
    """Implements `nox.security.model.PermissionEngine`."""

    def __init__(
        self,
        *,
        profiles: ProfileProvider,
        privacy: PrivacyStateProvider,
        grants: GrantStore | None = None,
        audit: AuditLog | None = None,
        bus: EventBus | None = None,
        clock: Clock | None = None,
        initial_profile: str = "companion",
        confirm_timeout_s: float = 60.0,
        session_grant_ttl_s: float = 8 * 3600,
        cloud_tool_patterns: Sequence[str] = CLOUD_TOOL_PATTERNS,
        session_id: str | None = None,
    ) -> None:
        self._profiles = profiles
        self._privacy = privacy
        self._grants: GrantStore = grants if grants is not None else InMemoryGrantStore()
        self._audit = SafeAuditLog(audit)
        self._bus = bus
        self._clock: Clock = clock or (lambda: datetime.now(UTC))
        self._confirm_timeout_s = confirm_timeout_s
        self._session_grant_ttl = timedelta(seconds=session_grant_ttl_s)
        self._cloud_tool_patterns = tuple(cloud_tool_patterns)
        self._session_id = session_id or uuid.uuid4().hex[:12]
        self._profile: Profile = profiles.get(initial_profile)
        self._pending: dict[str, _Pending] = {}
        #: Conversations (`PermissionRequest.conversation`) that hold untrusted content, and
        #: what the user said in each.
        self._taint = TaintLedger()
        #: Conversations whose prompt held text of the user's notes (`mark_note_text`).
        self._note_text: set[str] = set()
        #: Ways to name a node by its id, for a question that came from its voice satellite
        #: (`add_satellite_label`); the first one that has a name for the id answers.
        self._satellite_labels: NamedHooks[Callable[[str], str]] = NamedHooks("satellite label")

    def add_satellite_label(self, name: str, label: Callable[[str], str]) -> None:
        """Name voice satellites in a question ("from voice satellite <name>"): `label` maps a
        device id to its name, or to "" when it does not know the device. Providers are asked in
        the order they registered, and the first non-empty name wins. A name registers once: a
        second registration under it raises `DuplicateHookError`."""
        self._satellite_labels.add(name, label)

    # ---- PermissionEngine protocol ---------------------------------------------------------------

    def mark_tainted(self, conversation: str, content: str | None = None) -> None:
        """Record that `conversation` now holds content Nox did not author.

        The tool loop calls this after every tool result that is not trusted-internal, with the
        result's text, and the orchestrator the moment the provider reports a tool of its own,
        with `None` (not readable: nothing in the conversation is user-directed any more). It
        stays set until `clear_taint` - when the orchestrator discards that conversation's
        context - never merely because a new turn began.

        Every arrival of untrusted content revokes every remembered shell command (`cmd:`
        grant), not only the first one in a conversation. Grants are not per conversation (see
        `end_session`): a command remembered meanwhile in another, untainted conversation would
        otherwise stay usable while untrusted content keeps arriving - by work the tainted
        conversation set up to run later outside it, for one. The cost is accepted (owner
        decision): during a node session every message from a paired device takes the
        remembered commands with it, and they are approved again. A tainted conversation also
        never creates a remembered grant (`_can_remember`).
        """
        if self._taint.mark(conversation, content):
            log.info("security.taint_changed", tainted=True)
        # Untrusted content may now steer the next tool call: no remembered shell command stays.
        self.revoke_command_grants(reason="taint")

    def mark_note_text(self, conversation: str) -> None:
        """Record that text of the user's notes went into `conversation`'s prompt. A note can
        carry words someone else wrote, so calls that keep words ask from now on; lookups and
        everything else stay as they were. Cleared with the taint (`clear_taint`)."""
        if conversation:
            self._note_text.add(conversation)

    def holds_note_text(self, conversation: str) -> bool:
        return conversation in self._note_text

    def clear_taint(self, conversation: str) -> None:
        """The conversation's context was discarded: nothing untrusted is in it any more."""
        self._note_text.discard(conversation)
        if self._taint.clear(conversation):
            log.info("security.taint_changed", tainted=False)

    def is_tainted(self, conversation: str) -> bool:
        return self._taint.is_tainted(conversation)

    def note_user_message(self, conversation: str, text: str) -> None:
        """What the user said in a turn of `conversation` (the source `user_directed` accepts)."""
        self._taint.note_user_message(conversation, text)

    def _user_directed(self, request: PermissionRequest) -> bool:
        kind = _lookup_kind(request)
        if kind is None:
            return False
        return self._taint.user_directed(request.conversation, kind, request.lookup)

    def check(self, request: PermissionRequest) -> PermissionResult:
        snapshot = self._privacy.snapshot()
        now = self._clock()
        result = self.evaluate(request, self._profile, snapshot, self._grants.active(now), now)
        self._record(request, result, request_id=uuid.uuid4().hex, by="policy", snapshot=snapshot)
        return result

    def preview(self, request: PermissionRequest) -> PermissionResult:
        """The decision this request would get, without recording it.

        `check` is the real thing and leaves an audit entry, which is right for a decision that
        precedes an action. The capability catalogue asks about every tool at once and takes no
        action at all; auditing that would bury the log it exists to explain.
        """
        now = self._clock()
        return self.evaluate(
            request, self._profile, self._privacy.snapshot(), self._grants.active(now), now
        )

    def active_profile(self) -> Profile:
        return self._profile

    def set_profile(self, profile_id: str, *, by: str) -> None:
        profile = self._profiles.get(profile_id)  # KeyError / ProfileError propagate
        previous = self._profile.id
        self._profile = profile
        self._audit.append(
            actor=by,
            tool="security",
            action="profile.set",
            target=profile_id,
            decision=Decision.ALLOW.value,
            result="ok",
            details={"previous": previous},
        )
        log.info("security.profile_changed", previous=previous, current=profile_id, by=by)

    def grant_temporary(self, grant: TemporaryGrant) -> None:
        if grant.max_risk is Risk.CRITICAL:
            raise ValueError("temporary grants can never cover critical risk")
        self._grants.add(grant)
        details = {
            "grant_id": grant.grant_id,
            "max_risk": grant.max_risk.value,
            "expires_at": grant.expires_at.isoformat(),
        }
        if grant.label:
            zone = self._privacy.snapshot().zone_active
            details["label"] = "<redacted>" if zone else grant.label
        self._audit.append(
            actor=grant.granted_by,
            tool="security",
            action="grant.create",
            target=grant.scope,
            decision=Decision.ALLOW.value,
            result="ok",
            details=details,
        )

    def revoke(self, grant_id: str) -> None:
        removed = self._grants.remove(grant_id)
        self._audit.append(
            actor="user",
            tool="security",
            action="grant.revoke",
            target=grant_id,
            decision=Decision.ALLOW.value,
            result="ok" if removed else "failed",
        )

    def revoke_scope(self, prefix: str, *, by: str = "system") -> int:
        """Revoke every grant whose scope starts with `prefix` (e.g. a "remember" for a tool that
        must ask every time). Returns how many were removed; audited when any were."""
        removed = self._grants.remove_scope_prefix(prefix)
        if removed:
            self._audit.append(
                actor=by,
                tool="security",
                action="grant.revoke_scope",
                target=prefix,
                decision=Decision.ALLOW.value,
                result="ok",
                details={"removed": str(removed)},
            )
        return removed

    def revoke_device_grants(self, device_id: str, *, reason: str, by: str = "system") -> int:
        """Revoke every grant remembered for one node - it was removed (`node.unpair`)."""
        removed = self._grants.remove_device(device_id)
        if removed:
            self._audit.append(
                actor=by,
                tool="security",
                action="grant.revoke_device",
                target=f"device:{device_id}",
                decision=Decision.ALLOW.value,
                result="ok",
                details={"removed": str(removed), "reason": reason},
            )
        return removed

    def revoke_all_grants(self, *, reason: str, by: str = "system") -> int:
        """Revoke every grant there is - remembered, session and node-bound alike, and every
        confirmation still waiting (a reclaim: whoever answered them is no owner any more)."""
        removed = self._grants.remove_scope_prefix("")
        for grant_id in list(self._pending):
            self.reply(grant_id, Decision.DENY, by=by)
        self._audit.append(
            actor=by,
            tool="security",
            action="grant.revoke_all",
            target="",
            decision=Decision.ALLOW.value,
            result="ok",
            details={"removed": str(removed), "reason": reason},
        )
        log.warning("security.all_grants_revoked", removed=removed, reason=reason)
        return removed

    def revoke_command_grants(self, *, reason: str, by: str = "system") -> int:
        """Revoke every remembered shell command (`cmd:` grants).

        Called when what the user confirmed may no longer hold: the privacy mode changed, the
        kill switch fired, or untrusted content entered a conversation (`mark_tainted`). Returns
        how many were removed; audited when any were.
        """
        removed = self._grants.remove_scope_prefix("cmd:")
        if removed:
            self._audit.append(
                actor=by,
                tool="security",
                action="grant.revoke_cmd",
                target="cmd:",
                decision=Decision.ALLOW.value,
                result="ok",
                details={"removed": str(removed), "reason": reason},
            )
            log.info("security.cmd_grants_revoked", removed=removed, reason=reason)
        return removed

    # ---- pure evaluation -------------------------------------------------------------------------

    def is_cloud_tool(self, request: PermissionRequest) -> bool:
        # A call that declares it sends data out (`ToolSpec.network`: shell egress, a package
        # download) is a cloud call for every privacy rule, whatever its name.
        return (
            request.network
            or value_matches_any(request.tool, self._cloud_tool_patterns)
            or value_matches_any(request.action, CLOUD_ACTION_PATTERNS)
        )

    def evaluate(
        self,
        request: PermissionRequest,
        profile: Profile,
        snapshot: PrivacySnapshot,
        grants: Sequence[TemporaryGrant],
        now: datetime,
    ) -> PermissionResult:
        """Deterministic decision; no I/O, no events. Guards run in `EVALUATION_GUARDS` order."""
        tainted = self.is_tainted(request.conversation)
        context = EvaluationContext(
            request=request,
            profile=profile,
            snapshot=snapshot,
            grants=grants,
            now=now,
            cloud=self.is_cloud_tool(request),
            memory_write=is_memory_write(request),
            tainted=tainted,
            note_text=self.holds_note_text(request.conversation),
            user_directed=tainted and self._user_directed(request),
        )
        for guard in EVALUATION_GUARDS:
            result = guard(context)
            if result is not None:
                return tainted_escalation(context, result)
        return tainted_escalation(
            context,
            PermissionResult(
                decision=DEFAULT_BY_RISK[request.risk],
                rule_id=f"default.{request.risk.value}",
                reason="default by risk",
            ),
        )

    # ---- confirmation flow -----------------------------------------------------------------------

    def request_confirmation(self, request: PermissionRequest) -> str:
        """Register a pending confirmation, emit `security.permission_requested`, return its
        grant_id."""
        loop = asyncio.get_running_loop()
        grant_id = uuid.uuid4().hex
        self._pending[grant_id] = _Pending(
            request=request,
            future=loop.create_future(),
            created_at=self._clock(),
            can_remember=self._can_remember(request),
        )
        publish_nowait(
            self._bus,
            E.SECURITY_PERMISSION_REQUESTED,
            self._requested(grant_id, self._pending[grant_id]),
            corr=grant_id,
        )
        return grant_id

    def _requested(self, grant_id: str, pending: _Pending) -> PermissionRequested:
        request = pending.request
        expires = pending.created_at + timedelta(seconds=self._confirm_timeout_s)
        return PermissionRequested(
            request_id=grant_id,
            agent=request.agent,
            tool=request.tool,
            action=request.action,
            mode=request.mode,
            risk=request.risk.value,
            target=visible(request.target, keep_newlines=False),
            detail=request.detail,
            detail_truncated=request.detail_truncated,
            detail_masked=request.detail_masked,
            expires_at=expires.isoformat(),
            # 0 when "remember" would create no grant, so no prompt offers it.
            remember_ttl_s=(
                self._session_grant_ttl.total_seconds() if self._may_remember(pending) else 0.0
            ),
            voice_satellite=self._satellite_of(request.conversation),
            # Structured, from the router's registry - the dashboard names the device from these
            # two fields only, never from the target text (which a tool argument can shape).
            device_id=request.device or ("core" if request.device_name else ""),
            device_name=request.device_name,
        )

    def _satellite_of(self, conversation: str) -> str:
        """The voice satellite a conversation was spoken at (`voice:node:<id>#...`), by name."""
        prefix = "voice:node:"
        if not conversation.startswith(prefix):
            return ""
        device_id = conversation[len(prefix) :].split("#", 1)[0]
        name = ""
        try:
            for label in self._satellite_labels:
                name = label(device_id)
                if name:
                    break
        except Exception:  # noqa: BLE001 - a name is a courtesy; the marker itself stays
            name = ""
        return (name or device_id[:8] or "?")[:64]

    def pending_requests(self) -> list[PermissionRequested]:
        """The questions still waiting for an answer, as their `permission_requested` events - for
        a dashboard that connects (or reconnects) while one is open."""
        return [
            self._requested(grant_id, pending)
            for grant_id, pending in self._pending.items()
            if not pending.future.done()
        ]

    def pending_request(self, grant_id: str) -> PermissionRequest | None:
        pending = self._pending.get(grant_id)
        return None if pending is None or pending.future.done() else pending.request

    def reply(
        self, grant_id: str, decision: Decision, *, remember: bool = False, by: str = "user"
    ) -> bool:
        """Resolve a pending confirmation; False when unknown, already decided or timed out - or
        for an "allow" of a call too long to show in full, which stays open to be denied."""
        pending = self._pending.get(grant_id)
        if pending is None or pending.future.done():
            return False
        if decision is Decision.ALLOW and pending.request.detail_truncated:
            # Nobody could read what would run, whatever the answering client offered.
            log.warning("security.truncated_allow_refused", tool=pending.request.tool, by=by)
            return False
        pending.future.set_result((decision, remember, by))
        return True

    def pending(self) -> list[str]:
        return list(self._pending)

    async def await_confirmation(
        self, grant_id: str, *, timeout: float | None = None
    ) -> PermissionResult:
        pending = self._pending[grant_id]
        request = pending.request
        wait = self._confirm_timeout_s if timeout is None else timeout
        try:
            decision, remember, by = await asyncio.wait_for(pending.future, wait)
        except TimeoutError:
            decision, remember, by = Decision.DENY, False, "policy"
            rule_id = "confirm.timeout"
            reason = f"no answer within {wait:g} s"
        except asyncio.CancelledError:
            # The turn that asked was cancelled (new input, kill switch, shutdown): nobody can
            # answer any more. Audit it and say so (`_record` publishes `permission_decided` for a
            # policy decision), or every page keeps showing an open question.
            self._record(
                request,
                PermissionResult(
                    decision=Decision.DENY,
                    rule_id="confirm.cancelled",
                    reason="the request was cancelled before it was answered",
                ),
                request_id=grant_id,
                by="policy",
                snapshot=self._privacy.snapshot(),
            )
            raise
        else:
            rule_id = "confirm.user" if decision is Decision.ALLOW else "confirm.denied"
            reason = "confirmed by user" if decision is Decision.ALLOW else "denied by user"
        finally:
            self._pending.pop(grant_id, None)

        final = Decision.ALLOW if decision is Decision.ALLOW else Decision.DENY
        result_grant_id: str | None = None
        # Both rules: only a rememberable scope, and never for high risk (asked every time).
        if final is Decision.ALLOW and remember and self._may_remember(pending):
            for scope in self._remember_scopes(request) or ():
                grant = TemporaryGrant(
                    grant_id=uuid.uuid4().hex if result_grant_id else grant_id,
                    scope=scope,
                    max_risk=request.risk,
                    expires_at=self._clock() + self._session_grant_ttl,
                    granted_by=by,
                    label=shell_grant_label(request.target) if request.tool == "shell" else "",
                )
                self.grant_temporary(grant)
                result_grant_id = grant_id
        result = PermissionResult(
            decision=final, rule_id=rule_id, reason=reason, grant_id=result_grant_id
        )
        self._record(request, result, request_id=grant_id, by=by, snapshot=self._privacy.snapshot())
        await publish(
            self._bus,
            E.SECURITY_PERMISSION_DECIDED,
            PermissionDecided(
                request_id=grant_id, decision=final.value, rule_id=rule_id, by=by, reason=reason
            ),
            corr=grant_id,
        )
        return result

    def _remember_scopes(self, request: PermissionRequest) -> list[str] | None:
        """One scope for each target that is checked on its own; None when any of them has none,
        because remembering only a part would be asked again anyway."""
        items = [
            request.model_copy(update={"target": target}) for target in request.checked_targets
        ] or [request]
        scopes: dict[str, None] = {}
        for item in items:
            scope = self._remember_scope(item)
            if scope is None:
                return None
            scopes[scope] = None
        return list(scopes)

    def _remember_scope(self, request: PermissionRequest) -> str | None:
        """The grant scope a "remember" would create for this request, or None for "never".

        `shell.run` remembers one exact command (`cmd:<path>#<digest> argv=<digest>`, see
        `shell_grant_scope`) and only for a SIMPLE one, never the whole tool - a complex command
        (target `complex:...`), a curated read-only one (`readonly:...`) or any other `cmd:` shape
        produces no grant. Every other rememberable tool gets a
        session scope bound to this target (`target_digest`): that file, device or recipient.
        A tool marked `rememberable=False` (`package.*`, `mic.record_long`, `skill.*`) never
        produces one.
        """
        if not request.rememberable:
            return None
        if request.device:
            inner = self._remember_scope(request.model_copy(update={"device": ""}))
            return None if inner is None else f"device:{request.device}|{inner}"
        if request.tool == "shell":
            return shell_grant_scope(request.target)
        if request.tool == "browser":
            # Per action and origin, never "the browser": clicking on one shop is not clicking
            # everywhere. A target without a valid origin produces no grant.
            origin = request.target.removeprefix("origin:")
            if not request.target.startswith("origin:") or origin in ("", "invalid"):
                return None
            return f"site:{request.action}@{origin}"
        return f"session:{request.tool}/{request.action or '*'}#{target_digest(request)}"

    def _may_remember(self, pending: _Pending) -> bool:
        """A "remember" for this question: allowed when it was asked and still now (fail closed)."""
        return pending.can_remember and self._can_remember(pending.request)

    def _can_remember(self, request: PermissionRequest) -> bool:
        """Whether a "remember" answer would create a grant at all: a rememberable scope, and not
        a risk that is asked every time. A prompt offers "remember" only then.

        The one exception to "high risk is never remembered" is a shell command that `shell.run`
        classified SIMPLE (see `is_simple_shell_target`): an exact program, resolved and hashed,
        with arguments its strict allowlist entry accepts. That may be remembered for the session
        only. A complex command, a command line, `git`, an interpreter or a declared network is
        never remembered; a permanent grant exists only through the visible dashboard list.
        """
        if request.detail_truncated or request.detail_masked:
            return False  # nobody can allow for later what they could not read in full
        if self._remember_scopes(request) is None:
            return False
        if request.conversation and RISK_ORDER[request.risk] > RISK_ORDER[Risk.LOW]:
            # The call's own result enters the conversation as untrusted content, after which no
            # remembered answer above LOW applies there: offering one would promise nothing.
            if result_taints(f"{request.tool}.{request.action}"):
                return False
        if self.is_tainted(request.conversation):
            # Grants are not per conversation: one remembered here would act in every other,
            # untainted one - on a question untrusted content may have prompted.
            return False
        if self.holds_note_text(request.conversation) and _keeps_request_words(request):
            return False
        if is_simple_shell_target(request):
            return True
        return not never_remembered(request.risk)

    async def authorize(self, request: PermissionRequest) -> PermissionResult:
        """check() plus the confirmation round-trip; returns only ALLOW or DENY."""
        result = self.check(request)
        if result.decision is not Decision.CONFIRM:
            return result
        grant_id = self.request_confirmation(request)
        return await self.await_confirmation(grant_id)

    def end_session(self, *, reason: str = "session_end") -> int:
        """Revoke every session-scoped grant ("remember for this session").

        The session ends when a conversation is discarded (the user asked for a new one, or it
        sat idle past `conversation_idle_s`) and when the core shuts down; `reason` says which.
        Grants are not per conversation, so ending any one ends them all.
        """
        removed = self._grants.remove_scope_prefix("session:")
        # Remembered simple shell commands are session grants too.
        removed += self._grants.remove_scope_prefix("cmd:")
        if removed:
            self._audit.append(
                actor="system",
                tool="security",
                action="grant.session_end",
                target="",
                decision=Decision.ALLOW.value,
                result="ok",
                details={"removed": str(removed), "reason": reason},
            )
            log.info("security.session_grants_revoked", removed=removed, reason=reason)
        return removed

    # ---- recording -------------------------------------------------------------------------------

    def _record(
        self,
        request: PermissionRequest,
        result: PermissionResult,
        *,
        request_id: str,
        by: str,
        snapshot: PrivacySnapshot,
    ) -> None:
        outcome = {Decision.ALLOW: "ok", Decision.CONFIRM: "pending", Decision.DENY: "denied"}[
            result.decision
        ]
        target = "<redacted>" if snapshot.zone_active else request.target
        self._audit.append(
            actor=request.agent,
            tool=request.tool,
            action=request.action,
            target=target,
            decision=result.decision.value,
            result=outcome,
            task_id=request.task_id,
            details={
                "rule_id": result.rule_id,
                "risk": request.risk.value,
                "mode": request.mode,
                "origin": request.origin,
                "privacy": snapshot.mode.value,
                "by": by,
                "request_id": request_id,
                **({"device": request.device} if request.device else {}),
            },
        )
        if by == "policy":
            publish_nowait(
                self._bus,
                E.SECURITY_PERMISSION_DECIDED,
                PermissionDecided(
                    request_id=request_id,
                    decision=result.decision.value,
                    rule_id=result.rule_id,
                    by=by,
                    reason=result.reason,
                ),
                corr=request_id,
            )
        log.debug(
            "security.permission_decided",
            tool=request.tool,
            action=request.action,
            decision=result.decision.value,
            rule_id=result.rule_id,
        )
