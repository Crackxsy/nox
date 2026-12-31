"""OllamaProvider against httpx.MockTransport: health, chat, streaming, GPU policy, embeddings."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable

import httpx
import pytest

from nox.ai.base import AiRole
from nox.ai.config import OllamaConfig
from nox.ai.errors import ProviderError, ProviderTimeoutError, ProviderUnavailableError
from nox.ai.providers.ollama import OllamaProvider
from nox.core.events import HealthStatus

from .conftest import make_request

TAGS = {"models": [{"name": "llama3.2:3b"}, {"name": "nomic-embed-text:latest"}]}


class Recorder:
    """Collects requests and answers per path."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.routes: dict[str, Callable[[httpx.Request], httpx.Response]] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        route = self.routes.get(request.url.path)
        if route is None:
            return httpx.Response(404, json={"error": "not found"})
        return route(request)

    def factory(self) -> Callable[[], httpx.AsyncClient]:
        return lambda: httpx.AsyncClient(transport=httpx.MockTransport(self.handler))

    def body(self, index: int = -1) -> dict[str, object]:
        result: dict[str, object] = json.loads(self.requests[index].content)
        return result


@pytest.fixture
def rec() -> Recorder:
    return Recorder()


def provider(rec: Recorder, **cfg: object) -> OllamaProvider:
    """A provider whose model is the one `TAGS` lists, whatever Nox ships as its default."""
    cfg.setdefault("model", "llama3.2:3b")
    return OllamaProvider(OllamaConfig(**cfg), rec.factory())  # type: ignore[arg-type]


async def test_health_available_limited_unavailable(rec: Recorder) -> None:
    rec.routes["/api/tags"] = lambda _r: httpx.Response(200, json=TAGS)
    p = provider(rec)
    assert (await p.health()).status is HealthStatus.AVAILABLE
    p2 = provider(rec, model="mistral")
    info = await p2.health()
    assert info.status is HealthStatus.LIMITED and "not pulled" in info.reason

    def down(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    rec.routes["/api/tags"] = down
    assert (await p.health()).status is HealthStatus.UNAVAILABLE
    assert p.info.status is HealthStatus.UNAVAILABLE


async def test_complete_parses_text_and_usage(rec: Recorder) -> None:
    rec.routes["/api/chat"] = lambda _r: httpx.Response(
        200,
        json={
            "message": {"role": "assistant", "content": "Hallo!"},
            "done": True,
            "prompt_eval_count": 12,
            "eval_count": 3,
        },
    )
    p = provider(rec)
    response = await p.complete(make_request("Hallo", system="Du bist Nox."))
    assert response.text == "Hallo!"
    assert (response.tokens_in, response.tokens_out) == (12, 3)
    assert response.provider == "ollama" and response.degraded is False
    body = rec.body()
    assert body["model"] == "llama3.2:3b" and body["stream"] is False
    assert body["messages"] == [
        {"role": "system", "content": "Du bist Nox."},
        {"role": "user", "content": "Hallo"},
    ]
    assert body["keep_alive"] == OllamaConfig().keep_alive
    assert "num_gpu" not in body["options"]  # type: ignore[operator]


async def test_stream_parses_ndjson_and_records_usage(rec: Recorder) -> None:
    lines = [
        {"message": {"content": "Hal"}, "done": False},
        {"message": {"content": "lo"}, "done": False},
        {"message": {"content": ""}, "done": True, "prompt_eval_count": 7, "eval_count": 2},
    ]
    rec.routes["/api/chat"] = lambda _r: httpx.Response(
        200, content="\n".join(json.dumps(x) for x in lines) + "\n"
    )
    p = provider(rec)
    chunks = [c async for c in p.stream(make_request())]
    assert [c.delta for c in chunks] == ["Hal", "lo", ""]
    assert chunks[-1].done is True
    last = p.last_response("req-1")
    assert last is not None and last.text == "Hallo" and last.tokens_out == 2
    assert p.last_response("req-1") is None
    assert rec.body()["stream"] is True


async def test_stream_error_line_raises(rec: Recorder) -> None:
    rec.routes["/api/chat"] = lambda _r: httpx.Response(
        200, content=json.dumps({"error": "model crashed"}) + "\n"
    )
    with pytest.raises(ProviderError, match="model crashed"):
        async for _ in provider(rec).stream(make_request()):
            pass


@pytest.mark.parametrize(
    ("mode", "metadata", "expect_cpu"),
    [
        ("companion", {}, False),
        ("rocket_league", {}, True),
        ("companion", {"gpu_allowed": "false"}, True),
        ("rocket_league", {"gpu_allowed": "true"}, True),
    ],
)
async def test_gpu_policy_sets_num_gpu_zero(
    rec: Recorder, mode: str, metadata: dict[str, str], expect_cpu: bool
) -> None:
    rec.routes["/api/chat"] = lambda _r: httpx.Response(200, json={"message": {"content": "x"}})
    p = provider(rec, cpu_model="llama3.2:1b")
    request = make_request(mode=mode, metadata=metadata)
    await p.complete(request)
    options = rec.body()["options"]
    assert isinstance(options, dict)
    assert (options.get("num_gpu") == 0) is expect_cpu
    assert rec.body()["model"] == ("llama3.2:1b" if expect_cpu else "llama3.2:3b")


async def test_metadata_model_override(rec: Recorder) -> None:
    rec.routes["/api/chat"] = lambda _r: httpx.Response(200, json={"message": {"content": "x"}})
    await provider(rec).complete(make_request(metadata={"model": "mistral"}))
    assert rec.body()["model"] == "mistral"


async def test_404_is_non_retryable_provider_error(rec: Recorder) -> None:
    rec.routes["/api/chat"] = lambda _r: httpx.Response(404, json={"error": "model not found"})
    with pytest.raises(ProviderError) as exc_info:
        await provider(rec).complete(make_request())
    assert exc_info.value.retryable is False


async def test_connect_error_and_timeout_map_to_typed_errors(rec: Recorder) -> None:
    def refused(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    def slow(_r: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    rec.routes["/api/chat"] = refused
    with pytest.raises(ProviderUnavailableError):
        await provider(rec).complete(make_request())
    rec.routes["/api/chat"] = slow
    with pytest.raises(ProviderTimeoutError):
        await provider(rec).complete(make_request())
    with pytest.raises(ProviderTimeoutError):
        async for _ in provider(rec).stream(make_request()):
            pass


async def test_embed_batch_and_legacy_fallback(rec: Recorder) -> None:
    rec.routes["/api/embed"] = lambda _r: httpx.Response(
        200, json={"embeddings": [[0.1, 0.2], [0.3, 0.4]]}
    )
    p = provider(rec)
    vectors = await p.embed(["a", "b"])
    assert vectors == [[0.1, 0.2], [0.3, 0.4]]
    assert rec.body()["model"] == "nomic-embed-text"
    assert await p.embed([]) == []

    rec.routes["/api/embed"] = lambda _r: httpx.Response(404)
    rec.routes["/api/embeddings"] = lambda r: httpx.Response(
        200, json={"embedding": [float(len(json.loads(r.content)["prompt"]))]}
    )
    assert await p.embed(["ab", "abc"]) == [[2.0], [3.0]]


async def test_embed_shape_mismatch_raises(rec: Recorder) -> None:
    rec.routes["/api/embed"] = lambda _r: httpx.Response(200, json={"embeddings": [[0.1]]})
    with pytest.raises(ProviderError):
        await provider(rec).embed(["a", "b"])


def test_info_is_local_and_supports_chat() -> None:
    p = OllamaProvider(OllamaConfig())
    assert p.info.local is True
    assert AiRole.CHAT in p.info.roles and AiRole.CODE not in p.info.roles


@pytest.mark.network
@pytest.mark.spike
async def test_real_ollama_roundtrip() -> None:
    p = OllamaProvider(OllamaConfig())
    info = await p.health()
    if info.status is HealthStatus.UNAVAILABLE:
        pytest.skip(f"ollama not reachable: {info.reason}")
    response = await p.complete(make_request("Antworte mit genau einem Wort: Hallo", timeout_s=120))
    assert response.text.strip()


# -- keeping the model warm -----------------------------------------------------------------------


def _chat_paths(rec: Recorder) -> list[str]:
    return [str(r.url.path) for r in rec.requests if r.url.path == "/api/chat"]


async def test_the_first_healthy_probe_loads_the_model_and_later_ones_leave_it_alone(
    rec: Recorder,
) -> None:
    # Refreshing the keep-alive on every health tick kept the model in memory for good.
    rec.routes["/api/tags"] = lambda _r: httpx.Response(200, json=TAGS)
    rec.routes["/api/chat"] = lambda _r: httpx.Response(200, json={"done_reason": "load"})
    p = provider(rec)
    await p.health()
    await asyncio.sleep(0)  # the warm-up runs as its own task and never blocks the probe
    await asyncio.sleep(0)
    assert _chat_paths(rec) == ["/api/chat"]
    warm = json.loads(rec.requests[-1].content)
    assert warm["messages"] == [] and warm["model"] == "llama3.2:3b"
    assert warm["keep_alive"] == OllamaConfig().keep_alive
    for _ in range(2):
        await p.health()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    assert _chat_paths(rec) == ["/api/chat"]


async def test_preload_off_means_the_probe_touches_no_model(rec: Recorder) -> None:
    rec.routes["/api/tags"] = lambda _r: httpx.Response(200, json=TAGS)
    p = provider(rec, preload=False)
    await p.health()
    await asyncio.sleep(0)
    assert _chat_paths(rec) == []


async def test_a_model_that_is_not_pulled_is_never_preloaded(rec: Recorder) -> None:
    rec.routes["/api/tags"] = lambda _r: httpx.Response(200, json=TAGS)
    p = provider(rec, model="mistral")
    assert (await p.health()).status is HealthStatus.LIMITED
    await asyncio.sleep(0)
    assert _chat_paths(rec) == []


async def test_a_failing_warmup_is_reported_not_raised(rec: Recorder) -> None:
    rec.routes["/api/tags"] = lambda _r: httpx.Response(200, json=TAGS)
    rec.routes["/api/chat"] = lambda _r: httpx.Response(500, json={"error": "boom"})
    p = provider(rec)
    assert await p.warmup() is False
    assert (await p.health()).status is HealthStatus.AVAILABLE  # health is unaffected


async def test_reasoning_model_answering_only_in_thinking_fails_loudly(rec: Recorder) -> None:
    # Arrange: qwen3 and friends fill `thinking` and leave `content` empty.
    lines = [
        {"message": {"content": "", "thinking": "Der Nutzer fragt nach SQL."}, "done": False},
        {"message": {"content": ""}, "done": True, "prompt_eval_count": 7, "eval_count": 40},
    ]
    rec.routes["/api/chat"] = lambda _r: httpx.Response(
        200, content="\n".join(json.dumps(x) for x in lines) + "\n"
    )
    p = provider(rec)

    # Act / Assert: the caller must not receive a blank answer after a long wait.
    with pytest.raises(ProviderError) as err:
        [c async for c in p.stream(make_request())]
    assert "thinking" in str(err.value)
    assert not err.value.retryable


async def test_empty_answer_without_thinking_is_reported_as_retryable(rec: Recorder) -> None:
    rec.routes["/api/chat"] = lambda _r: httpx.Response(
        200, json={"message": {"content": "  "}, "done": True}
    )
    p = provider(rec)

    with pytest.raises(ProviderError) as err:
        await p.complete(make_request())
    assert "empty answer" in str(err.value)
    assert err.value.retryable


# -- games ----------------------------------------------------------------------------------------


def _loaded(size_vram: int) -> httpx.Response:
    return httpx.Response(200, json={"models": [{"name": "llama3.2:3b", "size_vram": size_vram}]})


async def test_a_game_unloads_the_model_and_keeps_requests_off_the_gpu(rec: Recorder) -> None:
    rec.routes["/api/ps"] = lambda _r: _loaded(2_000_000_000)
    rec.routes["/api/chat"] = lambda _r: httpx.Response(200, json={"done_reason": "unload"})
    p = provider(rec)
    request = make_request("hallo")
    assert p.gpu_allowed(request)
    p.game_started("RocketLeague.exe")
    assert not p.gpu_allowed(request)
    assert p.build_payload(request, stream=False)["options"]["num_gpu"] == 0
    assert p._release_task is not None  # noqa: SLF001 - the unload runs on its own
    await p._release_task  # noqa: SLF001
    unload = json.loads(rec.requests[-1].content)
    assert unload["keep_alive"] == 0 and unload["messages"] == []
    p.game_ended("rocketleague.exe")
    assert p.gpu_allowed(request)


async def test_nothing_is_unloaded_that_is_not_in_graphics_memory(rec: Recorder) -> None:
    rec.routes["/api/ps"] = lambda _r: _loaded(0)
    p = provider(rec)
    await p.release_gpu()
    assert _chat_paths(rec) == []


async def test_nothing_is_preloaded_while_a_game_runs(rec: Recorder) -> None:
    rec.routes["/api/tags"] = lambda _r: httpx.Response(200, json=TAGS)
    rec.routes["/api/ps"] = lambda _r: httpx.Response(200, json={"models": []})
    p = provider(rec)
    p.game_started("RocketLeague.exe")
    await p.health()
    await asyncio.sleep(0)
    assert _chat_paths(rec) == []


async def test_the_game_sensor_reaches_the_local_model(rec: Recorder) -> None:
    from nox.core.boot.ai import free_gpu_for_games
    from nox.core.bus import AsyncEventBus
    from nox.core.events import E, Event

    rec.routes["/api/ps"] = lambda _r: httpx.Response(200, json={"models": []})
    bus = AsyncEventBus()
    p = provider(rec)
    free_gpu_for_games(bus, [p])
    payload = {"process": "RocketLeague.exe", "pid": 1}
    await bus.publish(Event(name=E.SENSOR_PROCESS_STARTED, payload=payload, source="sensors"))
    for _ in range(100):
        if not p.gpu_allowed(make_request("hallo")):
            break
        await asyncio.sleep(0.01)
    assert not p.gpu_allowed(make_request("hallo"))


async def test_a_detected_game_keeps_the_gpu_free_even_while_the_mode_stays_work(
    rec: Recorder,
) -> None:
    from nox.core.boot.ai import free_gpu_for_games
    from nox.core.bus import AsyncEventBus
    from nox.core.events import E, Event

    rec.routes["/api/ps"] = lambda _r: httpx.Response(200, json={"models": []})
    bus = AsyncEventBus()
    p = provider(rec, gpu_allowed_modes=["companion", "work"])
    free_gpu_for_games(bus, [p])
    request = make_request("hallo", mode="work")
    assert p.gpu_allowed(request)

    await bus.publish(Event(name=E.GAME_DETECTED, payload={"game": "rocket_league"}))
    assert p.game_running and not p.gpu_allowed(request)

    await bus.publish(Event(name=E.GAME_ENDED, payload={"game": "rocket_league"}))
    assert not p.game_running and p.gpu_allowed(request)


async def test_a_game_plugin_stopped_mid_game_does_not_hold_the_gpu_for_good(rec: Recorder) -> None:
    from nox.core.boot.ai import free_gpu_for_games
    from nox.core.bus import AsyncEventBus
    from nox.core.events import E, Event

    rec.routes["/api/ps"] = lambda _r: httpx.Response(200, json={"models": []})
    bus = AsyncEventBus()
    p = provider(rec)
    free_gpu_for_games(bus, [p])
    p.game_started("RocketLeague.exe")  # what the process sensor saw stays its own matter
    await bus.publish(Event(name=E.GAME_DETECTED, payload={"game": "rocket_league"}))

    stopped = {"plugin_id": "rl", "version": "1.0.0"}
    await bus.publish(Event(name=E.PLUGIN_STOPPED, payload=stopped))
    assert p.game_running  # the process still runs
    p.game_ended("rocketleague.exe")
    assert not p.game_running
