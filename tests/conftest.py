"""Fixtures for every test suite.

Each test runs against its own Nox folder. Without this, a test that resolves the user layer, the
runtime directory or the secret store would read - or write - the real ones of whoever runs the
suite: their `user.yaml`, and on a Linux machine without a keyring their `secrets.json`.

The whole suite is also cut off from the machine's keyring and from the network beyond loopback,
in this process and in every Python process a test starts (`tests/_guard`).
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

#: Before anything under test is imported. The folder goes on the path of child processes too.
_GUARD = str(Path(__file__).parent / "_guard")
sys.path.insert(0, _GUARD)
os.environ["PYTHONPATH"] = os.pathsep.join(
    entry for entry in (_GUARD, os.environ.get("PYTHONPATH")) if entry
)

import nox_test_guard  # noqa: E402 - needs the path above

nox_test_guard.install()


@pytest.fixture(autouse=True)
def _cut_off_from_the_machine(request: pytest.FixtureRequest) -> Iterator[None]:
    """Each test gets an empty keyring. Only a test marked `network` - deselected unless asked
    for - may leave loopback; the real keyring stays out of reach for that one as well."""
    import keyring

    keyring.set_keyring(nox_test_guard.MemoryKeyring())
    nox_test_guard.network_allowed(request.node.get_closest_marker("network") is not None)
    try:
        yield
    finally:
        nox_test_guard.network_allowed(False)


@pytest.fixture(autouse=True)
def _private_logging_off() -> Iterator[None]:
    """Private logging is a switch of the whole process: a test that turns it on would hide the
    log values every later test reads."""
    from nox.core.logging import set_private_logging

    set_private_logging(False)
    yield
    set_private_logging(False)


@pytest.fixture(autouse=True)
def _isolated_nox_home(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Path]:
    home = tmp_path_factory.mktemp("nox-home")
    monkeypatch.setenv("NOX_HOME", str(home))
    monkeypatch.delenv("NOX_USER_CONFIG", raising=False)
    # No test plays, pauses or turns up anything on the machine it runs on.
    monkeypatch.setenv("NOX_MEDIA_DRY_RUN", "1")
    # And none changes how Windows scales the process it runs in.
    monkeypatch.setenv("NOX_DPI_DRY_RUN", "1")
    yield home


@pytest.fixture(autouse=True, scope="session")
def _sandbox_grants_outlive_no_test(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[None]:
    """Windows: every runtime ACE a test's AppContainer grants is recorded in ONE manifest for the
    whole session and removed when it ends.

    With the per-test Nox folder above, each test had its own manifest: an ACE granted on the real
    interpreter folder was recorded in a folder that was deleted right after, so nothing ever
    removed it - and a container-SID ACE on the interpreter makes low-integrity Python fail to
    start, which made the later process tests fail or wait on a child that never came up.
    """
    if sys.platform != "win32":
        yield
        return
    from nox.sandbox import windows

    manifest = tmp_path_factory.mktemp("sandbox-grants") / "acl-grants.json"
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(windows, "default_grants_manifest", lambda: manifest)
        try:
            yield
        finally:
            windows.RuntimeGrants(manifest).reset()


#: How long before pytest-timeout fires the test that is still running is named on stderr.
_NAME_BEFORE_TIMEOUT_S = 2.0


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item: pytest.Item, nextitem: pytest.Item | None) -> Iterator[None]:
    """Name a test that is about to hit its timeout.

    With `-q` and `timeout_method = "thread"`, pytest-timeout dumps every thread's stack and ends
    the process - the progress dots never say which test it was (a Windows run once stopped at
    71 % with nothing but stacks). Shortly before the timeout this prints the test's id, so the
    log names it. A test that finishes in time prints nothing.
    """
    import threading

    marker = item.get_closest_marker("timeout")
    raw = marker.args[0] if marker is not None and marker.args else item.config.getini("timeout")
    try:
        limit = float(raw or 0)
    except (TypeError, ValueError):
        limit = 0.0
    timer: threading.Timer | None = None
    if limit > _NAME_BEFORE_TIMEOUT_S:

        def name_it() -> None:
            sys.stderr.write(
                f"\n+++ still running after {limit - _NAME_BEFORE_TIMEOUT_S:g} s: {item.nodeid}\n"
            )
            sys.stderr.flush()

        timer = threading.Timer(limit - _NAME_BEFORE_TIMEOUT_S, name_it)
        timer.daemon = True
        timer.start()
    try:
        yield
    finally:
        if timer is not None:
            timer.cancel()
