"""The `nox` command line.

Thin by design: it parses arguments and hands over to the process entry points. Every command here
is one call into `nox.entrypoints`, `nox.supervisor` or `nox.shell` - no business logic lives in
this module, so `nox core` and `python -m nox.app` cannot drift apart.
"""

from __future__ import annotations

import contextlib
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import typer

app = typer.Typer(add_completion=False, no_args_is_help=True, help="Nox — personal AI companion.")


def _print_version(wanted: bool) -> None:
    if wanted:
        from nox.buildinfo import describe  # noqa: PLC0415 - keeps `nox --help` instant

        typer.echo(f"nox {describe()}")
        raise typer.Exit()


@app.callback()
def _root(
    # Eager, with its own callback: a plain option of the group is only looked at once a
    # command follows, so `nox --version` alone ended in "Missing command".
    version: bool = typer.Option(
        False, "--version", help="Print version and exit.", is_eager=True, callback=_print_version
    ),
) -> None:
    pass


@app.command()
def core(
    profile: str | None = typer.Option(None, help="Security profile id (companion, coding, ...)."),
    no_voice: bool = typer.Option(False, "--no-voice", help="Do not spawn the voice worker."),
    user_config: Path | None = typer.Option(
        None, help="Path to your user.yaml. Defaults to the one `nox where` shows."
    ),
) -> None:
    """Run the core process in the foreground (normally the supervisor spawns it)."""
    # First, before anything starts: on Nox-OS the core makes itself non-dumpable, so the
    # processes it will run cannot trace it (nox.noxos.protect).
    from nox.noxos.protect import protect_on_nox_os  # noqa: PLC0415

    protect_on_nox_os()
    import asyncio  # noqa: PLC0415 - imported per command so `nox --help` stays instant

    from nox.entrypoints import run_core  # noqa: PLC0415

    raise SystemExit(
        asyncio.run(run_core(profile=profile, voice=not no_voice, user_config=user_config))
    )


@app.command()
def where() -> None:
    """Show where Nox keeps its files on this machine and how it stores secrets."""
    from nox.core.config import load_config  # noqa: PLC0415
    from nox.paths import defaults_path, nox_home, resolve_config_paths  # noqa: PLC0415
    from nox.security.secrets import (  # noqa: PLC0415
        recorded_secret_backend,
        resolve_secret_backend,
    )

    defaults, user = resolve_config_paths()
    configured = load_config(defaults, user).security.secret_store
    # Looking never decides: the choice is made by the core or the first stored secret.
    backend = resolve_secret_backend(configured, record=False)
    recorded = recorded_secret_backend()
    secrets = {
        "keyring": "OS keyring",
        "file": f"owner-only file {nox_home() / 'secrets.json'}",
        "unavailable": "OS keyring - NOT reachable right now; the PIN cannot be checked",
    }[backend]
    rows = [
        ("Nox folder", str(nox_home())),
        ("Settings", str(user) if user else f"{nox_home() / 'user.yaml'} (not created yet)"),
        ("Defaults", str(defaults_path())),
        ("Secrets", secrets if configured == "auto" else f"{secrets} (set in user.yaml)"),
    ]
    if configured != "auto" and recorded is not None and recorded != configured:
        rows.append(
            (
                "Warning",
                f"user.yaml says {configured!r}, but the secrets were kept in {recorded!r} so far; "
                "they were not moved",
            )
        )
    width = max(len(label) for label, _ in rows)
    for label, value in rows:
        typer.echo(f"{label.ljust(width)}  {value}")


@app.command()
def pair(
    name: str = typer.Option("", help="A name for the new device, e.g. 'Kitchen tablet'."),
    node: bool = typer.Option(
        False, "--node", help="Pair another PC as a `nox node` (its hands) instead of a browser."
    ),
) -> None:
    """Pair a phone, tablet or PC in the home network: prints a QR code and a link to open."""
    from nox.core.config import load_config  # noqa: PLC0415
    from nox.lan.terminal import (  # noqa: PLC0415
        PairingError,
        pair_in_terminal,
        pair_node_in_terminal,
    )
    from nox.paths import resolve_config_paths  # noqa: PLC0415

    config = load_config(*resolve_config_paths())
    try:
        (pair_node_in_terminal if node else pair_in_terminal)(
            Path(config.paths.runtime_dir),
            name=name,
            language=config.identity.ui_language,
            ask_pin=lambda prompt: typer.prompt(prompt, hide_input=True),
            say=typer.echo,
        )
    except PairingError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


@app.command()
def resume() -> None:
    """Lift a stop or a panic on this computer (asks for the PIN when it is needed)."""
    from nox.lan.terminal import PairingError, resume_in_terminal  # noqa: PLC0415

    config = _config()
    try:
        resume_in_terminal(
            Path(config.paths.runtime_dir),
            ask_pin=lambda prompt: typer.prompt(prompt, hide_input=True),
            language=config.identity.ui_language,
            say=typer.echo,
        )
    except PairingError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


@app.command()
def devices() -> None:
    """List the phones, tablets and PCs paired with this Nox."""
    from nox.lan.terminal import PairingError, devices_in_terminal  # noqa: PLC0415

    config = _config()
    try:
        devices_in_terminal(
            Path(config.paths.runtime_dir), language=config.identity.ui_language, say=typer.echo
        )
    except PairingError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


@app.command()
def unpair(
    device: str = typer.Argument(..., help="The device's name, or the start of its id."),
    node: bool = typer.Option(False, "--node", help="Remove a `nox node` (another PC) instead."),
) -> None:
    """Remove a paired device - a lost phone, say. Its open connections end at once."""
    from nox.lan.terminal import PairingError, unpair_in_terminal  # noqa: PLC0415

    config = _config()
    try:
        unpair_in_terminal(
            Path(config.paths.runtime_dir),
            device,
            language=config.identity.ui_language,
            say=typer.echo,
            node=node,
        )
    except PairingError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


def _config() -> Any:
    from nox.core.config import load_config  # noqa: PLC0415
    from nox.paths import resolve_config_paths  # noqa: PLC0415

    return load_config(*resolve_config_paths())


@app.command()
def shell() -> None:
    """Run the desktop shell: the pet window, the tray icon and the hotkeys."""
    from nox.shell.app import run as shell_run  # noqa: PLC0415

    raise SystemExit(shell_run())


@app.command()
def supervisor() -> None:
    """Run the supervisor (watchdog and kill-switch hotkey); it spawns core and shell."""
    from nox.supervisor.main import main as supervisor_main  # noqa: PLC0415

    raise SystemExit(supervisor_main())


@app.command()
def dev(
    no_voice: bool = typer.Option(False, "--no-voice", help="Do not spawn the voice worker."),
    no_shell: bool = typer.Option(False, "--no-shell", help="Do not start the desktop shell."),
    profile: str | None = typer.Option(None, help="Security profile id."),
) -> None:
    """Developer mode: core and shell in one console, without the supervisor."""
    import asyncio  # noqa: PLC0415

    from nox.entrypoints import run_dev  # noqa: PLC0415

    raise SystemExit(asyncio.run(run_dev(voice=not no_voice, shell=not no_shell, profile=profile)))


@app.command()
def doctor() -> None:
    """Check this machine: Python, configuration, folders, AI backends and the speech extras."""
    import asyncio  # noqa: PLC0415

    from nox.entrypoints import run_doctor  # noqa: PLC0415

    raise SystemExit(asyncio.run(run_doctor()))


@app.command()
def onboard() -> None:
    """Set Nox up for the first time: name, language, folders, microphone, camera, AI backend."""
    import asyncio  # noqa: PLC0415

    from nox.onboarding.wizard import run_onboarding_cli  # noqa: PLC0415

    raise SystemExit(asyncio.run(run_onboarding_cli()))


backup_app = typer.Typer(
    help="Copies of the database. Without a sub-command: make one now.", no_args_is_help=False
)
app.add_typer(backup_app, name="backup")


def _backups() -> Any:
    from nox.data.backup_cli import manager_for  # noqa: PLC0415

    return manager_for(_config())


@backup_app.callback(invoke_without_command=True)
def backup(context: typer.Context) -> None:
    """Make a backup of the database now (safe while Nox runs)."""
    if context.invoked_subcommand is None:
        backup_create()


@backup_app.command("create")
def backup_create() -> None:
    """Make a backup of the database now (safe while Nox runs)."""
    from nox.data.backup_cli import create_now  # noqa: PLC0415

    raise typer.Exit(create_now(_backups(), typer.echo))


@backup_app.command("list")
def backup_list() -> None:
    """List the backups, newest first."""
    from nox.data.backup_cli import show_list  # noqa: PLC0415

    raise typer.Exit(show_list(_backups(), typer.echo))


@backup_app.command("status")
def backup_status() -> None:
    """The backup folder, the rotation rules and what happened at the last recovery."""
    from nox.data.backup_cli import show_status  # noqa: PLC0415

    raise typer.Exit(show_status(_backups(), typer.echo))


@backup_app.command("acknowledge")
def backup_acknowledge() -> None:
    """Mark the notice about a recovered database as read."""
    from nox.data.backup_cli import acknowledge_notice  # noqa: PLC0415

    raise typer.Exit(acknowledge_notice(_backups(), typer.echo))


@backup_app.command("restore")
def backup_restore(
    name: str = typer.Argument(..., help="A name from `nox backup list`, or `latest`."),
    yes: bool = typer.Option(False, "--yes", help="Do not ask before replacing the database."),
) -> None:
    """Put a backup in place of the database (stop Nox first). Asks before it does."""
    from nox.data.backup_cli import restore as restore_command  # noqa: PLC0415

    raise typer.Exit(
        restore_command(_backups(), name, say=typer.echo, confirm=typer.confirm, assume_yes=yes)
    )


@app.command("restore")
def restore(
    name: str = typer.Argument(..., help="A name from `nox backup list`, or `latest`."),
    yes: bool = typer.Option(False, "--yes", help="Do not ask before replacing the database."),
) -> None:
    """Same as `nox backup restore`. On a Linux server `nox restore` restores an update
    snapshot instead, so use `nox backup restore` there."""
    backup_restore(name, yes)


@backup_app.command("files")
def backup_files(
    name: str = typer.Argument(..., help="A name from `nox backup list`, or `latest`."),
    to: Path = typer.Option(..., "--to", help="A new or empty folder to unpack into."),
) -> None:
    """Unpack the notes and settings of a backup. Nothing of yours is written over."""
    from nox.data.backup_cli import unpack_files  # noqa: PLC0415

    raise typer.Exit(unpack_files(_backups(), name, to, say=typer.echo))


@backup_app.command("purge")
def backup_purge(
    damaged: bool = typer.Option(
        False, "--damaged", help="Also delete the databases Nox set aside as damaged."
    ),
    yes: bool = typer.Option(False, "--yes", help="Do not ask before deleting."),
) -> None:
    """Delete every backup - part of forgetting everything."""
    from nox.data.backup_cli import purge  # noqa: PLC0415

    raise typer.Exit(
        purge(_backups(), damaged=damaged, say=typer.echo, confirm=typer.confirm, assume_yes=yes)
    )


transcripts_app = typer.Typer(help="Stored conversation text and how long it is kept.")
app.add_typer(transcripts_app, name="transcripts")


def _transcripts_setting() -> tuple[int | None, Path, bool]:
    """Days, database, and whether the days are only the fallback for a file that is broken."""
    from nox.core.boot.transcripts import RETENTION_SETTING  # noqa: PLC0415

    config = _config()
    return (
        config.privacy.retention.raw_transcripts_days,
        Path(config.paths.database_dir) / "nox.db",
        config.is_fallback(RETENTION_SETTING),
    )


@transcripts_app.command("status")
def transcripts_status() -> None:
    """How long conversation text is kept, and how many turns are stored."""
    from nox.core.boot.transcripts import show_status  # noqa: PLC0415

    days, db_path, fallback = _transcripts_setting()
    raise typer.Exit(show_status(days, db_path, typer.echo, fallback=fallback))


@transcripts_app.command("forget-older")
def transcripts_forget_older(
    yes: bool = typer.Option(False, "--yes", help="Do not ask before removing."),
) -> None:
    """With a retention of 0 days: delete every stored conversation turn."""
    from nox.core.boot.transcripts import forget_older  # noqa: PLC0415

    days, db_path, fallback = _transcripts_setting()
    raise typer.Exit(
        forget_older(
            days,
            db_path,
            say=typer.echo,
            confirm=typer.confirm,
            assume_yes=yes,
            fallback=fallback,
        )
    )


rl_app = typer.Typer(help="Rocket League coaching helpers.")
app.add_typer(rl_app, name="rl")


@rl_app.command("calibrate")
def rl_calibrate() -> None:
    """Re-measure where the in-match display elements sit on your screen.

    Run this while a real match, freeplay or a training pack is visible: it takes one screenshot
    and works the regions out from it.
    """
    from nox.entrypoints import build_config  # noqa: PLC0415
    from nox.paths import PLUGINS_DIR  # noqa: PLC0415

    # The calibration code ships with the plugin, which is not an installed package. Its source
    # folder is put on the import path for this one command, rather than making the core import
    # plugin code at startup.
    plugin_src = PLUGINS_DIR / "rl" / "src"
    if plugin_src.is_dir() and str(plugin_src) not in sys.path:
        sys.path.insert(0, str(plugin_src))
    try:
        from nox_plugin_rl import calibration  # noqa: PLC0415
    except ImportError:
        typer.echo(f"The Rocket League plugin was not found at {plugin_src}.", err=True)
        raise typer.Exit(code=1) from None

    # The state belongs with the rest of Nox's data, wherever the user put it.
    state_path = Path(build_config(None, None).paths.data_dir) / "rl" / "calibration.json"
    result = calibration.calibrate(state_path=state_path)
    if result.calibrated:
        typer.echo(f"calibrated (saved to {state_path})")
        return
    typer.echo("not calibrated - these regions could not be measured:")
    for region, reason in result.failures.items():
        typer.echo(f"  {region}: {reason}")
    raise typer.Exit(code=1)


pin_app = typer.Typer(
    help="Set, change or remove the security PIN (Nox must be running; reset needs it stopped)."
)
app.add_typer(pin_app, name="pin")


def _pin(*, remove: bool) -> None:
    from nox.core.config import load_config  # noqa: PLC0415
    from nox.lan.terminal import PairingError, pin_in_terminal  # noqa: PLC0415
    from nox.paths import resolve_config_paths  # noqa: PLC0415

    config = load_config(*resolve_config_paths())
    try:
        pin_in_terminal(
            Path(config.paths.runtime_dir),
            remove=remove,
            # Hidden input, never an option: a command line is visible to other programs.
            ask_pin=lambda prompt: typer.prompt(prompt, hide_input=True),
            language=config.identity.ui_language,
            say=typer.echo,
        )
    except PairingError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


@pin_app.command("set")
def pin_set() -> None:
    """Set the security PIN, or change it (asks for the old one first)."""
    _pin(remove=False)


@pin_app.command("remove")
def pin_remove() -> None:
    """Remove the security PIN (asks for it first)."""
    _pin(remove=True)


@pin_app.command("reset")
def pin_reset() -> None:
    """Forgot the PIN: remove it. Only at this computer, in a terminal, with Nox stopped."""
    from nox.pin_reset import PinResetError, reset_pin  # noqa: PLC0415

    config = _config()
    try:
        reset_pin(config, language=config.identity.ui_language, ask=typer.prompt, say=typer.echo)
    except PinResetError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


secrets_app = typer.Typer(help="Manage secrets in the Windows Credential Manager (never in files).")
app.add_typer(secrets_app, name="secrets")


@contextlib.contextmanager
def _secret_store_errors() -> Iterator[None]:
    """A store that cannot be used is a sentence and exit code 1, not a traceback."""
    from nox.security.secret_names import SecretNameError, SecretStoreError  # noqa: PLC0415

    try:
        yield
    except (SecretStoreError, SecretNameError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc


@secrets_app.command("set")
def secrets_set(
    name: str = typer.Argument(..., help="Secret name, e.g. nox/obs/websocket_password"),
) -> None:
    """Store a secret. The value is read from a hidden prompt, never from the command line."""
    from nox.security.secrets import open_configured_secret_store  # noqa: PLC0415

    value = typer.prompt("Value", hide_input=True)
    with _secret_store_errors():
        open_configured_secret_store().set(name, value)
    typer.echo(f"stored {name}")


@secrets_app.command("delete")
def secrets_delete(name: str = typer.Argument(..., help="Secret name to remove.")) -> None:
    """Remove a stored secret."""
    from nox.security.secrets import open_configured_secret_store  # noqa: PLC0415

    with _secret_store_errors():
        open_configured_secret_store().delete(name)
    typer.echo(f"deleted {name}")


@secrets_app.command("check")
def secrets_check(name: str = typer.Argument(..., help="Secret name to look for.")) -> None:
    """Report whether a secret exists. The value is never printed."""
    from nox.security.secrets import open_configured_secret_store  # noqa: PLC0415

    with _secret_store_errors():
        present = open_configured_secret_store().get(name) is not None
    typer.echo("present" if present else "missing")


def _register_voice_commands() -> None:
    """Add the `nox voice` group, or one honest line saying why it is not there.

    The voice worker pulls in the audio stack, which is an optional install. Swallowing the import
    error made the whole command group vanish without a word, which to a user looks exactly like a
    typo in the command name.
    """
    try:
        from nox.worker.main import voice_app  # noqa: PLC0415 - optional extra
    except ImportError as exc:
        missing = exc.name or "the speech extras"

        @app.command("voice")
        def voice_unavailable() -> None:
            """Voice commands (needs the optional speech extras)."""
            typer.echo(
                f"The voice commands need the optional speech extras ({missing} is missing).\n"
                "Install them with:  pip install -e .[voice]",
                err=True,
            )
            raise typer.Exit(code=1)

        return
    app.add_typer(voice_app, name="voice")


_register_voice_commands()


def _register_release_commands() -> None:
    from nox.release.cli import release_app  # noqa: PLC0415 - typer only; crypto loads per command

    app.add_typer(release_app, name="release")


_register_release_commands()

node_app = typer.Typer(help="Nox on this PC as a node of the Nox at home (its hands here).")
app.add_typer(node_app, name="node")


def _node_home() -> Any:
    from nox.node.device.home import NodeHome  # noqa: PLC0415

    return NodeHome()


@node_app.command("pair")
def node_pair(
    link: str = typer.Argument(..., help='The link from `nox pair --node`: "nox-node://pair?..."'),
    name: str = typer.Option("", help="A name for this device, e.g. 'Laptop'."),
    again: bool = typer.Option(
        False,
        "--again",
        help="Pair once more when the certificate expired, Nox removed this device or the "
        "authority no longer matches (the log and the confirmation key stay).",
    ),
) -> None:
    """Pair this device with the Nox at home. Checks Nox's fingerprint before sending anything."""
    from nox.node.device.cli.pairing import pair  # noqa: PLC0415
    from nox.node.device.cli.runtime import NodeCliError, secret_store  # noqa: PLC0415

    try:
        typer.echo(pair(link, home=_node_home(), name=name, secrets=secret_store(), again=again))
    except NodeCliError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


@node_app.command("run")
def node_run(
    tray: bool = typer.Option(
        True, "--tray/--no-tray", help="Show the tray icon (where there is a desktop and PySide6)."
    ),
) -> None:
    """Connect to Nox and serve it until stopped (Ctrl+C). Reconnects on its own."""
    from nox.node.device.cli.runtime import build, secret_store  # noqa: PLC0415
    from nox.node.device.cli.serve import RESTART, TRIAL_FAILED, run  # noqa: PLC0415
    from nox.node.device.update.updater import RESTART_EXIT_CODE, TRIAL_FAILED_EXIT_CODE  # noqa: PLC0415

    outcome = run(build(_node_home(), secrets=secret_store(), say=typer.echo), tray=tray)
    if outcome == RESTART:
        typer.echo("A new version is in place; starting again.")
        raise typer.Exit(RESTART_EXIT_CODE)
    if outcome == TRIAL_FAILED:
        typer.echo("Nox does not accept this version's protocol; back to the previous one.")
        raise typer.Exit(TRIAL_FAILED_EXIT_CODE)
    typer.echo(outcome)


@node_app.command("update")
def node_update(
    check: bool = typer.Option(False, "--check", help="Only say whether an update exists."),
    yes: bool = typer.Option(False, "--yes", help="Install a minor or major update unasked."),
) -> None:
    """Update this node from the signed release (never from the core). Exit status: 0 done or
    up to date, 1 refused, 3 release signing is not configured yet."""
    from nox.node.device.cli.updates import update  # noqa: PLC0415
    from nox.node.device.cli_text import ask_yes  # noqa: PLC0415

    def ask(question: str) -> bool:
        return sys.stdin.isatty() and ask_yes(question)

    raise typer.Exit(update(_node_home(), check_only=check, yes=yes, say=typer.echo, ask=ask))


@node_app.command("tray")
def node_tray() -> None:
    """The tray icon on its own (normally started by `nox node run`)."""
    from nox.node.device.tray import main as tray_main  # noqa: PLC0415
    from nox.node.device.tray import tray_available  # noqa: PLC0415

    if not tray_available():
        typer.echo("No tray here: it needs a desktop and PySide6 (the `shell` extra).", err=True)
        raise typer.Exit(1)
    tray_main()


@node_app.command("unpair")
def node_unpair() -> None:
    """Sign this device off at Nox and delete its key and pairing (the log stays)."""
    from nox.node.device.cli.leave import EXIT_STILL_LISTED, unpair  # noqa: PLC0415
    from nox.node.device.cli.runtime import NodeCliError, secret_store  # noqa: PLC0415

    try:
        left = unpair(_node_home(), secrets=secret_store())
    except NodeCliError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(left.message)
    if not left.home_told:
        raise typer.Exit(EXIT_STILL_LISTED)


@node_app.command("status")
def node_status() -> None:
    """Whether this device is paired and connected, and what Nox may do here."""
    from nox.node.device.cli.controls import status  # noqa: PLC0415

    for line in status(_node_home()):
        typer.echo(line)


@node_app.command("log")
def node_log(limit: int = typer.Option(50, min=1, max=10_000)) -> None:
    """What Nox did or was refused on this device (the local, hash-chained audit trail)."""
    from nox.node.device.cli.controls import log_lines  # noqa: PLC0415

    for line in log_lines(_node_home(), limit=limit):
        typer.echo(line)


@node_app.command("stop")
def node_stop() -> None:
    """Stop Nox on this device at once - and everywhere (the core gets a stop too). Only this
    device can undo it: nox node resume."""
    from nox.node.device.cli.controls import stop  # noqa: PLC0415

    typer.echo(stop(_node_home()))


@node_app.command("resume")
def node_resume() -> None:
    """Undo a stop made on this device. A stop of the core is resumed on the core."""
    from nox.node.device.cli.controls import resume  # noqa: PLC0415
    from nox.node.device.cli.runtime import NodeCliError  # noqa: PLC0415

    try:
        typer.echo(resume(_node_home()))
    except NodeCliError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


@node_app.command("allow")
def node_allow(
    group: str = typer.Argument(..., help="system, notify, media, files, shell, ..."),
    folder: str = typer.Option("", help="With 'files': a folder Nox may open on this device."),
) -> None:
    """Let Nox use a capability group on this device. Only possible here, never from the core."""
    from nox.node.device.cli.allow import allow  # noqa: PLC0415
    from nox.node.device.cli.runtime import NodeCliError, secret_store  # noqa: PLC0415
    from nox.node.device.cli_text import ask_yes  # noqa: PLC0415

    try:
        allow(
            _node_home(),
            group,
            True,
            say=typer.echo,
            confirm=ask_yes,
            secrets=secret_store(),
            folder=folder,
        )
    except NodeCliError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


@node_app.command("deny")
def node_deny(
    group: str = typer.Argument(...),
    folder: str = typer.Option("", help="With 'files': take only this folder away."),
) -> None:
    """Take a capability group (or one folder of 'files') away from Nox on this device."""
    from nox.node.device.cli.allow import allow  # noqa: PLC0415
    from nox.node.device.cli.runtime import NodeCliError, secret_store  # noqa: PLC0415

    try:
        allow(_node_home(), group, False, say=typer.echo, secrets=secret_store(), folder=folder)
    except NodeCliError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


@node_app.command("games")
def node_games(
    action: str = typer.Argument(..., help="add or remove"),
    name: str = typer.Argument(..., help="The game's program name, e.g. Game.exe"),
) -> None:
    """Games of this device: while one runs or is in front, Nox never uses mouse and keyboard
    here. Adding works at once; removing asks first."""
    from nox.node.device.cli.allow import games  # noqa: PLC0415
    from nox.node.device.cli.runtime import NodeCliError, secret_store  # noqa: PLC0415
    from nox.node.device.cli_text import ask_yes, command  # noqa: PLC0415

    if action not in ("add", "remove"):
        typer.echo(command("games add|remove <program>"), err=True)
        raise typer.Exit(2)
    try:
        games(
            _node_home(),
            name,
            action == "add",
            say=typer.echo,
            confirm=ask_yes,
            secrets=secret_store(),
        )
    except NodeCliError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


node_voice_app = typer.Typer(help="The voice satellite on this device (group voice).")
node_obs_app = typer.Typer(help="OBS on this device (group obs).")
node_app.add_typer(node_voice_app, name="voice")
node_app.add_typer(node_obs_app, name="obs")


@node_voice_app.command("mute")
def node_voice_mute() -> None:
    """Mute the microphone here (only this device unmutes it)."""
    from nox.node.device.satellite_cli import voice_mute  # noqa: PLC0415

    typer.echo(voice_mute(_node_home(), True))


@node_app.command("release")
def node_release(
    pin: bool = typer.Option(
        True, "--pin/--no-pin", help="Ask for the security PIN (it is needed whenever one is set)."
    ),
) -> None:
    """On the computer Nox runs on (also over SSH to a headless Nox): lift a computer-use lock
    that a paired PC left behind, with the security PIN. A PC that still reports the session
    locks again at once; removing it (`nox unpair --node <name>`) always ends its lock."""
    from nox.lan.terminal import PairingError, release_in_terminal  # noqa: PLC0415

    config = _config()
    try:
        release_in_terminal(
            Path(config.paths.runtime_dir),
            language=config.identity.ui_language,
            ask_pin=(lambda prompt: typer.prompt(prompt, hide_input=True)) if pin else None,
            say=typer.echo,
        )
    except PairingError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


@node_voice_app.command("unmute")
def node_voice_unmute() -> None:
    """Unmute the microphone here."""
    from nox.node.device.satellite_cli import SatelliteCliError, voice_mute  # noqa: PLC0415

    try:
        typer.echo(voice_mute(_node_home(), False))
    except SatelliteCliError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


@node_voice_app.command("status")
def node_voice_status() -> None:
    """Whether the voice satellite runs here, and whether the microphone is open."""
    from nox.node.device.satellite_cli import voice_status  # noqa: PLC0415

    for line in voice_status(_node_home()):
        typer.echo(line)


@node_voice_app.command("setup")
def node_voice_setup(
    yes: bool = typer.Option(False, "--yes", "-y", help="do not ask before the download"),
    room: str = typer.Option("", "--room", help="the room this device stands in"),
) -> None:
    """Download this device's speech models into the node's folder (asks first; the node never
    downloads a model by itself)."""
    from nox.node.device.cli_text import ask_yes  # noqa: PLC0415
    from nox.node.device.satellite_settings import SATELLITES_FILE, SettingsFile  # noqa: PLC0415
    from nox.node.device.voice.setup import voice_setup  # noqa: PLC0415

    home = _node_home()
    home.ensure()
    settings = SettingsFile(home.path / SATELLITES_FILE).read().voice
    confirm = None if yes else ask_yes
    code = voice_setup(home.path, settings, confirm=confirm, echo=typer.echo)
    if code == 0:
        _keep_room(home.path / SATELLITES_FILE, room, ask=not yes)
    raise typer.Exit(code)


def _keep_room(path: Path, room: str, *, ask: bool) -> None:
    """Store the room given with `--room`, or ask for it while none is set."""
    from nox.node.device.cli_text import t  # noqa: PLC0415
    from nox.node.device.satellite_settings import SettingsFile  # noqa: PLC0415

    file = SettingsFile(path)
    current = file.read()
    if not room and ask and not current.voice.room and not file.error:
        room = typer.prompt(t("vs_room_question"), default="", show_default=False)
    room = room.strip()[:40]
    if not room:
        return
    if file.error:
        typer.echo(t("vs_room_unsaved", file=path), err=True)
        return
    voice = current.voice.model_copy(update={"room": room})
    file.write(current.model_copy(update={"voice": voice}))
    typer.echo(t("vs_room_saved", room=room))


@node_voice_app.command("talk")
def node_voice_talk() -> None:
    """Push-to-talk from this terminal: speak, then press Enter (at most 25 seconds)."""
    import threading  # noqa: PLC0415

    from nox.node.device.satellite_cli import talk  # noqa: PLC0415

    def wait(seconds: float) -> None:
        done = threading.Event()

        def read() -> None:
            sys.stdin.readline()
            done.set()

        threading.Thread(target=read, daemon=True).start()
        done.wait(seconds)

    typer.echo("Listening - speak now, then press Enter.")
    typer.echo(talk(_node_home(), wait=wait))


@node_obs_app.command("password")
def node_obs_password(
    clear: bool = typer.Option(False, "--clear", help="Remove the stored password."),
) -> None:
    """Store the obs-websocket password in this device's keyring (asked, never shown)."""
    from nox.node.device.cli.runtime import secret_store  # noqa: PLC0415
    from nox.node.device.satellite_cli import SatelliteCliError, obs_password  # noqa: PLC0415

    secret = None if clear else typer.prompt("obs-websocket password", hide_input=True)
    try:
        typer.echo(obs_password(secret_store(), secret, clear=clear))
    except SatelliteCliError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


@node_obs_app.command("resume")
def node_obs_resume() -> None:
    """After the panic button: let Nox change OBS on this device again."""
    from nox.node.device.satellite_cli import SatelliteCliError, obs_resume  # noqa: PLC0415

    try:
        typer.echo(obs_resume(_node_home()))
    except SatelliteCliError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


@node_app.command("overlay")
def node_overlay(variant: str = typer.Option("", help="A pet variant, e.g. sprite:<id>.")) -> None:
    """The URL for an OBS browser source on this PC: the pet, from the Nox at home. No secret in
    it - this node fills in its own read-only credential."""
    from nox.node.device.satellite_cli import SatelliteCliError, overlay_line  # noqa: PLC0415

    try:
        typer.echo(overlay_line(_node_home(), variant=variant))
    except SatelliteCliError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


sandbox_app = typer.Typer(help="The command sandbox (Windows: AppContainer access rights).")
app.add_typer(sandbox_app, name="sandbox")


@sandbox_app.command("reset")
def sandbox_reset() -> None:
    """Remove every access right Nox granted its sandbox on runtime folders (also run on
    uninstall). Harmless to run twice; Nox grants them again when it next needs them."""
    from nox.sandbox.windows import RuntimeGrants  # noqa: PLC0415

    grants = RuntimeGrants()
    # The legacy check reads the manifest, so it runs before `reset` empties it.
    legacy = grants.migrate_legacy(force=True)
    removed = grants.reset()
    typer.echo(f"removed {removed} sandbox access right(s) and {legacy} legacy one(s)")


firewall_app = typer.Typer(
    help="Windows: the network rules that keep the sandbox off loopback and the LAN."
)
sandbox_app.add_typer(firewall_app, name="firewall")


def _firewall(action: str) -> None:
    from nox.sandbox.wfp import main as wfp_main  # noqa: PLC0415

    code = wfp_main([action])
    if code:
        raise typer.Exit(code=code)


@firewall_app.command("install")
def sandbox_firewall_install() -> None:
    """Refuses here: prints the protected helper's command (setup adds the rules for you)."""
    _firewall("install")


@firewall_app.command("remove")
def sandbox_firewall_remove() -> None:
    """Refuses here: prints the protected helper's command (uninstall removes the rules)."""
    _firewall("remove")


@firewall_app.command("show")
def sandbox_firewall_show() -> None:
    """Print every rule Nox installs: one line per filter, its container SID and addresses."""
    _firewall("show")


ai_app = typer.Typer(help="The local model: pick, download and check one that fits this machine.")
app.add_typer(ai_app, name="ai")


@ai_app.command("setup")
def ai_setup(
    dry_run: bool = typer.Option(False, "--dry-run", help="Measure and recommend only."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask before the download."),
) -> None:
    """Set up a local model: measure RAM/VRAM, check Ollama, download, probe, save."""
    import asyncio  # noqa: PLC0415

    from nox.entrypoints import build_config  # noqa: PLC0415
    from nox.localai import cli as localai_cli  # noqa: PLC0415
    from nox.settings.layers import resolve_user_config_path  # noqa: PLC0415

    config = build_config(None, None)
    deps = localai_cli.build_cli_deps(config, resolve_user_config_path())
    raise typer.Exit(
        asyncio.run(
            localai_cli.run_local_ai_setup(
                deps=deps,
                dry_run=dry_run,
                assume_yes=yes,
                language=config.identity.ui_language,
            )
        )
    )


eval_app = typer.Typer(help="Benchmarks that measure what Nox can do (source checkout only).")
app.add_typer(eval_app, name="eval")


@eval_app.command(
    "kann-alles",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
def eval_kann_alles(ctx: typer.Context) -> None:
    """Run the capability benchmark (tasks, answer quality, latency).

    Options go to the runner unchanged; `python evals/run_kann_alles.py --help` lists them.

    The benchmark lives next to the source (`evals/`), not in an installed package: it boots a core
    in a temporary world and is a development tool.
    """
    runner = Path(__file__).resolve().parents[2] / "evals" / "run_kann_alles.py"
    if not runner.is_file():
        typer.echo("The benchmark ships with the source checkout (evals/), not with this install.")
        raise typer.Exit(code=1)
    import runpy

    namespace = runpy.run_path(str(runner))
    raise typer.Exit(code=int(namespace["main"](list(ctx.args))))


def main() -> None:
    try:
        app()
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
