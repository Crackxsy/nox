"""A local server reaches the hosts its entry names, on the ports it names, and nothing else."""

from __future__ import annotations

import types
from pathlib import Path

import pytest

from nox.core.config.hands import McpServerConfig
from nox.mcp.launch import SandboxLauncher
from nox.mcp.policy import fingerprint
from nox.sandbox.model import EgressDecl, Limits
from tests.unit.mcp.test_sandbox_adapters import FakeSandbox


async def _egress(tmp_path: Path, network: bool, hosts: list[str]) -> EgressDecl:
    sandbox = FakeSandbox()
    module = types.SimpleNamespace(EgressDecl=EgressDecl, Limits=Limits)
    await SandboxLauncher(sandbox, module).launch(
        ["srv"], cwd=tmp_path, env={}, network=network, server_id="srv", hosts=hosts
    )
    egress = sandbox.runs[0]["egress"]
    assert isinstance(egress, EgressDecl)
    return egress


async def test_a_listed_host_without_a_port_means_https(tmp_path: Path) -> None:
    egress = await _egress(
        tmp_path, True, ["API.Example.org", "data.example.net:8443", "*.cdn.example.com"]
    )
    assert egress.hosts == (
        "api.example.org:443",
        "data.example.net:8443",
        "*.cdn.example.com:443",
    )


@pytest.mark.parametrize(
    "entry", ["*", "*:443", "*.org", "example.org:*", "", "none", "a b.example.org", "x*.de"]
)
async def test_an_entry_that_names_no_single_target_opens_nothing(
    tmp_path: Path, entry: str
) -> None:
    assert await _egress(tmp_path, True, [entry]) == EgressDecl()


async def test_no_list_means_no_network(tmp_path: Path) -> None:
    assert await _egress(tmp_path, True, []) == EgressDecl()


async def test_a_server_declared_offline_stays_offline(tmp_path: Path) -> None:
    assert await _egress(tmp_path, False, ["example.org"]) == EgressDecl()


def test_changing_the_list_asks_for_a_new_approval() -> None:
    plain = McpServerConfig(id="srv", command=["srv"])
    listed = plain.model_copy(update={"hosts": ["example.org"]})
    assert plain.hosts == []
    assert fingerprint(listed) != fingerprint(plain)
    assert fingerprint(listed) != fingerprint(plain.model_copy(update={"hosts": ["example.net"]}))
