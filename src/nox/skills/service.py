"""Self-extension 2.0: Nox builds a missing capability as a plugin, checks it, and the user switches
it on with one click - without a restart, and without ever touching Nox's own source tree.

The life of a skill, all of it recorded in `<nox home>/skills/<id>/skill.json` and the audit log:

1. **learn** - a wish and the capability that is missing. One skill is built at a time. The work
   folder is `<nox home>/skills/<id>/work`; nothing else is writable for the builder.
2. **build / check / test**, up to `1 + max_repair_rounds` times - the core's checks
   (`nox.skills.checks`) and the tests (`nox.skills.testing`) decide; their findings are the next
   round's instructions.
3. **ready** - the checked files are frozen as `versions/<n>`, bound by `tree_hash`, and the user
   gets a summary: tools and risks, hosts, secrets, test result.
4. **activate** (the dashboard's one click, never a model's) - the frozen files are checked again,
   the PIN is asked for only when the skill wants a host outside the allow-list or a secret, then
   the version is copied to `<nox home>/plugins/<id>`, enabled in `user.yaml`, and the
   `PluginManager` starts its worker inside the sandbox (`nox.skills.worker_launch`) - never as a
   process with the user's rights. Without a strong sandbox activation is refused (fail closed).
   Its tools ask before they run until the user says "remember".
5. **deactivate / forget** - stopped, disabled, and on forget moved with its versions to
   `<nox home>/skills/.trash`, from where `restore` brings it back switched off. The trash keeps
   the last `TRASH_KEEP` removed skills.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import shutil
import unicodedata
from collections.abc import Awaitable, Callable, Iterable, Mapping
from datetime import UTC, datetime
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, Field

from nox.core.config.hands import SkillsConfig
from nox.core.logging import get_logger
from nox.plugins.manifest import PluginManifest
from nox.security.reserved import name_refusal, untrusted_text
from nox.skills.builder import BuildRequest, SkillBuilder
from nox.skills.checks import check_skill, tree_hash
from nox.skills.testing import TestRunner

log = get_logger(__name__)

__all__ = ["SkillRecord", "SkillService", "SkillState", "skill_id_for"]

RECORD_FILE = "skill.json"
TRASH_DIR = ".trash"
TRASH_KEEP = 20
#: What a skill id looks like (`skill_id_for`): nothing else is ever turned into a path.
_SKILL_ID = re.compile(r"[a-z0-9_]{1,40}")
#: All of a kill's waiting for a build; the stop hook it runs in has 2 s.
HALT_WAIT_S = 1.5


class SkillState(StrEnum):
    BUILDING = "building"
    READY = "ready"
    FAILED = "failed"
    ACTIVE = "active"
    INACTIVE = "inactive"


class SkillTool(BaseModel):
    name: str
    risk: str
    description: str = ""


class SkillSummary(BaseModel):
    tools: list[SkillTool] = Field(default_factory=list)
    hosts: list[str] = Field(default_factory=list)
    new_hosts: list[str] = Field(default_factory=list)
    secrets: list[str] = Field(default_factory=list)
    tests_passed: int = 0
    tests_failed: int = 0
    test_output: str = ""
    needs_pin: bool = False


class SkillRecord(BaseModel):
    id: str
    intent: str
    state: SkillState
    created_at: datetime
    updated_at: datetime
    version: int = 0
    rounds: int = 0
    problems: list[str] = Field(default_factory=list)
    summary: SkillSummary | None = None
    tree_hash: str = ""
    approved_hosts: list[str] = Field(default_factory=list)
    message: str = ""


class PluginControl(Protocol):
    def allow_egress(self, plugin_id: str, entries: Iterable[str]) -> None: ...
    def revoke_egress(self, plugin_id: str) -> None: ...
    async def rescan(self) -> None: ...
    async def enable(self, plugin_id: str) -> Any: ...
    async def disable(self, plugin_id: str, reason: str = "disabled") -> None: ...
    async def remove(self, plugin_id: str) -> None: ...


class PinGate(Protocol):
    def is_required(self) -> bool: ...
    async def require(self, pin: str | None, *, action: str, by: str) -> None: ...


class AuditLike(Protocol):
    def append(
        self,
        *,
        actor: str,
        tool: str,
        action: str,
        target: str,
        decision: str,
        result: str,
        task_id: str | None = None,
        details: Mapping[str, str] | None = None,
    ) -> Any: ...


Notify = Callable[[str, str], Awaitable[None]]


def _now() -> datetime:
    return datetime.now(UTC)


def skill_id_for(text: str, taken: Iterable[str]) -> str:
    """A plugin id from a capability name or a wish: lower-case ASCII, unique, not reserved."""
    folded = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    words = [w for w in re.findall(r"[a-z0-9]+", folded) if not w.isdigit()][:3]
    base = "_".join(words).lstrip("0123456789_")[:24] or "skill"
    if len(base) < 2 or name_refusal(base) is not None:
        base = f"skill_{base}"[:24]
    used = set(taken)
    candidate, n = base, 2
    while candidate in used:
        candidate, n = f"{base}_{n}", n + 1
    return candidate


class SkillService:
    """Owns every skill's record and lifecycle; see the module docstring."""

    def __init__(
        self,
        *,
        root: Path,
        plugins_root: Path,
        builder: SkillBuilder,
        tests: TestRunner,
        config: Callable[[], SkillsConfig],
        plugins: PluginControl,
        taken_namespaces: Callable[[], set[str]],
        new_hosts: Callable[[PluginManifest], list[str]],
        gate: PinGate | None,
        persist_enabled: Callable[[str, bool], Awaitable[None]],
        notify: Notify | None = None,
        audit: AuditLike | None = None,
        home_host: Callable[[], str] = lambda: "",
        secret_present: Callable[[str], bool] = lambda _name: False,
        runtime_unavailable: Callable[[], str | None] = lambda: "no sandbox is configured",
        revoke_grants: Callable[[str], int] = lambda _prefix: 0,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self.root = root
        self.plugins_root = plugins_root
        self.builder = builder
        self._tests = tests
        self._config = config
        self._plugins = plugins
        self._taken = taken_namespaces
        self._new_hosts = new_hosts
        self._gate = gate
        self._persist_enabled = persist_enabled
        self._notify = notify
        self._audit = audit
        self._home_host = home_host
        self._secret_present = secret_present
        #: Fail closed: a skill is only switched on where its worker can run in the sandbox.
        self._runtime_unavailable = runtime_unavailable
        self._revoke_grants = revoke_grants
        self._clock = clock
        self._task: asyncio.Task[None] | None = None
        self._halted = False

    # -- records ---------------------------------------------------------------------------------

    def _dir(self, skill_id: str) -> Path:
        return self.root / skill_id

    def _save(self, record: SkillRecord) -> None:
        record.updated_at = self._clock()
        folder = self._dir(record.id)
        folder.mkdir(parents=True, exist_ok=True)
        tmp = folder / f"{RECORD_FILE}.tmp"
        tmp.write_text(record.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(folder / RECORD_FILE)

    def get(self, skill_id: str) -> SkillRecord | None:
        if not _SKILL_ID.fullmatch(skill_id):
            return None
        path = self._dir(skill_id) / RECORD_FILE
        try:
            return SkillRecord.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def records(self) -> list[SkillRecord]:
        if not self.root.is_dir():
            return []
        found = [self.get(p.name) for p in sorted(self.root.iterdir()) if p.is_dir()]
        return [r for r in found if r is not None]

    def declares_secret(self, name: str) -> bool:
        """Whether an active or ready skill's summary names `name` (for `secrets.set`)."""
        return any(
            r.summary is not None and name in r.summary.secrets
            for r in self.records()
            if r.state in (SkillState.READY, SkillState.ACTIVE, SkillState.INACTIVE)
        )

    def describe(self, record: SkillRecord) -> dict[str, Any]:
        data: dict[str, Any] = json.loads(record.model_dump_json())
        if record.summary is not None:
            data["summary"]["secrets_present"] = {
                name: self._secret_present(name) for name in record.summary.secrets
            }
        return data

    def status(self) -> dict[str, Any]:
        reason = self.builder.unavailable() if self._config().enabled else "skills are switched off"
        return {
            "available": reason is None,
            "reason": reason or "",
            "skills": [self.describe(r) for r in self.records()],
        }

    # -- learning --------------------------------------------------------------------------------

    def building(self) -> SkillRecord | None:
        return next((r for r in self.records() if r.state is SkillState.BUILDING), None)

    async def learn(self, intent: str, *, capability: str = "", by: str) -> dict[str, Any]:
        if not self._config().enabled:
            return {"ok": False, "reason": "learning new skills is switched off (skills.enabled)"}
        if self._halted:
            return {"ok": False, "reason": "the kill switch is engaged"}
        reason = self.builder.unavailable() or self._tests.unavailable()
        if reason is not None:
            return {"ok": False, "reason": reason}
        busy = self.building()
        if busy is not None and self._task is not None and not self._task.done():
            return {"ok": False, "reason": f"I am still learning {busy.id!r}; one at a time"}
        taken = self._taken() | {r.id for r in self.records()}
        skill_id = skill_id_for(capability or intent, taken)
        now = self._clock()
        record = SkillRecord(
            id=skill_id,
            intent=" ".join(intent.split())[:500],
            state=SkillState.BUILDING,
            created_at=now,
            updated_at=now,
        )
        self._save(record)
        self._record(by, "skill.learn", skill_id, "allow", "started")
        self._task = asyncio.create_task(self._run(record), name=f"nox-skill-{skill_id}")
        return {
            "ok": True,
            "id": skill_id,
            "message": (
                "I am building it now. When it is ready you will see what it can do, which hosts "
                "it talks to and whether its tests passed - and you switch it on in the dashboard."
            ),
        }

    async def wait(self) -> None:
        """For tests and shutdown: until the current build is over."""
        if self._task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _run(self, record: SkillRecord) -> None:
        cfg = self._config()
        work = self._dir(record.id) / "work"
        if work.exists():
            await asyncio.to_thread(shutil.rmtree, work)
        work.mkdir(parents=True)
        feedback: tuple[str, ...] = ()
        try:
            for round_no in range(1, cfg.max_repair_rounds + 2):
                self._go_on()
                record.rounds = round_no
                self._save(record)
                problems = await self._attempt(record, work, feedback, round_no)
                if problems is None:
                    return  # withdrawn: recorded and said there
                if not problems:
                    return
                record.problems = problems
                feedback = tuple(problems)
                self._save(record)
                if self.builder.unavailable() is not None:
                    break
            record.state = SkillState.FAILED
            record.message = self.builder.unavailable() or "the skill did not pass the checks"
            self._save(record)
            self._record("skills", "skill.build", record.id, "deny", "failed")
            await self._tell(record, f"Ich konnte mir {record.id} nicht beibringen.")
        except asyncio.CancelledError:
            record.state = SkillState.FAILED
            record.message = "stopped"
            self._save(record)
            raise

    def _go_on(self) -> None:
        """Before every round and every process: nothing goes on after a kill, even where the
        task's cancellation was swallowed."""
        if self._halted:
            raise asyncio.CancelledError("halted")

    async def _attempt(
        self, record: SkillRecord, work: Path, feedback: tuple[str, ...], round_no: int
    ) -> list[str] | None:
        """This round's problems; None when the build was withdrawn and nothing may follow."""
        cfg = self._config()
        self._go_on()
        outcome = await self.builder.build(
            BuildRequest(
                skill_id=record.id,
                intent=record.intent,
                work_dir=work,
                feedback=feedback,
                round=round_no,
            )
        )
        if not outcome.ok:
            if outcome.final:
                await self._withdrawn(record, outcome.message)
                return None
            return [outcome.message or "the build did not finish"]
        report = await asyncio.to_thread(
            check_skill,
            work,
            skill_id=record.id,
            taken=self._taken(),
            home_host=self._home_host(),
        )
        if not report.ok:
            return report.problems
        self._go_on()
        tests = await self._tests.run(work, timeout_s=cfg.test_timeout_s, skill_id=record.id)
        self._go_on()
        if not tests.ok:
            tail = [line for line in tests.output.splitlines() if line.strip()][-12:]
            status = "timed out" if tests.timed_out else f"{tests.failed} failed"
            return [f"tests: {tests.passed} passed, {status}", *tail]
        assert report.manifest is not None
        await asyncio.to_thread(self._freeze, record, work)
        record.summary = self._summary(report.manifest, tests.passed, tests.failed, tests.output)
        record.state = SkillState.READY
        record.problems = []
        record.message = ""
        self._save(record)
        self._record("skills", "skill.build", record.id, "allow", "ready")
        await self._tell(
            record,
            f"Ich habe mir {record.id} beigebracht. Im Dashboard unter Faehigkeiten kannst du es "
            "dir ansehen und aktivieren.",
        )
        return []

    def _freeze(self, record: SkillRecord, work: Path) -> None:
        versions = self._dir(record.id) / "versions"
        number = record.version + 1
        target = versions / str(number)
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(work, target, ignore=shutil.ignore_patterns("__pycache__", ".*"))
        record.version = number
        record.tree_hash = tree_hash(target)
        keep = self._config().keep_versions
        existing = sorted(int(p.name) for p in versions.iterdir() if p.name.isdigit())
        for old in existing[:-keep]:
            shutil.rmtree(versions / str(old), ignore_errors=True)

    def _summary(
        self, manifest: PluginManifest, passed: int, failed: int, output: str
    ) -> SkillSummary:
        new_hosts = self._new_hosts(manifest)
        return SkillSummary(
            tools=[
                SkillTool(name=p.tool, risk=p.risk.value, description="")
                for p in manifest.permissions
            ],
            hosts=list(manifest.network.egress),
            new_hosts=new_hosts,
            secrets=list(manifest.secrets),
            tests_passed=passed,
            tests_failed=failed,
            test_output=untrusted_text(output[-600:], 600),
            needs_pin=bool(new_hosts or manifest.secrets),
        )

    # -- activation ------------------------------------------------------------------------------

    async def activate(self, skill_id: str, *, pin: str | None, by: str) -> dict[str, Any]:
        record = self.get(skill_id)
        if record is None:
            return {"ok": False, "reason": "unknown skill"}
        if record.state not in (SkillState.READY, SkillState.INACTIVE):
            return {"ok": False, "reason": f"the skill is {record.state.value}"}
        if self._halted:
            return {"ok": False, "reason": "the kill switch is engaged"}
        no_runtime = self._runtime_unavailable()
        if no_runtime is not None:
            self._record(by, "skill.activate", skill_id, "deny", "no_sandbox")
            return {"ok": False, "reason": no_runtime}
        version_dir = self._dir(skill_id) / "versions" / str(record.version)
        if not version_dir.is_dir() or tree_hash(version_dir) != record.tree_hash:
            self._record(by, "skill.activate", skill_id, "deny", "tampered")
            return {"ok": False, "reason": "its files changed after they were checked"}
        report = await asyncio.to_thread(
            check_skill,
            version_dir,
            skill_id=skill_id,
            taken=self._taken(),
            home_host=self._home_host(),
        )
        if not report.ok or report.manifest is None:
            self._record(by, "skill.activate", skill_id, "deny", "refused")
            return {"ok": False, "reason": "; ".join(report.problems[:3])}
        new_hosts = self._new_hosts(report.manifest)
        # A skill is new code Nox runs: with a PIN set, switching any on takes it.
        if self._gate is not None and self._gate.is_required():
            try:
                await self._gate.require(pin, action="skill.activate", by=by)
            except PermissionError as exc:
                return {"ok": False, "needs_pin": True, "reason": str(exc)}
        target = self.plugins_root / skill_id
        await asyncio.to_thread(_replace_tree, version_dir, target)
        # A new version never inherits what the user approved or remembered for an older one.
        self._forget_approvals(skill_id)
        if new_hosts:
            self._plugins.allow_egress(skill_id, new_hosts)
        await self._persist_enabled(skill_id, True)
        status = await self._plugins.enable(skill_id)
        record.state = SkillState.ACTIVE
        record.approved_hosts = new_hosts
        self._save(record)
        self._record(by, "skill.activate", skill_id, "allow", "ok", hosts=",".join(new_hosts))
        return {"ok": True, "state": getattr(getattr(status, "state", None), "value", "")}

    async def deactivate(self, skill_id: str, *, by: str) -> dict[str, Any]:
        record = self.get(skill_id)
        if record is None:
            return {"ok": False, "reason": "unknown skill"}
        stop = partial(self._plugins.disable, skill_id, "deactivated")
        await self._withdraw(skill_id, stop, "skill.deactivate", by)
        await asyncio.to_thread(shutil.rmtree, self.plugins_root / skill_id, True)
        if record.state is SkillState.ACTIVE:
            record.state = SkillState.INACTIVE
            self._save(record)
        self._record(by, "skill.deactivate", skill_id, "allow", "ok")
        return {"ok": True}

    async def forget(self, skill_id: str, *, by: str) -> dict[str, Any]:
        record = self.get(skill_id)
        if record is None:
            return {"ok": False, "reason": "unknown skill"}
        if record.state is SkillState.BUILDING and self._task is not None:
            self._task.cancel()
            await self.wait()
        stop = partial(self._plugins.remove, skill_id)
        await self._withdraw(skill_id, stop, "skill.forget", by)
        await asyncio.to_thread(shutil.rmtree, self.plugins_root / skill_id, True)
        try:
            await asyncio.to_thread(self._discard, skill_id)
        except OSError as exc:
            log.warning("skills.forget_failed", id=skill_id, error=type(exc).__name__)
            self._record(by, "skill.forget", skill_id, "allow", "failed")
            return {
                "ok": False,
                "reason": "it is switched off, but its files are in use and stay; try again",
            }
        self._record(by, "skill.forget", skill_id, "allow", "ok")
        return {"ok": True}

    async def restore(self, skill_id: str, *, by: str) -> dict[str, Any]:
        """Bring a removed skill back, switched off and without the approvals it had."""
        if not _SKILL_ID.fullmatch(skill_id):
            return {"ok": False, "reason": "unknown skill"}
        if self._dir(skill_id).exists():
            return {"ok": False, "reason": "a skill with this name is there"}
        removed = self._trashed(skill_id)
        if not removed:
            return {"ok": False, "reason": "there is no removed skill with this name"}
        try:
            removed[-1].rename(self._dir(skill_id))
        except OSError as exc:
            log.warning("skills.restore_failed", id=skill_id, error=type(exc).__name__)
            return {"ok": False, "reason": "its files could not be moved back; try again"}
        record = self.get(skill_id)
        if record is None:
            return {"ok": False, "reason": "its record cannot be read"}
        if record.state is SkillState.ACTIVE:
            record.state = SkillState.INACTIVE
        elif record.state is SkillState.BUILDING:
            record.state = SkillState.FAILED
        record.approved_hosts = []
        self._save(record)
        self._record(by, "skill.restore", skill_id, "allow", "ok")
        return {"ok": True, "id": skill_id, "state": record.state.value}

    def _trashed(self, skill_id: str | None = None) -> list[Path]:
        """Removed skills (of one id, or all), the oldest first."""
        trash = self.root / TRASH_DIR
        if not trash.is_dir():
            return []
        found = [
            (p.name.partition("@")[2], p)
            for p in trash.iterdir()
            if skill_id is None or p.name.partition("@")[0] == skill_id
        ]
        return [path for _stamp, path in sorted(found)]

    def _discard(self, skill_id: str) -> None:
        """Move a skill's folder into the trash and drop what is beyond `TRASH_KEEP`."""
        source = self._dir(skill_id)
        if not source.is_dir():  # removed by a call that ran at the same time
            return
        trash = self.root / TRASH_DIR
        trash.mkdir(exist_ok=True)
        stamp = self._clock().strftime("%Y%m%dT%H%M%S%f")
        target, n = trash / f"{skill_id}@{stamp}", 1
        while target.exists():
            target, n = trash / f"{skill_id}@{stamp}-{n}", n + 1
        try:
            source.rename(target)
        except FileNotFoundError:
            return
        for old in self._trashed()[:-TRASH_KEEP]:
            shutil.rmtree(old, ignore_errors=True)

    async def _withdraw(
        self, skill_id: str, stop: Callable[[], Awaitable[None]], action: str, by: str
    ) -> None:
        """Approvals and the enabled setting go first; the plugin is stopped whatever happens."""
        try:
            try:
                try:
                    self._forget_approvals(skill_id)
                finally:
                    await self._persist_enabled(skill_id, False)
            finally:
                await stop()
        except Exception:
            self._record(by, action, skill_id, "allow", "failed")
            raise

    def _forget_approvals(self, skill_id: str) -> None:
        """Drop the hosts approved for this skill and every "remember" for its tools.

        Grant scopes are `session:<tool>/<action>` with the skill id as the tool, so the prefix
        `session:<id>/` matches exactly this skill - `dice` never reaches `dice_x`."""
        self._plugins.revoke_egress(skill_id)
        self._revoke_grants(f"session:{skill_id}/")

    # -- lifecycle -------------------------------------------------------------------------------

    def start(self) -> None:
        """At boot, before the plugin manager starts: re-approve the hosts of active skills (the
        manager then starts them like any enabled plugin) and close builds a restart cut off."""
        records = self.records()
        for record in records:
            if record.state is SkillState.ACTIVE and record.approved_hosts:
                self._plugins.allow_egress(record.id, record.approved_hosts)
        for record in records:
            if record.state is SkillState.BUILDING:
                record.state = SkillState.FAILED
                record.message = "interrupted by a restart"
                self._save(record)

    async def halt(self) -> None:
        """Kill switch: end a running build at once. Raises when it has not ended in time."""
        self._halted = True
        task = self._task
        if task is not None and not task.done():
            task.cancel()
        try:
            async with asyncio.timeout(HALT_WAIT_S):
                cancel = getattr(self.builder, "cancel", None)
                if cancel is not None:
                    await cancel()  # runs before the cancelled task does: the process goes first
                if task is not None and not task.done():
                    await asyncio.wait({task})
        except TimeoutError:
            raise RuntimeError("the skill build did not stop in time") from None
        finally:
            busy = self.building()
            if busy is not None:  # cancelled before its first step ran
                busy.state = SkillState.FAILED
                busy.message = "stopped"
                self._save(busy)

    def resume(self) -> None:
        self._halted = False

    async def withdraw_cloud(self) -> None:
        """The privacy settings changed: a running build ends if Claude is not allowed any more."""
        withdraw = getattr(self.builder, "withdraw", None)
        if withdraw is None:
            return
        try:
            await withdraw()
        except TimeoutError:  # the tree was told to die; the build's own time limit is the rest
            log.warning("skills.withdraw_incomplete")

    async def _withdrawn(self, record: SkillRecord, reason: str) -> None:
        record.state = SkillState.FAILED
        record.message = reason
        record.problems = [reason]
        self._save(record)
        self._record("skills", "skill.build", record.id, "deny", "cloud_withdrawn")
        await self._tell(
            record,
            f"Ich habe aufgehört, {record.id} zu lernen: Claude ist jetzt nicht mehr erlaubt.",
        )

    async def stop(self) -> None:
        try:
            await self.halt()
        except RuntimeError as exc:  # a shutdown goes on; the job object ends the rest
            log.warning("skills.stop_incomplete", error=str(exc))

    # -- helpers ---------------------------------------------------------------------------------

    async def _tell(self, record: SkillRecord, text: str) -> None:
        if self._notify is None:
            return
        try:
            await self._notify(text, f"skill:{record.id}")
        except Exception as exc:  # noqa: BLE001 - the record is saved; a voice failure is logged
            log.warning("skills.notify_failed", id=record.id, error=type(exc).__name__)

    def _record(
        self, actor: str, action: str, target: str, decision: str, result: str, **details: str
    ) -> None:
        if self._audit is None:
            return
        try:
            self._audit.append(
                actor=actor,
                tool="skills",
                action=action,
                target=target,
                decision=decision,
                result=result,
                details={k: v[:200] for k, v in details.items() if v} or None,
            )
        except Exception as exc:  # noqa: BLE001 - logged; the action itself stands
            log.error("skills.audit_failed", action=action, error=type(exc).__name__)


def _replace_tree(source: Path, target: Path) -> None:
    if target.exists():
        shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target)
