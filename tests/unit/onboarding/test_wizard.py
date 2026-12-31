"""What the first-run wizard promises: it writes only the user layer, every step can be skipped,
a credential never lands in a file, and `config/defaults.yaml` stays byte-identical.

The interactive tests drive the real `nox onboard` command. The language question comes first and
everything after it is in that language, so the two full-flow tests below run one language each.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

import nox.onboarding.wizard as wizard
from nox.core.events import HealthStatus
from nox.data.db import Database
from nox.data.repos import SessionRepository
from nox.onboarding.wizard import (
    AiProbeResult,
    OnboardingAnswers,
    build_user_layer_patch,
    default_user_config_path,
    load_existing_user_layer,
    render_capability_summary,
    store_secrets,
    write_user_config,
)
from nox.security.secrets import InMemorySecretStore

runner = CliRunner()


# ---- pure helpers -----------------------------------------------------------------------------


def test_default_user_config_path_uses_appdata_param() -> None:
    assert default_user_config_path(Path("C:/tmp/appdata")) == Path("C:/tmp/appdata/Nox/user.yaml")


def test_default_user_config_path_uses_environ(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPDATA", "C:/env/appdata")
    monkeypatch.delenv("NOX_HOME", raising=False)  # this test is about the APPDATA layout
    assert default_user_config_path() == Path("C:/env/appdata/Nox/user.yaml")


def test_build_user_layer_patch_empty_for_declined_wizard() -> None:
    assert build_user_layer_patch(OnboardingAnswers()) == {}


def test_build_user_layer_patch_maps_every_field() -> None:
    answers = OnboardingAnswers(
        nox_name="Kumo",
        user_display_name="Alex",
        ui_language="en",
        data_dir=Path("D:/nox-data"),
        vault_dir=Path("D:/nox-vault"),
        microphone_enabled=False,
        camera_enabled=True,
        ai_backend="ollama",
    )
    patch = build_user_layer_patch(answers)
    assert patch["identity"] == {"name": "Kumo", "user_display_name": "Alex", "ui_language": "en"}
    assert patch["paths"] == {
        "data_dir": str(Path("D:/nox-data")),
        "vault_dir": str(Path("D:/nox-vault")),
    }
    assert patch["privacy"] == {"capture": {"microphone": False, "camera": True}}
    assert patch["ai"]["router"]["default_reasoner"] == "ollama"
    assert patch["ai"]["providers"]["claude_code"]["enabled"] is False


def test_build_user_layer_patch_claude_code_backend() -> None:
    patch = build_user_layer_patch(OnboardingAnswers(ai_backend="claude_code"))
    assert patch["ai"]["router"]["default_reasoner"] == "claude_code"
    assert patch["ai"]["providers"]["claude_code"]["enabled"] is True


def test_write_user_config_writes_and_merges(tmp_path: Path) -> None:
    target = tmp_path / "Nox" / "user.yaml"
    write_user_config(target, {"identity": {"name": "First"}})
    write_user_config(target, {"identity": {"ui_language": "en"}})

    written = load_existing_user_layer(target)
    assert written["identity"] == {"name": "First", "ui_language": "en"}


def test_write_user_config_never_contains_secret_shaped_values(tmp_path: Path) -> None:
    target = tmp_path / "Nox" / "user.yaml"
    answers = OnboardingAnswers(nox_name="Nox", twitch=("oauth:abc123", "mybot"))
    patch = build_user_layer_patch(answers)
    write_user_config(target, patch)
    text = target.read_text(encoding="utf-8")
    assert "oauth:abc123" not in text
    assert "mybot" not in text


def test_store_secrets_only_writes_provided_ones() -> None:
    store = InMemorySecretStore()
    answers = OnboardingAnswers(twitch=("oauth:abc123", "mybot"), obs_password="s3cret-pw")
    stored = store_secrets(answers, store)
    assert set(stored) == {
        "nox/twitch/oauth_token",
        "nox/twitch/bot_username",
        "nox/obs/websocket_password",
    }
    assert store.get("nox/twitch/oauth_token") == "oauth:abc123"
    assert store.get("nox/telegram/bot_token") is None


def test_store_secrets_empty_when_all_declined() -> None:
    store = InMemorySecretStore()
    assert store_secrets(OnboardingAnswers(), store) == []


def test_render_capability_summary_is_honest_about_missing_backends() -> None:
    summary = render_capability_summary(
        answers=OnboardingAnswers(
            ai_backend="ollama",
            microphone_enabled=True,
            camera_enabled=False,
            ui_language="en",
        ),
        ai_probes=[
            AiProbeResult(
                id="claude_code", status=HealthStatus.UNAVAILABLE, reason="not logged in"
            ),
            AiProbeResult(id="ollama", status=HealthStatus.AVAILABLE, reason="model present"),
        ],
        stored_secret_names=[],
        user_config_path=Path("C:/appdata/Nox/user.yaml"),
    )
    assert "claude_code: unavailable (not logged in)" in summary
    assert "ollama: available (model present)" in summary
    assert "credentials     : none" in summary
    # The summary has to say what to do next, not just what was written.
    assert wizard.start_command() in summary
    # No address without the session token: it only leads to the "no token" page.
    assert "/dashboard" not in summary


# ---- Defaults layer must never change --------------------------------------------------------


def test_defaults_yaml_is_never_touched_by_any_helper(tmp_path: Path) -> None:
    before = wizard.DEFAULTS_PATH.read_bytes()
    target = tmp_path / "Nox" / "user.yaml"
    answers = OnboardingAnswers(nox_name="Kumo", ai_backend="ollama", microphone_enabled=False)
    write_user_config(target, build_user_layer_patch(answers))
    after = wizard.DEFAULTS_PATH.read_bytes()
    assert before == after


# ---- full interactive flow via the real `nox onboard` CLI command -----------------------------


async def _fake_probe() -> list[AiProbeResult]:
    return [
        AiProbeResult(id="claude_code", status=HealthStatus.AVAILABLE, reason="ok"),
        AiProbeResult(id="ollama", status=HealthStatus.UNAVAILABLE, reason="server not running"),
    ]


async def _no_voice_step(_language: str, _path: Path) -> int:
    """The voice-model step is tested on its own (`test_voice_step.py`); here it stays silent."""
    return 0


def _run_onboard(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stdin: str) -> tuple[int, str]:
    appdata = tmp_path / "AppData" / "Roaming"
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.delenv("NOX_HOME", raising=False)  # this test is about the APPDATA layout
    monkeypatch.setattr(wizard, "default_secret_store", lambda: InMemorySecretStore())
    monkeypatch.setattr(wizard, "probe_ai_backends", _fake_probe)
    monkeypatch.setattr(wizard, "voice_model_step", _no_voice_step)
    # The language question's default comes from the machine; pinned so every runner agrees.
    monkeypatch.setattr(wizard, "system_language", lambda: "de")

    from nox.cli import app

    result = runner.invoke(app, ["onboard"], input=stdin)
    return result.exit_code, result.output


#: Every question in order, so a test reads as the conversation it drives.
#: language, Nox name, your name, data folder, vault folder, Twitch by hand?, OBS?, Telegram?,
#: microphone?, camera?, probe backends?, set up a local model?
SKIP_EVERYTHING = "\n" * 5 + "n\nn\nn\n" + "\n\n" + "n\n" + "\n"


def test_onboard_cli_skip_everything_writes_only_confirmed_defaults(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    exit_code, output = _run_onboard(monkeypatch, tmp_path, SKIP_EVERYTHING)
    assert exit_code == 0, output

    written = load_existing_user_layer(default_user_config_path(tmp_path / "AppData" / "Roaming"))
    assert written["identity"]["name"] == "Nox"
    assert written["identity"]["ui_language"] == "de"
    assert written["privacy"]["capture"] == {"microphone": False, "camera": False}
    assert "ai" not in written  # the probe was declined, so the defaults layer's choice applies
    assert "Zugangsdaten    : keine" in output


def test_onboard_cli_in_german_asks_and_answers_in_german_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A German run contains no English prompt, and the other way round.

    Half a wizard in each language is what a first start must never look like.
    """
    # the real command depends on whether this installation's `nox` is on PATH
    monkeypatch.setattr("nox.onboarding.wizard.start_command", lambda: "nox supervisor")
    _, german = _run_onboard(monkeypatch, tmp_path, SKIP_EVERYTHING)
    assert "Datenordner" in german and "Vault-Ordner" in german
    assert "So geht es weiter:" in german and "nox supervisor" in german
    assert "Data folder" not in german and "What happens next" not in german

    english_input = "en\n" + "\n" * 4 + "n\nn\nn\n" + "\n\n" + "n\n" + "\n"
    _, english = _run_onboard(monkeypatch, tmp_path, english_input)
    assert "Data folder" in english and "Vault folder" in english
    assert "What happens next:" in english
    assert "Datenordner" not in english and "So geht es weiter" not in english


def test_onboard_cli_explains_both_folders_before_asking(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, output = _run_onboard(monkeypatch, tmp_path, SKIP_EVERYTHING)
    assert "Datenbank, Modelle, Logs und Backups" in output
    assert "deine Notizen als Markdown-Dateien" in output
    # The explanation comes before the two questions it explains.
    assert output.index("Nox legt zwei Ordner an") < output.index("Datenordner [")


def test_onboard_cli_recommends_connecting_twitch_in_the_dashboard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The dashboard's code login is the recommended path, and the default answer.

    Typing a token by hand is offered only as the explicit alternative.
    """
    _, output = _run_onboard(monkeypatch, tmp_path, SKIP_EVERYTHING)
    assert "Einstellungen -> Twitch" in output and "Anmeldung per Code" in output
    assert "Stattdessen jetzt schon einen Token von Hand eintragen? [y/N]" in output


def test_onboard_cli_full_flow_stores_secrets_and_chosen_backend(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    stdin = (
        "en\n"  # interface language, asked first
        "Kumo\n"  # nox name
        "Alex\n"  # display name
        "\n"  # data folder (default)
        "\n"  # vault folder (default)
        "y\n"  # enter a Twitch token by hand instead of using the dashboard
        "oauth:zzz999\n"  # twitch oauth token
        "streambot\n"  # twitch bot user name
        "\n"  # twitch client id (skipped)
        "n\n"  # obs
        "n\n"  # telegram
        "y\n"  # microphone: only a yes opens it
        "y\n"  # camera enabled
        "y\n"  # probe the AI backends
        "ollama\n"  # explicit backend choice
        "\n"  # set up a local model (default no)
    )
    exit_code, output = _run_onboard(monkeypatch, tmp_path, stdin)
    assert exit_code == 0, output

    config_path = default_user_config_path(tmp_path / "AppData" / "Roaming")
    written = load_existing_user_layer(config_path)
    assert written["identity"] == {
        "name": "Kumo",
        "user_display_name": "Alex",
        "ui_language": "en",
    }
    assert written["privacy"]["capture"] == {"microphone": True, "camera": True}
    assert written["ai"]["router"]["default_reasoner"] == "ollama"
    assert written["ai"]["providers"]["claude_code"]["enabled"] is False
    assert "oauth:zzz999" not in config_path.read_text(encoding="utf-8")
    assert "nox/twitch/oauth_token" in output
    assert "claude_code: available (ok)" in output


def test_onboard_cli_is_re_runnable_and_merges(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    first = "\nKumo\n" + "\n" * 3 + "n\nn\nn\n" + "\n\n" + "n\n" + "\n"
    _run_onboard(monkeypatch, tmp_path, first)
    second = "en\n" + "\n" * 4 + "n\nn\nn\n" + "\n\n" + "n\n" + "\n"
    exit_code, output = _run_onboard(monkeypatch, tmp_path, second)
    assert exit_code == 0, output

    written = load_existing_user_layer(default_user_config_path(tmp_path / "AppData" / "Roaming"))
    assert written["identity"]["name"] == "Kumo"  # kept from the first run
    assert written["identity"]["ui_language"] == "en"  # updated by the second run


_OFF = '{"capture": {"microphone": false}}'
_ON = '{"capture": {"microphone": true}}'
_WAITING = '{"awaiting_microphone": true}'
_NAMED = "identity:\n  name: Kumo\n"
_ODD = "privacy:\n  capture:\n    microphone: maybe\n"
_WAITING_ON = '{"awaiting_microphone": true, "capture": {"microphone": true}}'


def _database(folder: Path, *, session: bool) -> None:
    """`nox.db` as a start leaves it: the session row comes after the database."""
    folder.mkdir()
    db = Database(folder / "nox.db")
    db.migrate()
    if session:
        SessionRepository(db).create("companion", "balanced")
    db.close()


@pytest.mark.parametrize(
    ("user_yaml", "privacy_json", "has_run", "kept"),
    [
        ("privacy:\n  capture:\n    microphone: true\n", _OFF, False, True),  # said yes here
        ("privacy:\n  capture:\n    microphone: false\n", _ON, True, False),
        (_NAMED, _OFF, True, False),  # switched off while Nox ran
        (_NAMED, _ON, False, True),
        (_NAMED, None, True, True),  # has run: what is in force stays
        (_NAMED, None, False, False),  # set up, never started: nobody said yes
        ("plugins:\n  enabled: []\n", None, False, False),  # written by the Linux installer
        (_NAMED, _WAITING, True, False),  # started, the question still open
        (_NAMED, "not json", True, False),
        (_NAMED, None, "database only", False),  # interrupted before the first session
        (_NAMED, "not a database", "broken", False),
        (_NAMED, _WAITING_ON, True, False),
        (_ODD, None, False, False),
    ],
)
def test_onboard_cli_enter_opens_the_microphone_only_if_it_is_open(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    user_yaml: str,
    privacy_json: str | None,
    has_run: bool | str,
    kept: bool,
) -> None:
    path = default_user_config_path(tmp_path / "AppData" / "Roaming")
    path.parent.mkdir(parents=True)
    path.write_text(user_yaml, encoding="utf-8")
    if privacy_json is not None:
        (path.parent / "privacy.json").write_text(privacy_json, encoding="utf-8")
    if has_run == "broken":
        (path.parent / "database").mkdir()
        (path.parent / "database" / "nox.db").write_bytes(b"no longer a database" * 100)
    elif has_run:
        _database(path.parent / "database", session=has_run is True)

    exit_code, output = _run_onboard(monkeypatch, tmp_path, SKIP_EVERYTHING)

    assert exit_code == 0, output
    assert load_existing_user_layer(path)["privacy"]["capture"]["microphone"] is kept


def test_onboard_cli_local_model_step_is_skipped_by_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[str, Path]] = []

    async def step(language: str, path: Path) -> int:
        calls.append((language, path))
        return 0

    import nox.localai.cli as localai_cli

    monkeypatch.setattr(localai_cli, "run_onboarding_step", step)
    exit_code, output = _run_onboard(monkeypatch, tmp_path, SKIP_EVERYTHING)
    assert exit_code == 0, output
    assert "Lokale KI einrichten? (passendes Modell" in output
    assert calls == []


def test_onboard_cli_local_model_step_runs_the_setup_with_the_wizards_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[str, Path]] = []

    async def step(language: str, path: Path) -> int:
        calls.append((language, path))
        return 0

    import nox.localai.cli as localai_cli

    monkeypatch.setattr(localai_cli, "run_onboarding_step", step)
    stdin = "en\n" + "\n" * 4 + "n\nn\nn\n" + "\n\n" + "n\n" + "y\n"
    exit_code, output = _run_onboard(monkeypatch, tmp_path, stdin)
    assert exit_code == 0, output
    assert calls == [("en", default_user_config_path(tmp_path / "AppData" / "Roaming"))]


@pytest.mark.parametrize("system", ["de", "en"])
def test_the_first_question_defaults_to_the_system_language(
    monkeypatch: pytest.MonkeyPatch, system: str
) -> None:
    monkeypatch.setattr(wizard, "system_language", lambda: system)
    monkeypatch.setattr(wizard.typer, "prompt", lambda _question, default: default)
    assert wizard._ask_language({}) == system


@pytest.mark.parametrize(("configured", "system"), [("de", "en"), ("en", "de")])
def test_a_rerun_defaults_to_the_configured_language(
    monkeypatch: pytest.MonkeyPatch, configured: str, system: str
) -> None:
    monkeypatch.setattr(wizard, "system_language", lambda: system)
    monkeypatch.setattr(wizard.typer, "prompt", lambda _question, default: default)
    assert wizard._ask_language({"ui_language": configured}) == configured
