"""Which media session the Windows script acts on, run by the real PowerShell over fake
sessions: nothing on this machine is asked, played or paused."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys

import pytest

from nox.node.device.tools import _powershell
from nox.node.device.world import media

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")

_FAKES = r"""$ErrorActionPreference='Stop'
$a=$env:NOX_MEDIA_ACTION
function W($op,$t){$op}
function Session($id,$status){
$s=[pscustomobject]@{SourceAppUserModelId=$id;status=$status}
$s|Add-Member ScriptMethod GetPlaybackInfo {[pscustomobject]@{PlaybackStatus=$this.status}}
$s|Add-Member ScriptMethod TryGetMediaPropertiesAsync {
[pscustomobject]@{Title=$this.SourceAppUserModelId;Artist='';AlbumTitle=''}}
foreach($n in 'Play','Pause','TogglePlayPause','SkipNext','SkipPrevious'){
$s|Add-Member ScriptMethod "Try${n}Async" ([scriptblock]::Create(
"[Console]::Out.WriteLine('$n '+`$this.SourceAppUserModelId);`$true"))}
$s}
$all=@($env:NOX_TEST_SESSIONS -split ';'|Where-Object{$_}|ForEach-Object{
$p=$_ -split '=';Session $p[0] $p[1]})
$mgr=[pscustomobject]@{}
$mgr|Add-Member ScriptMethod GetSessions {,$all}
$mgr|Add-Member ScriptMethod GetCurrentSession {if($all.Count){$all[0]}}
"""


def _run(action: str, sessions: str) -> tuple[int, str]:
    """The sessions as `id=Status;...`; the first is the system's "current" one."""
    env = {**os.environ, "NOX_MEDIA_ACTION": action, "NOX_TEST_SESSIONS": sessions}
    done = subprocess.run(
        [str(_powershell()), "-NoProfile", "-NonInteractive", "-Command", _FAKES + media._SESSIONS],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        creationflags=subprocess.CREATE_NO_WINDOW,  # type: ignore[attr-defined,unused-ignore]
    )
    return done.returncode, done.stdout.strip()


@pytest.mark.parametrize(("action", "verb"), [("pause", "Pause"), ("next", "SkipNext")])
def test_the_session_that_plays_wins_over_the_current_one(action: str, verb: str) -> None:
    assert _run(action, "video=Paused;music=Playing") == (0, f"{verb} music")


def test_the_current_session_wins_when_it_plays_or_nothing_does() -> None:
    assert _run("pause", "video=Playing;music=Playing") == (0, "Pause video")
    assert _run("play", "video=Paused;music=Paused") == (0, "Play video")


def test_nothing_is_paused_when_nothing_plays() -> None:
    assert _run("pause", "video=Paused;music=Stopped") == (6, "")
    assert _run("pause", "") == (3, "")


def test_now_playing_names_the_session_that_plays() -> None:
    code, out = _run("now", "video=Paused;music=Playing")

    assert code == 0
    assert json.loads(base64.b64decode(out))["title"] == "music"


async def test_nothing_to_pause_is_not_a_success() -> None:
    async def runner(_argv: list[str], _env: dict[str, str]) -> tuple[int, str]:
        return 6, ""

    player = media.PlatformMedia(runner=runner, platform="win32")

    assert await player.control("pause", None) == {
        "ok": False,
        "error": "nothing_playing",
        "action": "pause",
    }
