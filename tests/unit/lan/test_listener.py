"""The listener over time (`nox.lan.install.LanListener`): start, re-check, reload, and what the
health check says in each state. Certificates and servers are stand-ins; nothing listens."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nox.core.events import HealthStatus
from nox.ipc.errors import IpcError
from nox.lan.devices import LanDevices
from nox.lan.homenet import HomeNetworkError
from nox.lan.install import (
    EmptyRequest,
    LanListener,
    LanRuntime,
    PairStartRequest,
    _add_health_check,
    _home_for,
    _register_requests,
)
from nox.lan.tls import KeyNotProtectedError, TlsMaterial, ensure_tls
from nox.security.access import Allow, Refuse


def material(serial: int) -> TlsMaterial:
    return TlsMaterial(
        cert_file=Path("server.crt"),
        key_file=Path("server.key"),
        ca_file=Path("ca.crt"),
        ca_der=b"",
        fingerprint="AA:BB",
        names=("localhost",),
        addresses=("127.0.0.1", "192.168.1.20"),
        server_serial=serial,
    )


class FakeServer:
    def __init__(self, serial: int, *, fail: bool = False) -> None:
        self.serial = serial
        self.fail = fail
        self.started = False
        self.stopped = False

    @property
    def port(self) -> int:
        return 50000 + self.serial

    async def start(self) -> None:
        if self.fail:
            raise OSError("address already in use")
        self.started = True

    async def stop(self) -> None:
        self.stopped = True


class Certificates:
    """Hands out the next prepared answer: material, or an exception to raise."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)

    def __call__(self) -> TlsMaterial:
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        if callable(answer):
            return answer()
        return answer


@pytest.fixture
def runtime(devices: LanDevices) -> LanRuntime:
    return LanRuntime(devices=devices, enabled=True, port=0)


def listener(
    runtime: LanRuntime,
    certs: Certificates,
    built: list[FakeServer],
    *,
    fail_on: int = -1,
    sleep: Any = None,
    timeout_s: float = 5.0,
) -> LanListener:
    # The default is generous on purpose: a loaded CI runner can need more than a fraction of a
    # second to schedule the certificate thread. Only the hanging-resolver tests need it short.
    def build(m: TlsMaterial) -> FakeServer:
        server = FakeServer(m.server_serial, fail=m.server_serial == fail_on)
        built.append(server)
        return server

    if sleep is None:
        return LanListener(runtime, make_tls=certs, build=build, timeout_s=timeout_s)
    return LanListener(runtime, make_tls=certs, build=build, timeout_s=timeout_s, sleep=sleep)


async def test_starts_and_reports_the_port(runtime: LanRuntime) -> None:
    built: list[FakeServer] = []
    assert await listener(runtime, Certificates(material(1)), built).start()
    assert runtime.running and built[0].started
    assert runtime.port == 50001
    assert runtime.urls() == ["https://192.168.1.20:50001/dashboard/"]


@pytest.mark.parametrize(
    "failure",
    [
        KeyNotProtectedError("ca.key could not be made owner-only"),
        OSError("resolver"),
        ValueError("bad pem"),
    ],
    ids=["key-unprotected", "os-error", "bad-pem"],
)
async def test_no_certificate_means_no_listener(runtime: LanRuntime, failure: Exception) -> None:
    built: list[FakeServer] = []
    assert not await listener(runtime, Certificates(failure), built).start()
    assert built == []  # fail closed: nothing was even built
    assert not runtime.running
    assert runtime.error.startswith("certificates:") and type(failure).__name__ in runtime.error


async def test_a_damaged_authority_is_an_error_not_a_new_authority(
    runtime: LanRuntime, tmp_path: Path
) -> None:
    folder = tmp_path / "tls"
    ensure_tls(folder, names=("localhost",), addresses=("127.0.0.1",))
    (folder / "ca.crt").write_bytes(b"-----BEGIN CERTIFICATE-----\nMIIB")
    built: list[FakeServer] = []
    lan = LanListener(
        runtime,
        make_tls=lambda: ensure_tls(folder, names=("localhost",), addresses=("127.0.0.1",)),
        build=lambda m: built.append(FakeServer(1)) or built[-1],
    )

    assert not await lan.start()

    assert built == [] and "CaDamagedError" in runtime.error
    assert (folder / "ca.crt").read_bytes() == b"-----BEGIN CERTIFICATE-----\nMIIB"


async def test_a_hanging_resolver_cannot_hold_the_start(runtime: LanRuntime) -> None:
    def slow() -> TlsMaterial:
        time.sleep(1.0)
        return material(1)

    built: list[FakeServer] = []
    started = time.monotonic()
    assert not await listener(runtime, Certificates(slow), built, timeout_s=0.2).start()
    assert time.monotonic() - started < 0.9
    assert "TimeoutError" in runtime.error and built == []


async def test_a_port_in_use_is_reported(runtime: LanRuntime) -> None:
    built: list[FakeServer] = []
    assert not await listener(runtime, Certificates(material(1)), built, fail_on=1).start()
    assert not runtime.running and "address already in use" in runtime.error


async def test_the_same_certificate_keeps_the_listener(runtime: LanRuntime) -> None:
    built: list[FakeServer] = []
    lan = listener(runtime, Certificates(material(1), material(1)), built)
    await lan.start()
    await lan.recheck()
    assert len(built) == 1 and not built[0].stopped


async def test_a_new_certificate_restarts_the_listener(runtime: LanRuntime) -> None:
    """A new serial - new addresses, a renamed machine, the end of validity near - is only served
    by a restarted listener."""
    built: list[FakeServer] = []
    lan = listener(runtime, Certificates(material(1), material(2)), built)
    await lan.start()
    await lan.recheck()
    assert [s.serial for s in built] == [1, 2]
    assert built[0].stopped and built[1].started
    assert runtime.server is built[1] and runtime.tls is not None and runtime.tls.server_serial == 2


async def test_a_failed_check_while_serving_is_a_warning_that_clears(runtime: LanRuntime) -> None:
    built: list[FakeServer] = []
    lan = listener(runtime, Certificates(material(1), OSError("resolver down"), material(1)), built)
    await lan.start()
    await lan.recheck()
    assert runtime.running and runtime.error == ""
    assert "resolver down" in runtime.warning
    await lan.recheck()
    assert runtime.warning == "" and runtime.running


async def test_a_listener_that_never_started_comes_up_on_a_later_check(runtime: LanRuntime) -> None:
    built: list[FakeServer] = []
    lan = listener(runtime, Certificates(OSError("resolver down"), material(1)), built)
    assert not await lan.start()
    await lan.recheck()
    assert runtime.running and runtime.error == ""


# ---- the health check ------------------------------------------------------------------------


class FakeHealth:
    def __init__(self) -> None:
        self.checks: dict[str, Any] = {}

    def add_check(self, check: Any) -> None:
        self.checks[check.name] = check


class FakeCore:
    def __init__(self) -> None:
        self.health = FakeHealth()


async def probe(runtime: LanRuntime) -> tuple[HealthStatus, str]:
    core = FakeCore()
    _add_health_check(core, runtime)
    check = core.health.checks["lan"]
    return await check.probe()


async def test_health_follows_the_listener(runtime: LanRuntime) -> None:
    assert (await probe(runtime))[0] is HealthStatus.LIMITED  # starting
    runtime.error = "certificates: OSError: x"
    assert (await probe(runtime)) == (HealthStatus.UNAVAILABLE, "lan_failed")
    runtime.server, runtime.error = FakeServer(1), ""
    assert (await probe(runtime)) == (HealthStatus.AVAILABLE, "ok")
    runtime.warning = "certificates: OSError: resolver down"
    assert (await probe(runtime)) == (HealthStatus.LIMITED, "lan_cert_check_failed")


# ---- what must hold over time -----------------------------------------------------------------


async def test_a_hanging_resolver_during_a_recheck_keeps_the_listener(runtime: LanRuntime) -> None:
    def slow() -> TlsMaterial:
        time.sleep(1.0)
        return material(1)

    built: list[FakeServer] = []
    lan = listener(runtime, Certificates(material(1), slow), built, timeout_s=0.2)
    await lan.start()
    await lan.recheck()
    assert runtime.running and runtime.server is built[0] and not built[0].stopped
    assert runtime.error == "" and "TimeoutError" in runtime.warning


async def test_a_key_that_cannot_be_protected_keeps_the_listener_off(
    runtime: LanRuntime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fail closed, end to end with the real certificate code: when the owner-only protection of
    the key cannot be applied, nothing is built and nothing listens."""
    from nox.ipc import tokens
    from nox.lan.tls import ensure_tls

    monkeypatch.setattr(tokens, "restrict_to_owner", lambda _path: False)

    def make() -> TlsMaterial:
        return ensure_tls(tmp_path / "tls", names=("localhost",), addresses=("127.0.0.1",))

    built: list[FakeServer] = []
    lan = listener(runtime, Certificates(make), built)
    assert not await lan.start()
    assert built == [] and not runtime.running
    assert "KeyNotProtectedError" in runtime.error
    assert not (tmp_path / "tls" / "ca.key").exists()
    assert (await probe(runtime))[0] is HealthStatus.UNAVAILABLE


async def test_the_watcher_never_reports_a_serving_listener_as_off(runtime: LanRuntime) -> None:
    """The review's case: one failed re-check used to leave an error behind that a later check
    with the same serial never cleared, so the health check said "unavailable" for good while the
    listener served. Every round here is followed by what the health check says."""
    answers = Certificates(
        material(1),  # start
        RuntimeError("unforeseen"),  # a round fails in a way nobody planned for
        OSError("resolver down"),  # the usual failed check
        material(1),  # the same certificate again
    )
    built: list[FakeServer] = []
    seen: list[HealthStatus] = []

    async def next_round(_interval: float) -> None:
        seen.append((await probe(runtime))[0])
        if not answers.answers:
            raise asyncio.CancelledError

    lan = listener(runtime, answers, built, sleep=next_round)
    with pytest.raises(asyncio.CancelledError):
        await lan.run(interval_s=600.0)
    assert seen == [
        HealthStatus.AVAILABLE,
        HealthStatus.LIMITED,
        HealthStatus.LIMITED,
        HealthStatus.AVAILABLE,
    ]
    assert len(built) == 1 and runtime.server is built[0] and runtime.error == ""


# ---- only in a home network -------------------------------------------------------------------


class Home:
    """Stands in for `HomeNetworks`: where the machine is, as the test says."""

    def __init__(self, *, at_home: bool = True, known: bool = True) -> None:
        self.here = at_home
        self.remembered = known
        self.adopted = 0
        self.several = False
        self.networks = ""

    def known(self) -> bool:
        return self.remembered

    def at_home(self) -> bool:
        return self.here or not self.remembered

    def remember(self, *, confirmed: str = "") -> None:
        if self.several and confirmed != self.networks:
            raise HomeNetworkError(
                "more than one network", reason="several_networks", networks=self.networks
            )
        self.adopted += 1
        self.remembered = self.here = True


def homed(
    runtime: LanRuntime, home: Any, built: list[FakeServer], *answers: Any, paired: bool = False
) -> LanListener:
    certs = Certificates(*answers or (material(1),) * 6)

    def build(m: TlsMaterial) -> FakeServer:
        built.append(FakeServer(m.server_serial))
        return built[-1]

    return LanListener(runtime, make_tls=certs, build=build, home=home, paired=lambda: paired)


async def test_in_a_foreign_network_nothing_listens(runtime: LanRuntime) -> None:
    built: list[FakeServer] = []
    assert not await homed(runtime, Home(at_home=False), built).start()

    assert built == [] and runtime.server is None
    assert runtime.paused and runtime.error == ""
    assert (await probe(runtime)) == (HealthStatus.LIMITED, "lan_paused")


async def test_a_network_change_stops_the_listener_and_coming_home_starts_it(
    runtime: LanRuntime,
) -> None:
    built: list[FakeServer] = []
    home = Home()
    lan = homed(runtime, home, built)
    assert await lan.start()

    home.here = False
    await lan.check_network()
    assert built[0].stopped and runtime.server is None and runtime.paused
    await lan.recheck()  # the certificate round must not bring it back
    assert len(built) == 1 and runtime.server is None

    home.here = True
    await lan.check_network()
    assert len(built) == 2 and built[1].started and runtime.server is built[1]
    assert not runtime.paused


async def test_no_check_takes_a_network_as_home_on_its_own(runtime: LanRuntime) -> None:
    """Devices paired before networks were kept: the first network after the update could be
    anybody's, so it waits for a person."""
    built: list[FakeServer] = []
    home = Home(known=False)
    lan = homed(runtime, home, built, paired=True)

    assert not await lan.start()
    await lan.recheck()
    await lan.check_network()

    assert home.adopted == 0 and built == [] and runtime.paused

    await lan.adopt_network()  # the person says so
    assert home.adopted == 1 and runtime.server is built[0]


async def test_without_paired_devices_nothing_is_remembered_on_its_own(
    runtime: LanRuntime,
) -> None:
    home = Home(known=False)
    assert await homed(runtime, home, []).start()
    assert home.adopted == 0


async def test_pairing_here_makes_a_paused_listener_serve(runtime: LanRuntime) -> None:
    built: list[FakeServer] = []
    home = Home(at_home=False)
    lan = homed(runtime, home, built)
    await lan.start()

    await lan.adopt_network()

    assert home.adopted == 1 and runtime.server is built[0] and not runtime.paused


async def test_a_network_that_cannot_be_judged_counts_as_foreign(runtime: LanRuntime) -> None:
    class Broken(Home):
        def at_home(self) -> bool:
            raise RuntimeError("no answer")

    built: list[FakeServer] = []
    assert not await homed(runtime, Broken(), built).start()
    assert built == [] and runtime.paused


def test_home_networks_are_only_asked_where_it_matters(tmp_path: Path) -> None:
    assert _home_for("0.0.0.0", nox_os=False, data_dir=tmp_path) is not None
    for loopback in ("127.0.0.1", "::1", "localhost"):
        assert _home_for(loopback, nox_os=False, data_dir=tmp_path) is None
    # A headless Nox-OS box has nobody at it who could say "this is home now".
    assert _home_for("0.0.0.0", nox_os=True, data_dir=tmp_path) is None


async def test_pairing_at_this_computer_resumes_and_is_the_way_back(
    runtime: LanRuntime,
) -> None:
    """Never locked out: paused (a new router, say), the person pairs at the computer itself."""
    built: list[FakeServer] = []
    home = Home(at_home=False)
    lan = homed(runtime, home, built)
    runtime.listener = lan
    await lan.start()
    handlers: dict[str, Any] = {}
    asked: list[str] = []

    class Pins:
        async def admin(self, client: Any, pin: str | None, action: str, **_kw: Any) -> Any:
            asked.append(action)
            return Allow() if pin == "246810" else Refuse("pin_required")

    core = SimpleNamespace(
        registry=SimpleNamespace(
            register=lambda name, _model, handler, **_kw: handlers.__setitem__(name, handler),
            policy=SimpleNamespace(pins=Pins()),
        ),
        security=SimpleNamespace(gate=SimpleNamespace(is_required=lambda: True)),
    )
    _register_requests(core, runtime)
    here = SimpleNamespace(role="shell", client_id="terminal", client=None)

    status = await handlers["lan.status"](here, EmptyRequest())
    assert status["paused"] and status["running"] and status["urls"] == []
    # The message names both ways to confirm a network.
    assert "home network" in status["warning"]
    assert "Devices" in status["warning"] and "`nox pair`" in status["warning"]

    with pytest.raises(IpcError):
        await handlers["lan.pair.start"](here, PairStartRequest(pin="000000"))
    assert home.adopted == 0 and runtime.paused

    paired = await handlers["lan.pair.start"](here, PairStartRequest(pin="246810"))
    assert home.adopted == 1 and not runtime.paused and paired["code"]


async def test_a_paired_device_cannot_declare_a_network_home(runtime: LanRuntime) -> None:
    home = Home()
    lan = homed(runtime, home, [])
    runtime.listener = lan
    await lan.start()
    handlers: dict[str, Any] = {}

    class Pins:
        async def admin(self, *_a: Any, **_kw: Any) -> Any:
            return Allow()

    core = SimpleNamespace(
        registry=SimpleNamespace(
            register=lambda name, _model, handler, **_kw: handlers.__setitem__(name, handler),
            policy=SimpleNamespace(pins=Pins()),
        )
    )
    _register_requests(core, runtime)
    device = SimpleNamespace(role="device", client_id="device:abc", client=None)

    await handlers["lan.pair.start"](device, PairStartRequest())

    assert home.adopted == 0


async def test_a_pairing_whose_network_cannot_be_kept_is_refused(runtime: LanRuntime) -> None:
    class Unwritable(Home):
        def remember(self, **_kw: Any) -> None:
            raise HomeNetworkError("the home network could not be saved")

    home = Unwritable(known=False)
    lan = homed(runtime, home, [], paired=False)
    runtime.listener = lan
    await lan.start()
    handlers: dict[str, Any] = {}

    class Pins:
        async def admin(self, *_a: Any, **_kw: Any) -> Any:
            return Allow()

    core = SimpleNamespace(
        registry=SimpleNamespace(
            register=lambda name, _model, handler, **_kw: handlers.__setitem__(name, handler),
            policy=SimpleNamespace(pins=Pins()),
        )
    )
    _register_requests(core, runtime)
    codes: list[str] = []
    start = runtime.devices.start

    async def counted(**kwargs: Any) -> Any:
        codes.append("code")
        return await start(**kwargs)

    runtime.devices.start = counted  # type: ignore[method-assign]

    with pytest.raises(IpcError, match="could not be saved"):
        await handlers["lan.pair.start"](
            SimpleNamespace(role="dashboard", client_id="dashboard:1", client=None),
            PairStartRequest(),
        )
    assert codes == []


async def test_the_pause_says_when_more_than_one_network_is_connected(
    runtime: LanRuntime,
) -> None:
    home = Home(at_home=False)
    home.several = True
    runtime.listener = homed(runtime, home, [])
    await runtime.listener.start()
    handlers: dict[str, Any] = {}
    core = SimpleNamespace(
        registry=SimpleNamespace(
            register=lambda name, _model, handler, **_kw: handlers.__setitem__(name, handler)
        ),
        security=SimpleNamespace(gate=SimpleNamespace(is_required=lambda: False)),
    )
    _register_requests(core, runtime)

    status = await handlers["lan.status"](SimpleNamespace(role="shell"), EmptyRequest())

    assert "more than one network" in status["warning"]


def _asked(runtime: LanRuntime) -> dict[str, Any]:
    """The request handlers, with a person who passes the PIN check."""
    handlers: dict[str, Any] = {}

    class Pins:
        async def admin(self, *_a: Any, **_kw: Any) -> Any:
            return Allow()

    core = SimpleNamespace(
        registry=SimpleNamespace(
            register=lambda name, _model, handler, **_kw: handlers.__setitem__(name, handler),
            policy=SimpleNamespace(pins=Pins()),
        ),
        security=SimpleNamespace(gate=SimpleNamespace(is_required=lambda: False)),
    )
    _register_requests(core, runtime)
    return handlers


_HERE = SimpleNamespace(role="shell", client_id="terminal", client=None)


@pytest.mark.parametrize("stopped", [True, False])
async def test_switched_off_while_paused_pairing_neither_remembers_nor_listens(
    runtime: LanRuntime, stopped: bool
) -> None:
    built: list[FakeServer] = []
    home = Home(at_home=False)
    runtime.listener = homed(runtime, home, built)
    await runtime.listener.start()
    handlers = _asked(runtime)

    runtime.enabled = False  # the security PIN was removed
    if stopped:
        await runtime.stop()
        assert not runtime.paused and not runtime.running

    with pytest.raises(IpcError) as refused:
        await handlers["lan.pair.start"](_HERE, PairStartRequest())
    assert refused.value.details == {"reason": "off"}
    await runtime.listener.adopt_network()
    assert home.adopted == 0 and built == [] and runtime.server is None


async def test_switched_off_while_the_network_is_being_judged_nothing_starts(
    runtime: LanRuntime,
) -> None:
    built: list[FakeServer] = []
    home = Home(at_home=False)
    lan = homed(runtime, home, built)
    await lan.start()
    asked, answer = threading.Event(), threading.Event()

    def slowly() -> bool:
        asked.set()
        assert answer.wait(5)
        return True

    home.at_home = slowly  # type: ignore[method-assign]
    check = asyncio.create_task(lan.check_network())
    assert await asyncio.to_thread(asked.wait, 5)
    runtime.enabled = False
    await runtime.stop()
    answer.set()
    await check

    assert built == [] and runtime.server is None and not runtime.paused


async def test_switched_off_while_the_server_is_starting_it_is_stopped_again(
    runtime: LanRuntime,
) -> None:
    starting, go = asyncio.Event(), asyncio.Event()

    class Slow(FakeServer):
        async def start(self) -> None:
            starting.set()
            await go.wait()
            await super().start()

    built: list[FakeServer] = []

    def build(m: TlsMaterial) -> FakeServer:
        built.append(Slow(m.server_serial))
        return built[-1]

    lan = LanListener(runtime, make_tls=Certificates(material(1)), build=build)
    start = asyncio.create_task(lan.start())
    await starting.wait()
    runtime.enabled = False
    await runtime.stop()
    go.set()

    assert not await start
    assert built[0].stopped and runtime.server is None


async def test_a_refused_confirmation_says_why_and_how_many_networks_there_are(
    runtime: LanRuntime,
) -> None:
    class Unread(Home):
        def remember(self, **_kw: Any) -> None:
            raise HomeNetworkError("no router", reason="router_unknown")

    home = Unread(at_home=False)
    home.several = True
    runtime.listener = homed(runtime, home, [])
    await runtime.listener.start()
    handlers = _asked(runtime)

    with pytest.raises(IpcError) as refused:
        await handlers["lan.pair.start"](_HERE, PairStartRequest())

    assert refused.value.details == {"reason": "router_unknown"}
    assert (await handlers["lan.status"](_HERE, EmptyRequest()))["several"] is True


async def test_more_than_one_network_is_told_without_a_pause_and_confirmed_before_saving(
    runtime: LanRuntime,
) -> None:
    built: list[FakeServer] = []
    home = Home()
    home.several, home.networks = True, "set-1"
    runtime.listener = homed(runtime, home, built)
    await runtime.listener.start()
    handlers = _asked(runtime)

    status = await handlers["lan.status"](_HERE, EmptyRequest())
    assert status["several"] is True and status["paused"] is False
    assert status["networks"] == "set-1"

    with pytest.raises(IpcError) as refused:
        await handlers["lan.pair.start"](_HERE, PairStartRequest())
    assert refused.value.details == {"reason": "several_networks", "networks": "set-1"}
    with pytest.raises(IpcError):  # confirmed for another set of networks
        await handlers["lan.pair.start"](_HERE, PairStartRequest(confirmed_networks="set-0"))
    assert home.adopted == 0

    paired = await handlers["lan.pair.start"](_HERE, PairStartRequest(confirmed_networks="set-1"))
    assert home.adopted == 1 and paired["code"]


async def test_a_refusal_for_several_networks_shows_them_in_the_status_at_once(
    runtime: LanRuntime,
) -> None:
    home = Home(at_home=False)
    runtime.listener = homed(runtime, home, [])
    await runtime.listener.start()
    handlers = _asked(runtime)
    home.several, home.networks = True, "set-2"  # a second network since the last look

    with pytest.raises(IpcError):
        await handlers["lan.pair.start"](_HERE, PairStartRequest())

    assert (await handlers["lan.status"](_HERE, EmptyRequest()))["several"] is True
