"""`nox-node unpair`: a PC that is taken out of use signs off at home and drops its key."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest

from nox.lan.tls import TlsMaterial
from nox.node.device.cli.leave import unpair
from nox.node.device.home import NodeHome, NodeIdentity
from nox.node.hub.listener import NodeListener
from nox.node.hub.pairing import NodePairing
from tests.unit.node.support import (
    PairedNode,
    client_context,
    greet,
    key_pem,
    open_node,
    pair_node,
    recv_until,
)

REPO = Path(__file__).resolve().parents[3]


def _paired_home(tmp_path: Path, tls: TlsMaterial, node: PairedNode, port: int) -> NodeHome:
    home = NodeHome(tmp_path / "node-home")
    home.ensure()
    home.key_file.write_bytes(key_pem(node.key))
    home.save_pairing(
        NodeIdentity(
            node_id=node.node_id,
            name="Laptop",
            core_host="127.0.0.1",
            core_port=47843,
            node_port=port,
            ca_fingerprint=tls.fingerprint.replace(":", "").lower(),
            paired_at=datetime.now(UTC),
        ),
        cert_pem=node.cert_pem,
        ca_pem=tls.ca_file.read_text(),
    )
    return home


async def test_a_node_may_remove_itself(
    listener: NodeListener, pairing: NodePairing, tls: TlsMaterial, tmp_path: Path
) -> None:
    node = await pair_node(pairing, tmp_path)
    ws = await open_node(listener, client_context(tls, node))
    await greet(ws)
    await ws.send('{"jsonrpc": "2.0", "id": 2, "method": "nox/leave"}')
    await recv_until(ws, lambda m: m.get("method") == "nox/revoked")
    device = pairing.get(node.node_id)
    assert device is not None and device.revoked
    await ws.close()


async def test_unpair_signs_off_and_drops_the_key(
    listener: NodeListener, pairing: NodePairing, tls: TlsMaterial, tmp_path: Path
) -> None:
    node = await pair_node(pairing, tmp_path)
    home = _paired_home(tmp_path, tls, node, listener.port)
    said = await asyncio.to_thread(unpair, home, secrets=None)
    device = pairing.get(node.node_id)
    assert device is not None and device.revoked
    assert not home.key_file.exists() and not home.identity_file.exists()
    assert "removed" in said.lower() or "abgemeldet" in said.lower()


async def test_without_the_home_pc_the_key_goes_and_the_rest_is_said(
    pairing: NodePairing, tls: TlsMaterial, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOX_LANG", "en")
    node = await pair_node(pairing, tmp_path)
    home = _paired_home(tmp_path, tls, node, 1)  # nothing listens there
    said = await asyncio.to_thread(unpair, home, secrets=None)
    assert not home.key_file.exists() and not home.identity_file.exists()
    assert "Devices" in said


def test_unpair_of_a_device_that_is_not_paired_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOX_LANG", "en")
    assert unpair(NodeHome(tmp_path / "empty"), secrets=None) == "Not paired."


def test_uninstalling_a_node_offers_to_sign_off() -> None:
    script = (REPO / "installer" / "nox.iss").read_text(encoding="utf-8-sig")
    procedure = script.split("procedure OfferNodeUnpair();", 1)[1].split("\nend;", 1)[0]
    assert "UninstallSilent() or RunsElevated()" in procedure  # as with the data: ask, never run up
    assert "{localappdata}\\Nox\\node\\node.json" in procedure
    assert "RunNox('nox.cli node unpair'" in procedure
    uninstall = script.split("procedure CurUninstallStepChanged", 1)[1]
    assert "OfferNodeUnpair();" in uninstall
    for language in ("english", "german"):
        assert f"{language}.NodeUnpairAsk=" in script
