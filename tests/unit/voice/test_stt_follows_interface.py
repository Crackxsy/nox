"""Speech recognition listens for the user's language, not for a fixed one.

The default (`voice.stt.language: ui`) follows the interface language chosen at setup; an explicit
choice stays, and a user file written before the default changed keeps what it said.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import numpy as np
import pytest

from nox.core.boot.workers import WorkerSupervisor
from nox.core.config import NoxConfig, VoiceConfig, load_config, speech
from nox.core.config.speech import resolve_stt_language, system_language, voice_section_for_worker
from nox.ipc.dispatch import RequestContext
from nox.ipc.handlers.core import CoreHandlers, WorkerRegister
from nox.ipc.protocol import Envelope, Kind, Source
from nox.paths import DEFAULTS_PATH
from nox.settings.devices import OUTPUT_DEVICES
from nox.settings.install import build_appliers
from nox.settings.schema import describe
from nox.voice.stt.faster_whisper_engine import FasterWhisperStt, initial_prompt_in
from nox.worker.main import VoiceWorker, pipeline_config_from
from tests.unit.voice.conftest import FakeIpcClient
from tests.unit.voice.test_worker import run_worker, spy_factory


@pytest.fixture
def english_system(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(speech, "system_language", lambda: "en")


@pytest.fixture(autouse=True)
def _keep_the_device_catalogue() -> Iterator[None]:
    saved = OUTPUT_DEVICES.names()
    yield
    OUTPUT_DEVICES.set(saved)


# ---- the resolution ------------------------------------------------------------------------------


@pytest.mark.parametrize("configured", ["de", "en", "auto"])
@pytest.mark.parametrize("interface", ["de", "en", None])
def test_an_explicit_choice_stays(configured: str, interface: str | None) -> None:
    assert resolve_stt_language(configured, interface) == configured


@pytest.mark.parametrize("interface", ["de", "en"])
def test_the_default_follows_the_interface(interface: str) -> None:
    assert resolve_stt_language("ui", interface) == interface


@pytest.mark.parametrize("interface", [None, "", "fr"])
def test_without_an_interface_language_the_system_decides(
    english_system: None, interface: str | None
) -> None:
    assert resolve_stt_language("ui", interface) == "en"


@pytest.mark.parametrize(
    ("language_id", "expected"),
    [(0x0407, "de"), (0x0C07, "de"), (0x0807, "de"), (0x0409, "en"), (0x040C, "en")],
)
def test_the_windows_display_language(language_id: int, expected: str) -> None:
    assert system_language(platform="win32", windows_language_id=lambda: language_id) == expected


def test_a_windows_that_cannot_say_means_english() -> None:
    def broken() -> int:
        raise OSError("no such call")

    assert system_language(platform="win32", windows_language_id=broken) == "en"


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({"LANG": "de_DE.UTF-8"}, "de"),
        ({"LANG": "de_AT"}, "de"),
        ({"LANG": "en_GB.UTF-8"}, "en"),
        ({"LANG": "C.UTF-8"}, "en"),
        ({}, "en"),
        ({"LANG": "en_US.UTF-8", "LC_ALL": "de_CH.UTF-8"}, "de"),
        ({"LANG": "de_DE.UTF-8", "LC_MESSAGES": "en_US.UTF-8"}, "en"),
        ({"LANG": "de_DE.UTF-8", "LC_ALL": ""}, "de"),
    ],
)
def test_the_posix_locale(environ: dict[str, str], expected: str) -> None:
    assert system_language(platform="linux", environ=environ) == expected


# ---- configuration and migration -----------------------------------------------------------------


def test_the_shipped_default_follows_the_interface() -> None:
    assert load_config(DEFAULTS_PATH).voice.stt.language == "ui"
    assert describe("voice.stt.language", NoxConfig()).options == ["ui", "de", "en", "auto"]


@pytest.mark.parametrize(
    ("user_yaml", "listens_for"),
    [
        # A German installation that never touched the setting keeps German.
        ("identity: {ui_language: de}\n", "de"),
        # An English one is no longer transcribed as German.
        ("identity: {ui_language: en}\n", "en"),
        # A stored choice stays, whatever the interface says.
        ("identity: {ui_language: en}\nvoice: {stt: {language: de}}\n", "de"),
        ("identity: {ui_language: de}\nvoice: {stt: {language: auto}}\n", "auto"),
        ("identity: {ui_language: de}\nvoice: {stt: {language: en}}\n", "en"),
    ],
)
def test_existing_user_files_keep_what_they_say(
    tmp_path: Path, user_yaml: str, listens_for: str
) -> None:
    user = tmp_path / "user.yaml"
    user.write_text(user_yaml, encoding="utf-8")
    section = voice_section_for_worker(load_config(DEFAULTS_PATH, user))
    assert section["stt"]["language"] == listens_for
    assert VoiceConfig.model_validate(section).stt.language == listens_for


def test_resolving_for_the_worker_leaves_the_configuration_alone() -> None:
    config = NoxConfig()
    config.identity.ui_language = "en"
    assert voice_section_for_worker(config)["stt"]["language"] == "en"
    assert config.voice.stt.language == "ui"


async def test_a_registering_worker_is_handed_a_real_language() -> None:
    config = NoxConfig()
    config.identity.ui_language = "en"
    core = SimpleNamespace(
        config=config,
        hub=SimpleNamespace(declare_services=lambda *_args: None),
        workers=WorkerSupervisor(
            job=cast("Any", None),
            command=["worker"],
            cwd=Path("."),
            hub_url=lambda: "ws://127.0.0.1:1/ws",
            data_dir=Path("."),
        ),
        health=SimpleNamespace(run_once=lambda: None),
        spawn_task=lambda _task: None,
    )
    envelope = Envelope(
        kind=Kind.REQUEST,
        name="worker.register",
        src=Source(role="worker", id="worker:voice"),
        payload={},
    )
    context = RequestContext(client_id="worker:voice", role="worker", request=envelope)
    reply = await CoreHandlers(cast("Any", core)).worker_register(
        context, WorkerRegister(service="voice", pid=1)
    )
    assert reply["config"]["stt"]["language"] == "en"


def test_a_worker_without_a_core_follows_the_system(english_system: None) -> None:
    assert pipeline_config_from(VoiceConfig()).language == "en"
    fixed = VoiceConfig.model_validate({"stt": {"language": "de"}})
    assert pipeline_config_from(fixed).language == "de"


# ---- changing the interface language while Nox runs ----------------------------------------------


class _Hub:
    def __init__(self, *, fail: bool = False) -> None:
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.fail = fail

    async def request(
        self, _client_id: str, name: str, payload: dict[str, Any], *, timeout: float
    ) -> dict[str, Any]:
        self.requests.append((name, payload))
        if self.fail:
            raise TimeoutError
        return {"ok": True}


def _core(hub: _Hub, *, worker: bool = True) -> Any:
    workers = SimpleNamespace(client_id=lambda _service: "worker:voice" if worker else None)
    return SimpleNamespace(
        config=NoxConfig(), orchestrator=None, security=None, hub=hub, workers=workers
    )


async def test_the_new_interface_language_reaches_the_voice_worker() -> None:
    core = _core(_Hub())
    await build_appliers(core)["identity.ui_language"]("en")
    assert core.hub.requests == [("voice.language.set", {"language": "en"})]


async def test_an_explicit_recognition_language_is_not_overwritten() -> None:
    core = _core(_Hub())
    core.config.voice.stt.language = "de"
    await build_appliers(core)["identity.ui_language"]("en")
    assert core.hub.requests == []
    assert core.config.voice.stt.language == "de"


@pytest.mark.parametrize(("fail", "worker"), [(True, True), (False, False)])
async def test_the_setting_is_saved_when_the_worker_cannot_be_told(
    fail: bool, worker: bool
) -> None:
    core = _core(_Hub(fail=fail), worker=worker)
    await build_appliers(core)["identity.ui_language"]("en")
    assert core.config.identity.ui_language == "en"
    assert len(core.hub.requests) == (1 if worker else 0)


async def _worker_with_pipeline() -> tuple[VoiceWorker, FakeIpcClient, Any]:
    client = FakeIpcClient()
    worker = VoiceWorker(client=client, service="voice", pipeline_factory=spy_factory)
    task = await run_worker(worker)
    assert worker.pipeline is not None
    worker.pipeline.config = pipeline_config_from(  # type: ignore[attr-defined]
        VoiceConfig.model_validate({"stt": {"language": "de"}})
    )
    return worker, client, task


async def test_the_worker_listens_for_the_new_language() -> None:
    worker, client, task = await _worker_with_pipeline()
    assert await client.deliver_request("voice.language.set", {"language": "en"}) == {"ok": True}
    assert worker.pipeline.config.language == "en"  # type: ignore[union-attr]
    worker.request_stop()
    await task


@pytest.mark.parametrize("payload", [{}, {"language": "ui"}, {"language": "fr"}, {"language": 1}])
async def test_the_worker_refuses_what_is_not_a_language(payload: dict[str, Any]) -> None:
    worker, client, task = await _worker_with_pipeline()
    assert await client.deliver_request("voice.language.set", payload) == {"ok": False}
    assert worker.pipeline.config.language == "de"  # type: ignore[union-attr]
    worker.request_stop()
    await task


# ---- what Whisper is told ------------------------------------------------------------------------


class _Whisper:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def transcribe(self, _audio: Any, **kwargs: Any) -> tuple[Any, Any]:
        self.calls.append(kwargs)
        language = kwargs.get("language") or "de"
        info = SimpleNamespace(
            language=language, language_probability=0.99, all_language_probs=[(language, 0.99)]
        )
        return [], info


@pytest.mark.parametrize(
    ("language", "prompt"),
    [
        ("en", "A conversation with Nox about Stream, Clip."),
        ("de", "Gespräch mit Nox über Stream, Clip."),
        (None, "Gespräch mit Nox über Stream, Clip."),  # detection prefers the first language
    ],
)
def test_the_prompt_speaks_the_transcribed_language(language: str | None, prompt: str) -> None:
    engine = FasterWhisperStt(vocabulary=("Nox", "Stream", "Clip"))
    model = _Whisper()
    engine._model = model  # noqa: SLF001 - the fake stands in for the loaded Whisper model
    engine._transcribe_sync(np.zeros(16000, dtype=np.float32), language)  # noqa: SLF001
    assert model.calls[-1]["initial_prompt"] == prompt


def test_another_language_gets_the_english_sentence() -> None:
    assert initial_prompt_in("fr", ("Nox", "Stream")) == "A conversation with Nox about Stream."
    assert initial_prompt_in("en", ("Nox",)) is None
