"""Shared by the privacy-guard tests: loading the scripts, throwaway git repositories and made-up
violations. The violations are assembled from pieces so that no test file trips the guard it
tests."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[3]

BACKSLASH = chr(92)
AT = "@"
#: One made-up violation per text rule.
HOME_PATH = "/home" + "/jdoe/notes"
WINDOWS_HOME = "C:" + BACKSLASH + "Users" + BACKSLASH + "jdoe"
DRIVE_PATH = "Q:" + "/Holiday Pictures"
LAN_ADDRESS = "192.168" + ".77.12"
MAIL = "j.doe" + AT + "mail-provider.de"
#: What a commit may and may not be signed with.
NOREPLY = "1234+someone" + AT + "users.noreply.github.com"
PRIVATE_MAIL = "jdoe" + AT + "mail-provider.de"


def load_script(relative: str) -> ModuleType:
    """The script as a module, once per test process (the scripts import each other by name)."""
    name = Path(relative).stem
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / relative)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class Repo:
    """A repository of its own, untouched by the machine's git configuration and hooks."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.env = {
            **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Alex",
            "GIT_AUTHOR_EMAIL": NOREPLY,
            "GIT_COMMITTER_NAME": "Alex",
            "GIT_COMMITTER_EMAIL": NOREPLY,
        }
        path.mkdir(parents=True, exist_ok=True)
        self.git("init", "-q", "-b", "develop")
        self.git("config", "core.autocrlf", "false")

    def git(self, *args: str, **env: str) -> str:
        done = subprocess.run(  # noqa: S603 - git, with arguments this test wrote
            ["git", *args],  # noqa: S607
            cwd=self.path,
            env={**self.env, **env},
            check=True,
            capture_output=True,
        )
        return done.stdout.decode("utf-8").strip()

    def write(self, name: str, text: str) -> None:
        target = self.path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
        self.git("add", "--", name)

    def commit(self, message: str = "change", **env: str) -> str:
        self.git("commit", "-q", "--allow-empty", "-m", message, **env)
        return self.git("rev-parse", "HEAD")
