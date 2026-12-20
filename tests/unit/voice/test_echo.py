"""Echo protection: what kind of output, and the stricter start rule while Nox speaks.

No sound device and no registry value is read here: the probes are driven with fakes, the
platform readers with a fake `winreg` and fake command output.
"""

from __future__ import annotations

import json
import sys
import types
from collections.abc import Callable
from typing import Any

import pytest

from nox.voice import echo
from nox.voice.echo import (
    EchoGuard,
    EchoMode,
    EchoParams,
    Endpoint,
    MacProbe,
    NameProbe,
    OutputKind,
    PactlProbe,
    WindowsEndpointProbe,
    classify_name,
    kind_from_form_factor,
)
from tests.unit.voice import audio_fixtures as fx

FRAME = fx.SR * 30 // 1000


class FakeProbe:
    def __init__(self, kind: OutputKind = OutputKind.LOUDSPEAKER) -> None:
        self.answer = kind
        self.asked: list[str] = []
        self.fail: Exception | None = None

    def kind(self, device: str) -> OutputKind:
        self.asked.append(device)
        if self.fail is not None:
            raise self.fail
        return self.answer


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def make_guard(
    kind: OutputKind = OutputKind.LOUDSPEAKER,
    *,
    mode: EchoMode = EchoMode.AUTO,
    **params: Any,
) -> EchoGuard:
    guard = EchoGuard(params=EchoParams(mode=mode, **params), probe=FakeProbe(kind))
    guard.detect()
    return guard


# ---- what a device name says --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Speakers (Example Audio)", OutputKind.LOUDSPEAKER),
        ("Lautsprecher (Beispiel Audio)", OutputKind.LOUDSPEAKER),
        ("Haut-parleurs (Exemple)", OutputKind.LOUDSPEAKER),
        ("Altavoces (Ejemplo)", OutputKind.LOUDSPEAKER),
        ("Soundbar", OutputKind.LOUDSPEAKER),
        ("Headphones (Example USB)", OutputKind.HEADPHONES),
        ("Kopfhörer (Beispiel)", OutputKind.HEADPHONES),
        ("Example Headset Earphone", OutputKind.HEADPHONES),
        ("Buds Hands-Free AG Audio", OutputKind.HEADPHONES),
        ("Example AirPods", OutputKind.HEADPHONES),
        ("Headset Speaker", OutputKind.HEADPHONES),  # headphone words win
        ("Virtual Cable Input", OutputKind.UNKNOWN),
        ("Loopback Device", OutputKind.UNKNOWN),
        ("HDMI Output", OutputKind.UNKNOWN),
        ("", OutputKind.UNKNOWN),
    ],
)
def test_a_device_name_is_classified_by_its_words(name: str, expected: OutputKind) -> None:
    assert classify_name(name) is expected


@pytest.mark.parametrize(
    ("form_factor", "name", "expected"),
    [
        (1, "Speakers", OutputKind.LOUDSPEAKER),
        (3, "Headphones", OutputKind.HEADPHONES),
        (5, "Headset", OutputKind.HEADPHONES),
        (6, "Handset", OutputKind.HEADPHONES),
        (9, "Monitor", OutputKind.UNKNOWN),
        (0, "Remote", OutputKind.UNKNOWN),
        (2, "Line", OutputKind.UNKNOWN),
        (4, "Microphone", OutputKind.UNKNOWN),
        (7, "Passthrough", OutputKind.UNKNOWN),
        (8, "S/PDIF", OutputKind.UNKNOWN),
        (10, "Other", OutputKind.UNKNOWN),
        (99, "Future", OutputKind.UNKNOWN),
        (1, "Headphones", OutputKind.HEADPHONES),  # jack sensing renamed the endpoint only
        (1, "Kopfhörer", OutputKind.HEADPHONES),
        (3, "Speakers", OutputKind.HEADPHONES),  # a headphone factor is never overruled
        (1, "Virtual Cable", OutputKind.UNKNOWN),
        (3, "Voicemeeter Input", OutputKind.UNKNOWN),
    ],
)
def test_the_windows_form_factor_decides_unless_the_name_says_otherwise(
    form_factor: int, name: str, expected: OutputKind
) -> None:
    assert kind_from_form_factor(form_factor, name) is expected


def test_the_name_probe_resolves_the_setting_first() -> None:
    assert NameProbe().kind("Beispiel Kopfhörer") is OutputKind.HEADPHONES
    probe = NameProbe(resolve=lambda setting: f"Speakers for {setting}")
    assert probe.kind("desk") is OutputKind.LOUDSPEAKER


# ---- Windows ----------------------------------------------------------------------------------


def endpoint(name: str, adapter: str, form_factor: int, *, active: bool = True) -> Endpoint:
    return Endpoint(name=name, adapter=adapter, form_factor=form_factor, active=active)


def windows_probe(endpoints: list[Endpoint], resolved: str) -> WindowsEndpointProbe:
    return WindowsEndpointProbe(lambda: endpoints, lambda _setting: resolved)


def test_a_device_is_matched_to_its_endpoint_by_the_full_friendly_name() -> None:
    probe = windows_probe(
        [
            endpoint("Speakers", "Example Audio", 1),
            endpoint("Headphones", "Example Audio", 3),
        ],
        "Headphones (Example Audio)",
    )
    assert probe.kind("") is OutputKind.HEADPHONES


def test_the_match_ignores_case_and_inactive_endpoints() -> None:
    probe = windows_probe(
        [
            endpoint("Speakers", "Example Audio", 1, active=False),
            endpoint("Headphones", "Example Audio", 3),
        ],
        "SPEAKERS (example audio)",
    )
    assert probe.kind("") is OutputKind.LOUDSPEAKER  # inactive one skipped: nothing matches


def test_an_mme_name_cut_to_31_characters_still_matches() -> None:
    full = "Headphones (Example Wireless Audio Device)"
    probe = windows_probe([endpoint("Headphones", "Example Wireless Audio Device", 3)], full[:31])
    assert len(full[:31]) == 31
    assert probe.kind("") is OutputKind.HEADPHONES


def test_a_short_name_is_never_matched_as_a_prefix() -> None:
    # "Speakers" is the start of this endpoint's name, but not a cut-off MME name: no match, so
    # the words of the name decide (and they say loudspeakers, whatever that endpoint is).
    probe = windows_probe([endpoint("Speakers", "Example Audio", 3)], "Speakers")
    assert probe.kind("") is OutputKind.LOUDSPEAKER


def test_two_endpoints_with_one_name_and_different_kinds_cannot_be_told_apart() -> None:
    probe = windows_probe(
        [endpoint("Output", "Example Audio", 1), endpoint("Output", "Example Audio", 3)],
        "Output (Example Audio)",
    )
    assert probe.kind("") is OutputKind.UNKNOWN


def test_two_endpoints_with_one_name_and_one_kind_are_fine() -> None:
    probe = windows_probe(
        [endpoint("Speakers", "Example Audio", 1), endpoint("Speakers", "Example Audio", 1)],
        "Speakers (Example Audio)",
    )
    assert probe.kind("") is OutputKind.LOUDSPEAKER


def test_an_unresolvable_device_is_unknown() -> None:
    assert windows_probe([endpoint("Speakers", "A", 1)], "").kind("x") is OutputKind.UNKNOWN


def test_no_matching_endpoint_falls_back_to_the_words_in_the_name() -> None:
    probe = windows_probe([endpoint("Speakers", "Other", 1)], "Kopfhörer (Beispiel)")
    assert probe.kind("") is OutputKind.HEADPHONES


class FakeRegistry:
    """The few `winreg` calls `read_windows_endpoints` makes, over a dict of endpoints."""

    HKEY_LOCAL_MACHINE = object()

    def __init__(self, tree: dict[str, dict[str, Any]], properties: dict[str, dict[str, Any]]):
        self.tree = tree
        self.properties = properties

    class _Key:
        def __init__(self, values: dict[str, Any]) -> None:
            self.values = values

        def __enter__(self) -> FakeRegistry._Key:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

    def OpenKey(self, root: Any, path: str) -> Any:  # noqa: N802 - mirrors winreg
        if root is self.HKEY_LOCAL_MACHINE:
            return self._Key({})
        if path in self.tree:
            return self._Key(self.tree[path])
        guid = path.removesuffix(r"\Properties")
        if path.endswith(r"\Properties") and guid in self.properties:
            return self._Key(self.properties[guid])
        raise FileNotFoundError(path)

    def EnumKey(self, key: Any, index: int) -> str:  # noqa: N802
        names = sorted(self.tree)
        if index >= len(names):
            raise OSError("no more")
        return names[index]

    def QueryValueEx(self, key: Any, name: str) -> tuple[Any, int]:  # noqa: N802
        if name not in key.values:
            raise FileNotFoundError(name)
        return key.values[name], 0


def registry(monkeypatch: pytest.MonkeyPatch, fake: FakeRegistry) -> None:
    monkeypatch.setitem(sys.modules, "winreg", fake)
    monkeypatch.setattr(sys, "platform", "win32")


FF = echo._PKEY_FORM_FACTOR
NAME = echo._PKEY_ENDPOINT_NAME
ADAPTER = echo._PKEY_ADAPTER_NAME


def test_the_registry_reader_builds_endpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeRegistry(
        tree={"{a}": {"DeviceState": 1}, "{b}": {"DeviceState": 4}},
        properties={
            "{a}": {FF: 3, NAME: "Headphones", ADAPTER: "Example Audio"},
            "{b}": {FF: 1, NAME: "Speakers", ADAPTER: "Example Audio"},
        },
    )
    registry(monkeypatch, fake)

    found = echo.read_windows_endpoints()

    assert found == [
        Endpoint("Headphones", "Example Audio", 3, active=True),
        Endpoint("Speakers", "Example Audio", 1, active=False),  # state 4: not plugged in
    ]
    assert found[0].friendly_name == "Headphones (Example Audio)"


def test_an_endpoint_without_an_adapter_name_keeps_its_own_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeRegistry(
        tree={"{a}": {"DeviceState": 1}},
        properties={"{a}": {FF: 1, NAME: "Speakers"}},
    )
    registry(monkeypatch, fake)

    [only] = echo.read_windows_endpoints()

    assert (only.adapter, only.friendly_name) == ("", "Speakers")


def test_an_unreadable_or_odd_endpoint_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeRegistry(
        tree={"{a}": {"DeviceState": 1}, "{b}": {"DeviceState": 1}, "{c}": {"DeviceState": 1}},
        properties={
            "{a}": {NAME: "No form factor"},
            "{b}": {FF: "three", NAME: "Wrong type"},
            "{c}": {FF: 1, NAME: "Fine", ADAPTER: "X"},
        },
    )
    registry(monkeypatch, fake)

    assert [e.name for e in echo.read_windows_endpoints()] == ["Fine"]


def test_the_registry_reader_gives_nothing_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert echo.read_windows_endpoints() == []


@pytest.mark.skipif(sys.platform != "win32", reason="reads the Windows registry")
def test_the_real_registry_can_be_read_without_error() -> None:
    for item in echo.read_windows_endpoints():
        assert isinstance(item.form_factor, int)
        assert item.name


# ---- resolving the device name ------------------------------------------------------------------


def fake_sounddevice(
    monkeypatch: pytest.MonkeyPatch, *, wasapi_default: int = 2, default: int | None = 0
) -> None:
    devices = [
        {"name": "Mapper", "max_output_channels": 2, "max_input_channels": 0, "hostapi": 0},
        {"name": "Wired Speakers", "max_output_channels": 2, "max_input_channels": 0, "hostapi": 0},
        {
            "name": "Speakers (Example Audio)",
            "max_output_channels": 2,
            "max_input_channels": 0,
            "hostapi": 1,
        },
    ]
    module = types.SimpleNamespace(
        query_devices=lambda index=None: devices if index is None else devices[index],
        query_hostapis=lambda: [
            {"name": "MME", "default_output_device": 0},
            {"name": "Windows WASAPI", "default_output_device": wasapi_default},
        ],
        default=types.SimpleNamespace(device=(None, default)),
    )
    monkeypatch.setitem(sys.modules, "sounddevice", module)


def test_the_default_output_is_the_wasapi_default(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_sounddevice(monkeypatch)
    assert echo.resolve_output_name("") == "Speakers (Example Audio)"


def test_without_a_wasapi_default_the_portaudio_default_is_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sounddevice(monkeypatch, wasapi_default=-1, default=1)
    assert echo.resolve_output_name("") == "Wired Speakers"


def test_a_named_output_resolves_to_its_full_name(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_sounddevice(monkeypatch)
    assert echo.resolve_output_name("wired") == "Wired Speakers"


def test_an_output_that_cannot_be_resolved_gives_an_empty_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sounddevice(monkeypatch)
    assert echo.resolve_output_name("no such device") == ""
    monkeypatch.setitem(sys.modules, "sounddevice", None)  # not installed
    assert echo.resolve_output_name("") == ""


# ---- Linux and macOS -------------------------------------------------------------------------


def sink(
    name: str, description: str, *, port: str = "", port_type: str = "", form_factor: str = ""
) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "active_port": port,
        "ports": [{"name": port, "type": port_type}] if port else [],
        "properties": {"device.form_factor": form_factor} if form_factor else {},
    }


def pactl(sinks: list[dict[str, Any]], default: str = "") -> Callable[[list[str]], str]:
    def run(argv: list[str]) -> str:
        return json.dumps(sinks) if "sinks" in argv else default

    return run


def test_pulseaudio_reports_the_active_port_of_the_default_sink() -> None:
    sinks = [
        sink("alsa_a", "Built-in Audio", port="analog-output-headphones", port_type="Headphones"),
        sink("alsa_b", "Other", port="analog-output-speaker", port_type="Speaker"),
    ]
    assert PactlProbe(pactl(sinks, "alsa_a")).kind("") is OutputKind.HEADPHONES
    assert PactlProbe(pactl(sinks, "alsa_b")).kind("") is OutputKind.LOUDSPEAKER


def test_pulseaudio_prefers_the_form_factor_property() -> None:
    sinks = [sink("bluez_a", "Example Buds", form_factor="headset")]
    assert PactlProbe(pactl(sinks)).kind("") is OutputKind.HEADPHONES
    sinks = [sink("bluez_b", "Example Box", form_factor="speaker")]
    assert PactlProbe(pactl(sinks)).kind("") is OutputKind.LOUDSPEAKER


def test_pulseaudio_picks_the_sink_the_setting_names() -> None:
    sinks = [
        sink("alsa_a", "Desk Speakers", form_factor="speaker"),
        sink("alsa_b", "USB Headset", form_factor="headset"),
    ]
    probe = PactlProbe(pactl(sinks, "alsa_a"))
    assert probe.kind("usb headset") is OutputKind.HEADPHONES
    assert probe.kind("") is OutputKind.LOUDSPEAKER


def test_pulseaudio_without_a_clear_sink_falls_back_to_the_name() -> None:
    two = [sink("a", "One"), sink("b", "Two")]
    assert PactlProbe(pactl(two)).kind("Kopfhörer") is OutputKind.HEADPHONES  # no default sink
    assert PactlProbe(lambda _argv: "").kind("Soundbar") is OutputKind.LOUDSPEAKER  # no pactl
    assert PactlProbe(lambda _argv: "not json").kind("Headset") is OutputKind.HEADPHONES


def test_pulseaudio_uses_the_description_words_without_other_hints() -> None:
    assert PactlProbe(pactl([sink("a", "USB Headphones")])).kind("") is OutputKind.HEADPHONES
    assert PactlProbe(pactl([sink("a", "Mystery Box")])).kind("") is OutputKind.UNKNOWN


def mac_profile(*items: dict[str, str]) -> Callable[[list[str]], str]:
    return lambda _argv: json.dumps({"SPAudioDataType": [{"_items": list(items)}]})


def mac_device(name: str, transport: str, *, default: bool = False) -> dict[str, str]:
    item = {"_name": name, "coreaudio_device_transport": transport}
    if default:
        item["coreaudio_default_audio_output_device"] = "spaudio_yes"
    return item


def test_macos_reads_the_default_output() -> None:
    run = mac_profile(
        mac_device("Example Laptop Speakers", "coreaudio_device_type_builtin", default=True),
        mac_device("Example Buds", "coreaudio_device_type_bluetooth"),
    )
    assert MacProbe(run).kind("") is OutputKind.LOUDSPEAKER


def test_macos_decides_by_name_then_by_transport() -> None:
    builtin = "coreaudio_device_type_builtin"
    bluetooth = "coreaudio_device_type_bluetooth"
    assert (
        MacProbe(mac_profile(mac_device("External Headphones", builtin, default=True))).kind("")
        is OutputKind.HEADPHONES
    )
    assert (
        MacProbe(mac_profile(mac_device("Example Gadget", bluetooth, default=True))).kind("")
        is OutputKind.HEADPHONES
    )
    assert (
        MacProbe(
            mac_profile(mac_device("Example Gadget", "coreaudio_device_type_usb", default=True))
        ).kind("")
        is OutputKind.UNKNOWN
    )


def test_macos_looks_up_a_named_device_and_falls_back_to_the_words() -> None:
    run = mac_profile(
        mac_device("Desk Speakers", "x", default=True), mac_device("Example Headset", "x")
    )
    assert MacProbe(run).kind("headset") is OutputKind.HEADPHONES
    assert MacProbe(run).kind("kopfhörer") is OutputKind.HEADPHONES  # no such device: the name
    assert MacProbe(lambda _argv: "").kind("Speakers") is OutputKind.LOUDSPEAKER
    assert MacProbe(lambda _argv: "[]").kind("") is OutputKind.UNKNOWN


def test_a_command_that_cannot_run_gives_an_empty_answer() -> None:
    assert echo.run_command(["nox-no-such-command-anywhere"]) == ""
    assert echo.run_command([sys.executable, "-c", "print('hi')"]).strip() == "hi"
    assert echo.run_command([sys.executable, "-c", "import sys; sys.exit(3)"]) == ""


@pytest.mark.parametrize(
    ("platform", "name"),
    [
        ("win32", "WindowsEndpointProbe"),
        ("darwin", "MacProbe"),
        ("linux", "PactlProbe"),
        ("freebsd13", "NameProbe"),
    ],
)
def test_every_platform_gets_a_probe(
    monkeypatch: pytest.MonkeyPatch, platform: str, name: str
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    assert type(echo.default_probe()).__name__ == name


# ---- the guard ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (OutputKind.HEADPHONES, EchoMode.OFF),
        (OutputKind.SILENT, EchoMode.OFF),
        (OutputKind.LOUDSPEAKER, EchoMode.THRESHOLD),
        (OutputKind.UNKNOWN, EchoMode.THRESHOLD),
    ],
)
def test_auto_resolves_by_the_kind_of_output(kind: OutputKind, expected: EchoMode) -> None:
    guard = make_guard(kind)
    assert guard.policy is expected


@pytest.mark.parametrize("mode", [EchoMode.OFF, EchoMode.THRESHOLD, EchoMode.HALF_DUPLEX])
@pytest.mark.parametrize("kind", list(OutputKind))
def test_a_chosen_mode_applies_whatever_the_output(kind: OutputKind, mode: EchoMode) -> None:
    guard = make_guard(kind, mode=mode)
    assert guard.policy is mode


def test_before_the_first_look_the_output_counts_as_unknown() -> None:
    guard = EchoGuard(probe=FakeProbe(OutputKind.HEADPHONES))
    assert guard.kind is OutputKind.UNKNOWN
    assert guard.policy is EchoMode.THRESHOLD  # the cautious side until it is known


def test_detection_asks_the_probe_for_the_configured_device() -> None:
    probe = FakeProbe(OutputKind.HEADPHONES)
    guard = EchoGuard(probe=probe, device="desk")
    assert guard.detect() is OutputKind.HEADPHONES
    assert probe.asked == ["desk"]


def test_a_probe_that_fails_makes_the_output_unknown() -> None:
    probe = FakeProbe()
    probe.fail = OSError("registry unavailable")
    guard = EchoGuard(probe=probe)
    assert guard.detect() is OutputKind.UNKNOWN


def test_output_that_is_not_played_here_is_silent_and_never_probed() -> None:
    probe = FakeProbe(OutputKind.LOUDSPEAKER)
    guard = EchoGuard(probe=probe, listens_here=False)
    assert guard.kind is OutputKind.SILENT
    assert guard.detect() is OutputKind.SILENT
    assert probe.asked == []
    assert guard.policy is EchoMode.OFF


@pytest.mark.parametrize(
    ("kind", "words"),
    [
        (OutputKind.LOUDSPEAKER, "loudspeakers"),
        (OutputKind.UNKNOWN, "unidentified output"),
    ],
)
def test_loudspeakers_and_unknown_outputs_get_the_headphones_hint(
    kind: OutputKind, words: str
) -> None:
    guard = make_guard(kind)
    assert guard.hint().startswith("headphones recommended")
    assert words in guard.hint()


@pytest.mark.parametrize("kind", [OutputKind.HEADPHONES, OutputKind.SILENT])
def test_headphones_and_silent_outputs_need_no_hint(kind: OutputKind) -> None:
    assert make_guard(kind).hint() == ""


def test_an_owner_who_switched_the_rule_off_gets_no_hint() -> None:
    assert make_guard(OutputKind.LOUDSPEAKER, mode=EchoMode.OFF).hint() == ""


# ---- looking at the device again ----------------------------------------------------------------


def spawning() -> tuple[list[Callable[[], None]], Callable[[Callable[[], None]], None]]:
    queued: list[Callable[[], None]] = []
    return queued, queued.append


def test_a_look_that_is_still_running_is_not_started_twice() -> None:
    queued, spawn = spawning()
    guard = EchoGuard(probe=FakeProbe(), spawn=spawn)
    guard.refresh_now()
    guard.refresh_now()
    assert len(queued) == 1
    queued.pop()()
    guard.refresh_now()
    assert len(queued) == 1  # finished: a new one may start


def test_a_changed_device_is_looked_at_with_the_new_name() -> None:
    queued, spawn = spawning()
    probe = FakeProbe(OutputKind.HEADPHONES)
    guard = EchoGuard(probe=probe, device="desk", spawn=spawn)
    guard.set_device("headset")
    queued.pop()()
    assert probe.asked == ["headset"]
    assert guard.kind is OutputKind.HEADPHONES


def test_a_device_that_is_no_longer_played_here_becomes_silent() -> None:
    queued, spawn = spawning()
    guard = EchoGuard(probe=FakeProbe(OutputKind.LOUDSPEAKER), spawn=spawn)
    guard.set_device("", listens_here=False)
    queued.pop()()
    assert guard.kind is OutputKind.SILENT


def test_an_old_answer_is_refreshed_but_a_fresh_one_is_not() -> None:
    queued, spawn = spawning()
    now = [0.0]
    guard = EchoGuard(probe=FakeProbe(), spawn=spawn, clock=lambda: now[0])
    guard.refresh_if_stale()  # never looked
    queued.pop()()
    now[0] = guard.params.refresh_s - 1
    guard.refresh_if_stale()
    assert queued == []
    now[0] = guard.params.refresh_s
    guard.refresh_if_stale()
    assert len(queued) == 1


def test_output_that_is_not_played_here_is_never_looked_at_again() -> None:
    queued, spawn = spawning()
    guard = EchoGuard(probe=FakeProbe(), spawn=spawn, listens_here=False)
    guard.refresh_if_stale()
    assert queued == []


@pytest.mark.parametrize(
    ("kind", "listens", "expected"),
    [
        (OutputKind.LOUDSPEAKER, True, True),
        (OutputKind.UNKNOWN, True, True),
        (OutputKind.HEADPHONES, True, False),
        (OutputKind.SILENT, True, False),
        (OutputKind.LOUDSPEAKER, False, False),
    ],
)
def test_the_guard_says_whether_nox_plays_through_loudspeakers(
    kind: OutputKind, listens: bool, expected: bool
) -> None:
    guard = EchoGuard(probe=FakeProbe(kind), listens_here=listens)
    guard.detect()
    assert guard.plays_on_loudspeakers is expected
