"""A node's browser: an element number means what it meant when the call arrived."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest

from nox.hands.browser import BrowserSession, BrowserSettings
from nox.node.device.agent import calls
from nox.node.device.agent.node_agent import NodeAgent
from nox.node.device.keystore import NodeKeyStore
from nox.sandbox.netguard import NetGuard
from tests.unit.hands.test_browser import FakeElement, FakePage, fake_resolver
from tests.unit.node.support import node_home
from tests.unit.node.support_sessions import device_world, world_gate, world_meta


class Ws:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, text: str) -> None:
        self.sent.append(text)


class Person:
    """Allows, after `meanwhile` happened."""

    available = True

    def __init__(self, meanwhile: Any) -> None:
        self.asked: list[str] = []
        self._meanwhile = meanwhile

    async def ask(self, text: str) -> str:
        self.asked.append(text)
        self._meanwhile()
        return "allow"


@pytest.mark.parametrize("listed_again", [False, True])
async def test_a_number_is_bound_before_the_person_at_the_node_is_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, listed_again: bool
) -> None:
    monkeypatch.setattr(calls, "MIN_DECISION_S", 0.0)
    session = BrowserSession(BrowserSettings, NetGuard(), resolver=fake_resolver)
    first, other = FakeElement(), FakeElement()
    session._page = FakePage()
    session._marks, session._listing = [(first, "Nachricht")], 1

    def meanwhile() -> None:
        if listed_again:
            session._marks, session._listing = [(other, "Löschen")], 2

    world, _ = device_world()
    world.browser = session
    gate, signer = world_gate(world, tmp_path)
    home = node_home(tmp_path)
    person = Person(meanwhile)
    agent = NodeAgent(home, NodeKeyStore(home.key_file, None), gate, None, confirmer=person)
    arguments = {"origin": "http://public.test", "selector": "1", "text": "hallo"}
    meta = world_meta(signer, "browser.type", arguments, "high")

    await agent._call(
        cast(Any, Ws()),
        1,
        {"name": "browser.type", "arguments": arguments, "_nox": meta.model_dump(mode="json")},
    )

    assert person.asked and "element:" not in person.asked[0]
    assert not other.acted
    assert bool(first.acted) is not listed_again
