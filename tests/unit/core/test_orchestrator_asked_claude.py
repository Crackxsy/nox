"""Claude asked for by name: the reason travels with the request, and Nox says when another model
answered instead."""

from __future__ import annotations

from nox.ai.base import AiRole
from tests.unit.fakes import make_orchestrator as make


async def test_asking_for_claude_and_getting_another_model_is_said() -> None:
    orch, _, router, _, _ = make()  # the fake router answers as a model that is not Claude
    await orch.start()

    turn = await orch.handle_text("Frag Claude, was er davon hält", speak=False)

    request = router.requests[0]
    assert request.role is AiRole.REASON and request.metadata["escalation"] == "asked_claude"
    assert turn.provider != "claude_code"
    assert "Claude habe ich nicht erreicht" in turn.response
    await orch.stop()


async def test_an_ordinary_turn_carries_no_reason_and_no_remark() -> None:
    orch, _, router, _, _ = make()
    await orch.start()

    turn = await orch.handle_text("Erzähl mir etwas", speak=False)

    assert router.requests[0].metadata.get("escalation", "") == ""
    assert "Claude" not in turn.response
    await orch.stop()
