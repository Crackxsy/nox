"""The capability catalogue against a real core: real profiles, real permission engine.

The unit tests use a stand-in engine, which is right for testing what the report *says* and exactly
the shape that cannot notice a catalogue nobody can reach. Nox has been bitten by that: every
preset step came back `permission.denied` for a week of unit-test green, because no profile had a
rule for the agent the steps ran under.

So this file asks the awkward question about the catalogue itself - can the model actually call it,
in every profile the user can switch to? A self-description that is refused in the offline profile
is worse than none, because that is precisely when the user needs to hear what is still possible.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from nox.ai.tooluse import SENTINEL, render_offer
from nox.app import DEFAULTS_PATH, NoxCore
from nox.capabilities.catalog import stale_gaps
from nox.capabilities.gaps import CURATED_GAPS
from nox.capabilities.model import GapReason
from nox.core.config import load_config
from nox.ipc.dispatch import RequestContext
from nox.ipc.protocol import Envelope, Kind, Source
from nox.security.model import Decision, PermissionRequest
from nox.tools.effects import TOOL_EFFECTS
from tests._ports import free_port_base


def _config(tmp_path: Path, **extra: Any) -> Any:
    base = free_port_base()
    (tmp_path / "vault").mkdir()
    overrides = {
        "paths": {
            "data_dir": str(tmp_path / "data"),
            "vault_dir": str(tmp_path / "vault"),
            "index_dir": str(tmp_path / "index"),
            "database_dir": str(tmp_path / "db"),
            "cache_dir": str(tmp_path / "cache"),
            "backups_dir": str(tmp_path / "backups"),
            "runtime_dir": str(tmp_path / "runtime"),
            "logs_dir": str(tmp_path / "logs"),
        },
        "ipc": {"port": base, "http_port": base + 1},
        "privacy": {"mode": "balanced"},
        "security": {"profile": "companion"},
        "health": {"check_interval_s": 3600},
        "logging": {"level": "WARNING"},
        # Nothing enabled: the plugins are all present on disk, so this is the state the catalogue
        # has to describe as "installed, switched off" rather than as absent.
        "plugins": {"enabled": []},
    }
    overrides.update(extra)
    return load_config(DEFAULTS_PATH, None, None, overrides)


@pytest.fixture
async def core(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    user_config = tmp_path / "user.yaml"
    user_config.write_text(yaml.safe_dump({}), encoding="utf-8")
    monkeypatch.setenv("NOX_USER_CONFIG", str(user_config))
    monkeypatch.setenv("NOX_CONFIG_DEFAULTS", str(DEFAULTS_PATH))

    instance = NoxCore(_config(tmp_path), voice=False)
    await asyncio.wait_for(instance.start(), timeout=60)
    try:
        yield instance
    finally:
        await asyncio.wait_for(instance.stop(), timeout=30)


def _ctx(role: str = "dashboard") -> RequestContext:
    return RequestContext(
        client_id=f"{role}:1",
        role=role,
        request=Envelope(
            kind=Kind.REQUEST, name="capabilities.report", src=Source(role=role, id="1")
        ),
    )


async def _request(core: NoxCore, request: str, /, **arguments: Any) -> dict[str, Any]:
    """Invoke one registered IPC request the way the dispatcher does."""
    registration = core.registry.get(request)
    assert registration is not None, f"{request} is not registered"
    return await registration.handler(_ctx(), registration.payload_model(**arguments))


async def _as_model(core: NoxCore, tool: str, /, **arguments: Any) -> Any:
    """Call a tool the way the model does - through the executor, permission check and all.

    Positional-only on purpose: `capabilities.check` takes an argument called `name`, and a keyword
    parameter of that name here would collide with it.
    """
    return await core.tool_executor.call(
        agent="companion", name=tool, arguments=arguments, mode="companion"
    )


# ---- the wiring ------------------------------------------------------------------------------


async def test_the_extension_is_installed(core: NoxCore) -> None:
    assert "capabilities" in core.extensions


async def test_no_curated_gap_names_a_tool_this_core_really_has(core: NoxCore) -> None:
    """The unit test checks the table against a toy registry; this is the registry the model is
    offered, with every extension installed. A row left behind there is a wrong "I cannot"."""
    assert stale_gaps(core.tool_registry) == []
    assert "view.show" in core.tool_registry.names()  # what the old `view.render` row denied


async def test_the_boundaries_stay_boundaries_and_are_never_registered_as_tools(
    core: NoxCore,
) -> None:
    forbidden = {gap.name for gap in CURATED_GAPS if gap.reason is GapReason.FORBIDDEN}

    assert forbidden == {"home.lock", "game.input"}
    for name in core.tool_registry.names():
        assert not any(name == gap or name.startswith(f"{gap}.") for gap in forbidden), name


async def test_every_tool_says_what_it_does_to_data(core: NoxCore) -> None:
    """A tool nobody described counts as the stricter case, which refuses it in private mode."""
    missing = [
        name
        for name in core.tool_registry.names()
        if name not in TOOL_EFFECTS and not name.startswith("mcp.")
    ]
    assert missing == []


async def test_the_model_can_see_the_capability_tools(core: NoxCore) -> None:
    names = core.tool_registry.names()

    for expected in ("capabilities.list", "capabilities.check"):
        assert expected in names, f"{expected} is not in the registry the model is offered"


async def test_the_model_really_gets_an_answer(core: NoxCore) -> None:
    """Registered is not the same as callable - the permission check sits in between."""
    result = await _as_model(core, "capabilities.list")

    assert result.ok, result.error
    assert result.decision == Decision.ALLOW.value
    assert result.data is not None and result.data["usable"]


async def test_every_profile_lets_nox_describe_itself(core: NoxCore) -> None:
    """A self-description refused in the offline profile is worse than none.

    That is exactly the moment the user needs to hear what is still possible, and it is the moment
    a profile written as a whitelist would quietly take it away.
    """
    available = core.security.profiles.available()
    assert len(available) >= 5, available
    refused: list[str] = []

    for profile_id in available:
        core.security.engine.set_profile(profile_id, by="test")
        result = await _as_model(core, "capabilities.list")
        if not result.ok:
            refused.append(f"{profile_id}: {result.error}")
    core.security.engine.set_profile("companion", by="test")

    assert refused == []


async def test_the_dashboard_gets_the_full_report(core: NoxCore) -> None:
    payload = await _request(core, "capabilities.report")

    assert payload["profile"] == "companion"
    assert payload["privacy_mode"] == "balanced"
    # The dashboard draws a page, so it needs the descriptions the tool summary leaves out.
    assert all(entry["description"] for entry in payload["capabilities"])


# ---- what it says ----------------------------------------------------------------------------


async def test_the_catalogue_lists_itself(core: NoxCore) -> None:
    """If Nox cannot see its own catalogue, nothing it says about itself can be checked."""
    result = await _as_model(core, "capabilities.list")

    assert "capabilities.check" in result.data["usable"]


async def test_the_report_follows_the_profile_it_was_taken_under(core: NoxCore) -> None:
    core.security.engine.set_profile("offline", by="test")
    try:
        payload = await _request(core, "capabilities.report")
    finally:
        core.security.engine.set_profile("companion", by="test")

    assert payload["profile"] == "offline"


async def test_a_plugin_that_is_switched_off_is_reported_as_such(core: NoxCore) -> None:
    """Nine plugins sit on disk and none is enabled. "Absent" would be the wrong word for that."""
    payload = await _request(core, "capabilities.report")
    disabled = {gap["name"] for gap in payload["gaps"] if gap["reason"] == "disabled"}

    assert "home.*" in disabled, sorted(disabled)


async def test_what_nox_cannot_do_reaches_the_model(core: NoxCore) -> None:
    result = await _as_model(core, "capabilities.list")
    missing = {gap["name"]: gap["why"] for gap in result.data["missing"]}

    # `desktop.software_install` and `desktop.input_send` shipped; a gap that is still open:
    assert missing["desktop.audio"] == "missing"
    # The two boundaries, and they must not read like backlog items.
    assert missing["game.input"] == "forbidden"
    assert missing["home.lock"] == "forbidden"


async def test_checking_one_thing_names_the_rule_that_decided(core: NoxCore) -> None:
    result = await _as_model(core, "capabilities.check", name="capabilities.list")

    assert result.data["known"] and result.data["possible"]
    assert result.data["rule"], "an answer nobody can trace to a rule cannot be argued with"


# ---- tools in a conversation -------------------------------------------------------------------


async def test_the_orchestrator_got_a_tool_loop(core: NoxCore) -> None:
    """Everything reachable from the dashboard has to be reachable by saying it."""
    assert core.orchestrator is not None
    assert core.orchestrator.tool_loop is not None


def _sentinel_section(core: NoxCore) -> str:
    """What a local model without native tool support reads: the offer as text, plus caveats."""
    loop = core.orchestrator.tool_loop
    turn = loop.begin("budget")
    return "\n\n".join(p for p in (render_offer(turn.definitions()), loop.caveats()) if p)


async def test_the_offer_is_what_the_model_may_actually_call(core: NoxCore) -> None:
    """The presets bug in one sentence: offered under one agent, carried out as another.

    So this walks the whole offer and asks the real permission engine about each entry under the
    agent the gate will use. Anything the model is told about must survive that check.
    """
    gate = core.orchestrator.tool_loop
    offered = gate.offer()
    assert offered, "a companion profile with nothing usable would be a broken installation"

    refused = []
    for tool in offered:
        name, _, action = tool.name.partition(".")
        spec = core.tool_registry.get(tool.name)
        assert spec is not None, f"{tool.name} is offered but not registered"
        decided = core.security.engine.preview(
            PermissionRequest(
                agent="companion", tool=name, action=action, mode="companion", risk=spec.risk
            )
        )
        if decided.decision is Decision.DENY:
            refused.append(f"{tool.name} ({decided.rule_id})")

    assert refused == []


async def test_a_tool_that_asks_first_is_offered_and_marked(core: NoxCore) -> None:
    """Hiding it would take the decision away from the person the dialog is for."""
    gate = core.orchestrator.tool_loop
    marked = [tool.name for tool in gate.offer() if tool.asks_first]

    assert marked, "some tool in the companion profile must need a confirmation"


async def test_the_prompt_section_names_the_protocol_once(core: NoxCore) -> None:
    section = _sentinel_section(core)

    assert section.count(SENTINEL) == 1
    assert "capabilities.check" in section


async def test_the_offer_stays_within_its_budget(core: NoxCore) -> None:
    """The section rides along on every tool-enabled turn, so its size is a latency decision.

    Two bounds, because they catch different mistakes. The total is a budget: 6000 characters
    is about 1500 tokens, affordable for a cloud model and already noticeable for the small
    local one Nox falls back to. The average per tool is the more useful canary - it fails when
    a single tool arrives with a paragraph of description, which the total would hide for a
    while.

    Measured as features landed: 26 tools / 3668 characters, then 30 / 4110, 43 / 5591, now 44 /
    5888, then 50 / 7447 with the "not available right now" list under the offer - roughly
    1800 tokens a turn. An earlier version of this docstring said the answer at
    this point was a relevance filter. Designing one changed that: the tool names and descriptions
    are English and the user writes German, so lexical relevance misses `home.light` for "mach das
    Licht an" and a filter that misses *hides a capability*, which is a worse failure than a long
    prompt. Doing it properly means German and English trigger words supplied per tool at
    registration - a deliberate design step, not something to squeeze in behind a number.

    So the budget was 8000 and the reason is written down. The hands wave adds its tools in three
    pull requests - shell, web, mic and consents (55 tools / about 8150 characters), browser and
    senses (63 / about 9200), then watchers, self-built skills and the computer-use switch (68 /
    about 10000). The budget is one value for the whole wave, sized for its final tool list:
    10500, for the same reason, until per-tool trigger words exist. Follow-up: trim the tool
    descriptions and load the long ones lazily, then lower it again. The per-tool average below is
    what still catches the mistake this test is really for: one tool arriving with a paragraph
    about itself.
    """
    section = _sentinel_section(core)
    offered = len(core.orchestrator.tool_loop.offer())
    print(f"\ntool offer: {offered} tools, {len(section)} characters")

    assert len(section) < 10500, f"{len(section)} characters is over the per-turn budget"
    assert len(section) / offered < 160, "some tool is describing itself at length"


@pytest.mark.skipif(sys.platform != "win32", reason="computer use exists on Windows only")
async def test_computer_use_is_not_offered_while_it_is_off(core: NoxCore) -> None:
    """Off by default: the model hears the setting, not a dialog that could never succeed."""
    assert core.config.desktop.computer_use.enabled is False
    offered = {tool.name for tool in core.orchestrator.tool_loop.offer()}
    assert not {n for n in offered if n.startswith("computer.")}
    core.config.desktop.computer_use.enabled = True
    try:
        offered = {tool.name for tool in core.orchestrator.tool_loop.offer()}
        assert "computer.session_start" in offered
    finally:
        core.config.desktop.computer_use.enabled = False
