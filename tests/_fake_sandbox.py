"""A stand-in for `nox.sandbox.Sandbox` in unit tests.

It runs the command directly - nothing is confined - behind the handle the real one returns, so a
test sees what the caller asks of the sandbox and what it does with the answer. The confinement
itself is tested against the real backends in `tests/unit/sandbox` and `tests/unit/extend`.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from nox.sandbox.model import EgressDecl, Guarantees, Limits
from nox.sandbox.process import ProcessIo, SandboxProcess
from nox.util.proc import kill_with_children


class StandInSandbox:
    def __init__(self, *, strong: bool = True) -> None:
        self.strong = strong
        #: One entry per start: argv, cwd, env, egress, limits and the files in cwd then.
        self.starts: list[dict[str, Any]] = []

    def guarantees(self) -> Guarantees:
        return Guarantees(
            backend="stand-in",
            confines_writes=True,
            confines_reads=self.strong,
            hides_secrets=self.strong,
            confines_network=self.strong,
        )

    async def start(
        self,
        argv: list[str],
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        egress: EgressDecl | None = None,
        limits: Limits | None = None,
        workload: str = "shell",
        **_more: Any,
    ) -> SandboxProcess:
        from pathlib import Path

        folder = Path(cwd) if cwd else None
        files = (
            sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
            if folder
            else []
        )
        self.starts.append(
            {
                "argv": list(argv),
                "cwd": folder,
                "env": env,
                "egress": egress,
                "limits": limits,
                "workload": workload,
                "files": files,
            }
        )
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        assert proc.stdin and proc.stdout and proc.stderr
        stdin = proc.stdin

        async def write_in(data: bytes) -> None:
            stdin.write(data)
            await stdin.drain()

        def close_in() -> None:
            with contextlib.suppress(OSError, RuntimeError):
                stdin.close()

        def kill() -> None:
            if proc.returncode is None:
                kill_with_children(proc)

        async def cleanup() -> None:
            close_in()

        limits = limits or Limits()
        return SandboxProcess(
            ProcessIo(
                pid=proc.pid,
                read_out=proc.stdout.read,
                read_err=proc.stderr.read,
                write_in=write_in,
                close_in=close_in,
                wait=proc.wait,
                kill=kill,
                cleanup=cleanup,
            ),
            max_message_bytes=limits.max_message_bytes,
            stderr_bytes=limits.max_output_bytes,
        )
