"""No module opens a connection of its own unless it is listed here with a reason.

Outbound requests go through `nox.security.egress.EgressGuard`. A new direct client, socket or
downloader fails this test; adding it to the list is a reviewed decision.
"""

from __future__ import annotations

import ast
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[3] / "src" / "nox"

_HTTPX = (
    "Client AsyncClient HTTPTransport AsyncHTTPTransport get post put patch delete head "
    "options request stream"
)
OPENERS = frozenset(
    {f"httpx.{name}" for name in _HTTPX.split()}
    | {
        "urllib.request.urlopen",
        "urllib.request.urlretrieve",
        "urllib.request.build_opener",
        "requests.get",
        "requests.post",
        "requests.request",
        "requests.Session",
        "aiohttp.ClientSession",
        "http.client.HTTPConnection",
        "http.client.HTTPSConnection",
        "socket.socket",
        "socket.create_connection",
        "asyncio.open_connection",
        "websockets.connect",
        "websockets.asyncio.client.connect",
        "smtplib.SMTP",
        "smtplib.SMTP_SSL",
        "ftplib.FTP",
        "huggingface_hub.snapshot_download",
        "huggingface_hub.hf_hub_download",
    }
)

#: (file, what it opens): why that is not an unguarded way out of the machine.
ALLOWED: dict[tuple[str, str], str] = {
    ("security/egress.py", "httpx.AsyncClient"): "the guard itself",
    ("security/egress.py", "httpx.AsyncHTTPTransport"): "the guard itself",
    ("ai/providers/ollama.py", "httpx.AsyncClient"): "refuses every host but this machine",
    ("voice/models.py", "httpx.Client"): "every request and redirect asks the guard first",
    ("hands/web.py", "httpx.AsyncClient"): "guarded transports only",
    ("worker/stdio.py", "httpx.AsyncHTTPTransport"): "inner transport of a plugin's own guard",
    ("node/device/enroll.py", "httpx.AsyncClient"): "the paired core only, certificate pinned",
    ("node/device/overlay.py", "httpx.AsyncClient"): "the paired core only, certificate pinned",
    ("node/device/overlay.py", "socket.socket"): "local listener",
    ("ipc/http.py", "socket.socket"): "local listener",
    ("lan/tls.py", "socket.socket"): "asks the OS for the LAN address; sends nothing",
    ("pin_reset.py", "socket.create_connection"): "checks whether the local core runs",
    ("shell/supervisor_client.py", "socket.create_connection"): "local supervisor",
    ("supervisor/client.py", "asyncio.open_connection"): "local supervisor",
    ("sandbox/proxy.py", "asyncio.open_connection"): "the sandbox's own guard",
    ("sandbox/linux.py", "socket.socket"): "Unix socket of the sandbox proxy",
    ("sandbox/windows.py", "socket.socket"): "loopback isolation probe",
    ("sandbox/_egress_forwarder.py", "socket.socket"): "forwards into the sandbox proxy",
    ("stream/obs_ws.py", "websockets.connect"): "OBS control port, checked by its caller",
    ("ipc/client.py", "websockets.asyncio.client.connect"): "the core's local IPC",
    ("lan/app.py", "websockets.asyncio.client.connect"): "bridges to the loopback hub",
    ("node/device/agent/base.py", "websockets.asyncio.client.connect"): (
        "the paired core only, certificate pinned"
    ),
    ("node/device/cli/leave.py", "websockets.asyncio.client.connect"): (
        "the paired core only, certificate pinned"
    ),
    ("node/device/overlay.py", "websockets.asyncio.client.connect"): (
        "the paired core only, certificate pinned"
    ),
    ("node/device/update/fetch.py", "urllib.request.build_opener"): (
        "signed release files over HTTPS, on a node without a core's guard"
    ),
}


def _openers(tree: ast.AST) -> set[str]:
    names: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                names[alias.asname or top] = alias.name if alias.asname else top
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                names[alias.asname or alias.name] = f"{node.module}.{alias.name}"

    def dotted(node: ast.expr) -> str:
        if isinstance(node, ast.Name):
            return names.get(node.id, "")
        if isinstance(node, ast.Attribute):
            base = dotted(node.value)
            return f"{base}.{node.attr}" if base else ""
        return ""

    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            found.add(dotted(node.func))
        # A connector handed on without being called (`connector or websockets.connect`).
        if isinstance(node, ast.Name | ast.Attribute) and isinstance(node.ctx, ast.Load):
            name = dotted(node)
            if name.startswith("websockets.") and name.endswith(".connect"):
                found.add(name)
    return found & OPENERS


def test_every_way_out_is_listed() -> None:
    found = {
        (path.relative_to(SOURCE).as_posix(), name)
        for path in SOURCE.rglob("*.py")
        for name in _openers(ast.parse(path.read_text(encoding="utf-8")))
    }
    assert sorted(found - set(ALLOWED)) == [], "direct network access: go through EgressGuard"
    assert sorted(set(ALLOWED) - found) == [], "listed but gone: remove it from the list"


def test_the_check_sees_the_usual_spellings() -> None:
    source = (
        "import httpx, urllib.request\nimport socket as s\nfrom httpx import stream\n"
        "def f():\n    import websockets\n    httpx.Client()\n    urllib.request.urlopen('x')\n"
        "    s.socket()\n    stream('GET', 'x')\n    x = websockets.connect\n"
    )
    assert _openers(ast.parse(source)) == {
        "httpx.Client",
        "urllib.request.urlopen",
        "socket.socket",
        "httpx.stream",
        "websockets.connect",
    }
