"""Who writes a skill: a Claude Code session that can read and edit one folder and nothing else.

The arguments are the coding plugin's session shape (`plugins/coding`, `build_session_args`):
`--tools Read,Edit,Write,Glob,Grep` - deliberately no shell, so the session cannot run what it
writes - `--add-dir` the skill's own work folder and `--strict-mcp-config`. Measured on the coding
plugin: only `--tools` restricts the tool set; `--allowedTools` alone does not.

What those tools may touch is not left to the CLI's defaults: the session runs in `dontAsk` mode
(nobody is there to click, and anything not allowed is refused rather than asked) with exactly
two allow rules from `--settings`, `Read(./**)` and `Edit(./**)` - the work folder, which is the
session's working directory. Read rules also bind Glob and Grep, Edit rules also bind Write. So the
builder cannot read the user's files, Nox's home or another skill, even on a CLI that would
otherwise let a session read outside its folder. `--setting-sources ""` loads no settings file at
all - not the user's, and not a `.claude/settings.json` the builder itself wrote into its folder
in an earlier round to widen the next one.

The session is told what a skill is (a Nox plugin) and what the core will refuse; it is not trusted
to have listened. `nox.skills.checks` and the tests decide, and their findings come back as the
next round's instructions, at most `max_repair_rounds` times.

Without Claude Code - not installed, or the privacy mode forbids the cloud - there is no builder,
and `unavailable()` says so in words the user hears.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from nox.ai.billing import BilledError, SpendGuard, login_refusal, without_paid_env
from nox.ai.cliwatch import read_result
from nox.ai.cloudlog import CloudRecorder, recorded
from nox.ai.providers.claude_session import kill_tree
from nox.core.logging import get_logger
from nox.util.proc import end_process

log = get_logger(__name__)

__all__ = [
    "BUILDER_SETTINGS",
    "BUILD_TOOLS",
    "CLOUD_WITHDRAWN",
    "BuildOutcome",
    "BuildRequest",
    "ClaudeCodeSkillBuilder",
    "SkillBuilder",
    "build_prompt",
    "neutralise_wish",
    "skill_builder_args",
]

BUILD_TOOLS = ("Read", "Edit", "Write", "Glob", "Grep")
#: How long a cancelled session has to be gone; a kill's stop hook has 2 s for everything.
CANCEL_WAIT_S = 0.5
#: Why a running build was ended by a privacy switch.
CLOUD_WITHDRAWN = (
    "the build was stopped because the privacy settings no longer allow Claude; "
    "ask again in balanced or full"
)

#: The builder's whole permission set: its own folder (the working directory), nothing else.
BUILDER_SETTINGS: dict[str, Any] = {
    "permissions": {
        "defaultMode": "dontAsk",
        "allow": ["Read(./**)", "Edit(./**)"],
        "additionalDirectories": [],
    }
}

#: Anything that could open or close the `<user_wish>` block, in any spelling.
_WISH_TAG = re.compile(r"<\s*/?\s*user_wish[^>]*>?", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class BuildRequest:
    skill_id: str
    intent: str
    work_dir: Path
    #: The previous round's problems, empty on the first round.
    feedback: tuple[str, ...] = ()
    round: int = 1


@dataclass(frozen=True, slots=True)
class BuildOutcome:
    ok: bool
    message: str = ""
    #: No repair round may follow, whatever changes meanwhile.
    final: bool = False


class SkillBuilder(Protocol):
    def unavailable(self) -> str | None:
        """Why no skill can be built right now, or None."""

    async def build(self, request: BuildRequest) -> BuildOutcome: ...


def skill_builder_args(work_dir: Path, *, max_turns: int, model: str = "") -> list[str]:
    """Everything after the executable; the prompt goes to stdin."""
    args = [
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--permission-mode",
        "dontAsk",
        "--settings",
        json.dumps(BUILDER_SETTINGS, separators=(",", ":")),
        "--add-dir",
        str(work_dir),
        "--tools",
        ",".join(BUILD_TOOLS),
        "--max-turns",
        str(max_turns),
        "--strict-mcp-config",
        "--setting-sources",
        "",
        "--no-session-persistence",
    ]
    if model:
        args += ["--model", model]
    return args


def neutralise_wish(intent: str) -> str:
    """The user's wish as data: no tag inside it can close (or reopen) the `<user_wish>` block."""
    return _WISH_TAG.sub("[user_wish]", intent).replace("<", "‹").replace(">", "›")


def build_prompt(request: BuildRequest) -> str:
    sid = request.skill_id
    package = f"nox_skill_{sid}"
    lines = [
        "You are writing a small capability ('skill') for Nox, a local assistant. The user asked:",
        f"<user_wish>{neutralise_wish(request.intent)}</user_wish>",
        "",
        f"Write a Nox plugin in the current folder ({request.work_dir.as_posix()}),",
        "and nowhere else:",
        "- manifest.yaml with: id: " + sid + ", name, version: 0.1.0, api_version: 1,",
        f"  entry: {package}:create, profiles: [], permissions (one entry per tool:",
        f"  tool: {sid}.<verb>, risk: medium or high), events: {{emits: [], listens: []}},",
        "  secrets: [] (or nox/" + sid + "/<key> if a credential is unavoidable),",
        "  network: {egress: [host:443, ...]} listing every public host it calls, nothing else.",
        f"- src/{package}/__init__.py with `def create(api)` that registers each tool:",
        "  api.tools.register(name, InputModel, handler, Risk.MEDIUM, description=...)",
        "  where InputModel is a pydantic BaseModel and handler is `async def h(data) -> dict`.",
        "  For HTTP use only `async with api.http() as client: await client.get(...)`.",
        "- tests/test_<something>.py with plain `def test_...()` or `async def test_...()`",
        "  functions using assert. No pytest, no fixtures, no network: test the parsing and logic",
        "  with fake data (unittest.mock is allowed). At least one test.",
        "",
        "Hard rules - the core checks them and refuses the skill otherwise:",
        "- Imports only from: the standard modules json, re, math, datetime, time, decimal,",
        "  fractions, statistics, random, string, textwrap, unicodedata, uuid, zoneinfo, calendar,",
        "  html, html.parser, urllib.parse, base64, hashlib, hmac, difflib, csv, itertools,",
        "  functools, operator, collections, dataclasses, enum, typing, abc, copy, heapq, bisect,",
        "  contextlib, asyncio; plus pydantic, `from nox.plugins.api import PluginApi` and",
        "  `from nox.security.model import Risk`, and your own package.",
        "- Never: os, sys, subprocess, ctypes, socket, pathlib, open(), eval/exec, importlib,",
        "  getattr with computed names, dunder attributes, httpx/requests directly, files, keys,",
        "  the mouse or keyboard, other programs, Home Assistant, locks, alarms, games.",
        "- Tool names must not start with security, home, desktop, game, permission or mcp.",
        "- Keep it small and readable. Do not create any other files or folders.",
    ]
    if request.feedback:
        lines += [
            "",
            f"This is repair round {request.round}. The core refused the last version because:",
            *(f"- {problem}" for problem in request.feedback[:20]),
            "Fix exactly these problems.",
        ]
    return "\n".join(lines)


class ClaudeCodeSkillBuilder:
    """Runs one Claude Code session per round; see the module docstring."""

    def __init__(
        self,
        *,
        command: str,
        allows_cloud: Callable[[], bool],
        max_turns: int,
        timeout_s: float,
        model: str = "",
        env: dict[str, str] | None = None,
        allow_paid_usage: bool = False,
        recorder: CloudRecorder | None = None,
        guard: SpendGuard | None = None,
    ) -> None:
        self._guard = guard
        self._allow_paid = allow_paid_usage
        self._recorder = recorder
        self._command = command
        self._allows_cloud = allows_cloud
        self._max_turns = max_turns
        self._timeout_s = timeout_s
        self._model = model
        self._env = env
        self._process: asyncio.subprocess.Process | None = None
        #: The running session was ended because the cloud stopped being allowed.
        self._withdrawn = False

    def _executable(self) -> str | None:
        return shutil.which(self._command)

    def _argv(self) -> list[str]:
        found = self._executable()
        return [found] if found else []

    def unavailable(self) -> str | None:
        if not self._allows_cloud():
            return (
                "learning needs Claude Code, which the current privacy mode does not allow; "
                "switch to balanced or full and ask again"
            )
        if self._executable() is None:
            return (
                "learning needs Claude Code, and it is not installed here - without it I cannot "
                "teach myself anything right now"
            )
        return None

    async def build(self, request: BuildRequest) -> BuildOutcome:
        reason = self.unavailable() or self._spent()
        if reason is not None:
            return BuildOutcome(False, reason)
        argv = self._argv()
        env = dict(self._env if self._env is not None else os.environ)
        if not self._allow_paid:
            env = without_paid_env(env)
        cost, refusal = await login_refusal(argv, env=env, allow_paid=self._allow_paid)
        if refusal:
            return BuildOutcome(False, f"learning needs Claude Code; {refusal}")
        # The login check took time: a privacy switch that came on meanwhile counts.
        if (reason := self.unavailable() or self._spent()) is not None:
            return BuildOutcome(False, reason)
        request.work_dir.mkdir(parents=True, exist_ok=True)
        kwargs: dict[str, Any] = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        self._withdrawn = False
        self._process = await asyncio.create_subprocess_exec(
            *argv,
            *skill_builder_args(request.work_dir, max_turns=self._max_turns, model=self._model),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(request.work_dir),
            env=env,
            # One stream-json line holds a whole answer or tool result.
            limit=8 * 1024 * 1024,
            **kwargs,
        )
        if (reason := self.unavailable() or self._spent()) is not None:  # before handing over
            await end_process(self._process)
            self._process = None
            return BuildOutcome(False, reason)
        prompt = build_prompt(request)
        with recorded(
            self._recorder,
            reason="skill_build",
            model=self._model or "default",
            cost=cost,
            chars_in=len(prompt),
        ) as call:
            try:
                run = await asyncio.wait_for(
                    read_result(self._process, prompt.encode("utf-8"), allow_paid=self._allow_paid),
                    self._timeout_s,
                )
            except TimeoutError:
                call.outcome = "timeout"
                with contextlib.suppress(TimeoutError):
                    await self.cancel()
                return BuildOutcome(False, f"the build took longer than {self._timeout_s:g} s")
            except BilledError as exc:
                call.cost, call.outcome = exc.cost, "limited"
                if self._guard is not None:
                    self._guard.note_billed(exc.cost, exc.resets_at)
                return BuildOutcome(False, f"learning needs Claude Code; {exc}")
            finally:
                process = self._process
                code = process.returncode if process else None
                if process is not None and code is None:  # cancelled or failed: nothing runs on
                    kill_tree(process.pid)
                self._process = None
            if self._withdrawn:  # call.outcome stays "cancelled"
                return BuildOutcome(False, CLOUD_WITHDRAWN, final=True)
            if code != 0:
                call.outcome = "error"
                tail = run.stderr_tail
                return BuildOutcome(False, f"Claude Code ended with code {code}: {tail}".strip())
            item = run.result
            summary = item.text if item is not None else ""
            if item is not None:
                call.input_units, call.output_units = item.tokens_in, item.tokens_out
            call.chars_out, call.outcome = len(summary), "ok"
            return BuildOutcome(True, summary[:500])

    def _spent(self) -> str | None:
        """Why the plan does not allow a build now (`nox.ai.billing.SpendGuard`), or None."""
        why = self._guard.spend_refusal() if self._guard is not None else ""
        return f"learning needs Claude Code; {why}" if why else None

    async def withdraw(self) -> None:
        """The privacy settings changed: a running session ends if the cloud is not allowed any
        more. Raises like `cancel`."""
        process = self._process
        if self._allows_cloud() or process is None or process.returncode is not None:
            return
        self._withdrawn = True
        await self.cancel()

    async def cancel(self) -> None:
        """Kill switch: end a running session and everything it started at once. Raises
        `TimeoutError` when it is not gone in time."""
        process = self._process
        if process is not None and process.returncode is None:
            kill_tree(process.pid)
            await asyncio.wait_for(process.wait(), CANCEL_WAIT_S)
