"""The user's own privacy zones hold on a node too: the core tells it before anything is typed or
clicked there, and sends nothing where it cannot. Fakes only - no real input, no network."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nox.mcp.client import McpClientError
from nox.node.device.agent.node_agent import NodeAgent
from nox.node.device.gate import NodeGate
from nox.node.device.home import NodeHome
from nox.node.device.keystore import NodeKeyStore
from nox.node.device.tools import default_tools
from nox.node.device.world.catalogue import world_tools
from nox.node.hub.install.control import binds_sessions
from nox.node.hub.install.zones import own_zones, send_zones
from nox.node.wire import protocol as p
from nox.node.wire.manifest import NodeManifest
from tests.unit.node.support_sessions import LAPTOP, device_world, route_call, routed_specs
from tests.unit.node.test_agent import FakeNotifier

START = {"purpose": "Liste ordnen", "program": "notepad.exe"}


async def _run(tools: dict[str, Any], name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    tool = tools[name]
    result: dict[str, Any] = await tool.handler(tool.args.model_validate(arguments))
    return result


# ---- the node ------------------------------------------------------------------------------------


async def test_a_zone_the_core_told_the_node_stops_mouse_and_keys() -> None:
    world, seen = device_world()
    assert world.add_zones(["Dry run"]) is True  # a word of the window's title
    tools = world_tools(world)
    assert (await _run(tools, "computer.session_start", START))["ok"]

    for name, arguments in (
        ("computer.keys", {"combo": "tab"}),
        ("computer.pointer", {"action": "click"}),
    ):
        answer = await _run(tools, name, arguments)
        assert answer["ok"] is False and "privacy zone" in answer["error"]
    assert seen["sender"].events == []


async def test_a_zone_the_core_told_the_node_stops_typing(monkeypatch: pytest.MonkeyPatch) -> None:
    world, _seen = device_world()
    world_tools(world)
    computer = world.computer
    # A window of some other program: not Nox's, no terminal.
    monkeypatch.setattr(computer, "_process_name", lambda _pid: "notepad.exe")
    monkeypatch.setattr(computer, "_nox_process", lambda _pid: False)
    monkeypatch.setattr(computer, "_terminal_nox", None)
    monkeypatch.setattr(computer, "_runs_shell", lambda _pid: False)

    assert computer.typing_refusal(5, "Notizen - Editor") is None
    world.add_zones(["Notizen"])
    assert "privacy zone" in (computer.typing_refusal(5, "Notizen - Editor") or "")


def test_zones_only_add_up_and_too_many_are_not_accepted() -> None:
    world, _ = device_world()
    assert world.add_zones(["Beispielbuch"]) and world.add_zones([])
    assert world.extra_zones == {"Beispielbuch"}
    assert world.add_zones([f"wort-{n}" for n in range(600)]) is False


class _Socket:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))


@pytest.mark.parametrize(
    ("params", "accepted", "told"),
    [
        ({"add": ["Beispielbuch"]}, True, True),
        ({"add": [7]}, True, False),
        ({"add": ["x"]}, False, True),
    ],
)
async def test_the_node_answers_ok_only_for_zones_it_holds(
    tmp_path: Path, params: dict[str, Any], accepted: bool, told: bool
) -> None:
    gate = NodeGate(default_tools(FakeNotifier()), NodeManifest(), None)
    agent = NodeAgent(NodeHome(tmp_path / "h"), NodeKeyStore(tmp_path / "k", None), gate, None)
    received: list[list[str]] = []
    agent.on_zones = lambda zones: received.append(zones) or accepted
    socket = _Socket()

    message = {"jsonrpc": "2.0", "id": 5, "method": p.M_ZONES, "params": params}
    await agent._dispatch(socket, message)  # type: ignore[arg-type]

    assert bool(received) is told
    assert ("result" in socket.sent[0]) is (accepted and told)


# ---- the core ------------------------------------------------------------------------------------


def _config(*zones: str) -> Any:
    return SimpleNamespace(privacy=SimpleNamespace(zones=list(zones)))


def _session_to_node(sent: list[tuple[str, Any]], answer: Any) -> Any:
    class Client:
        async def request(self, method: str, params: Any, timeout_s: float = 0) -> Any:
            sent.append((method, params))
            if isinstance(answer, Exception):
                raise answer
            return answer

    return SimpleNamespace(client=Client(), device_id=LAPTOP)


async def test_only_the_users_own_zones_travel_the_shipped_ones_are_there_already() -> None:
    sent: list[tuple[str, Any]] = []
    session = _session_to_node(sent, {"ok": True})

    assert own_zones(_config("banking", "email")) == []
    assert await send_zones(_config("banking", "email"), session) is True
    assert sent == []
    assert await send_zones(_config("banking", "Beispielbuch"), session) is True
    assert sent == [("nox/zones", {"add": ["Beispielbuch"]})]
    assert p.M_ZONES in p.CORE_TO_NODE


@pytest.mark.parametrize("answer", [McpClientError("not supported"), TimeoutError(), {}])
async def test_a_node_that_does_not_take_the_zones_is_told_apart(answer: Any) -> None:
    session = _session_to_node([], answer)
    assert await send_zones(_config("Beispielbuch"), session) is False


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("computer.session_start", START),
        ("computer.pointer", {"action": "click"}),
        ("computer.keys", {"combo": "tab"}),
        ("desktop.type_text", {"title": "liste", "text": "hallo"}),
    ],
)
async def test_nothing_goes_to_a_node_that_could_not_be_told_the_zones(
    tmp_path: Path, name: str, arguments: dict[str, Any]
) -> None:
    calls: list[str] = []
    told: list[str] = []

    async def answer(entry: Any, tool: str, args: Any, **_kwargs: Any) -> dict[str, Any]:
        calls.append(tool)
        return {"device": "Laptop", "result": {"ok": True}}

    async def share(entry: Any) -> bool:
        told.append(entry.device_id)
        return False

    specs, *_ = routed_specs(tmp_path, None, answer, share_zones=share)
    result = await route_call(specs, name, arguments)

    assert result["ok"] is False and result["error"] == "privacy.zones_not_shared"
    assert calls == [] and told == [LAPTOP]


async def test_the_call_goes_out_once_the_node_holds_the_zones(tmp_path: Path) -> None:
    order: list[str] = []

    async def answer(entry: Any, tool: str, args: Any, **_kwargs: Any) -> dict[str, Any]:
        order.append(tool)
        return {"device": "Laptop", "result": {"ok": True}}

    async def share(_entry: Any) -> bool:
        order.append("zones")
        return True

    specs, *_ = routed_specs(tmp_path, None, answer, share_zones=share)
    result = await route_call(specs, "computer.keys", {"combo": "tab"})

    assert result.get("error") is None
    assert order == ["zones", "computer.keys"]


# ---- an older node that cannot bind a session ----------------------------------------------------


def test_this_release_says_that_it_binds_sessions_to_a_program() -> None:
    assert p.FEATURE_SESSION_PROGRAM in p.FEATURES


@pytest.mark.parametrize(
    ("features", "binds"), [(["session_program", "voice"], True), (["voice"], False), ([], False)]
)
def test_the_core_reads_it_from_the_nodes_hello(features: list[str], binds: bool) -> None:
    session = SimpleNamespace(hello=SimpleNamespace(features=features))
    assert binds_sessions(SimpleNamespace(session=session)) is binds  # type: ignore[arg-type]


async def test_an_older_node_is_told_to_update_before_anything_is_sent(tmp_path: Path) -> None:
    calls: list[str] = []

    async def answer(entry: Any, tool: str, args: Any, **_kwargs: Any) -> dict[str, Any]:
        calls.append(tool)
        return {"device": "Laptop", "result": {"ok": True}}

    specs, _registry, control, _granted = routed_specs(
        tmp_path, None, answer, binds_program=lambda _entry: False
    )
    result = await route_call(specs, "computer.session_start", START)

    assert result["ok"] is False and result["error"] == "node.update_required"
    assert "Nox auf dem PC" in result["detail"] and "aktualisieren" in result["detail"]
    assert calls == [] and not control.locked(LAPTOP)
