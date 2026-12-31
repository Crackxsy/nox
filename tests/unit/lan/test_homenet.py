"""Which networks count as home (`nox.lan.homenet`). Every network here is made up; nothing asks
the real one."""

from __future__ import annotations

import socket
import struct
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from nox.lan import homenet
from nox.lan.homenet import HomeNetworkError, HomeNetworks, Network

HOME = Network(gateways=frozenset({"gw-home"}), ranges=frozenset({"net-common"}))
#: Another place with the same address range, as most routers hand out.
CAFE = Network(gateways=frozenset({"gw-cafe"}), ranges=frozenset({"net-common"}))


def _store(tmp_path: Path, now: list[Network]) -> HomeNetworks:
    return HomeNetworks(tmp_path / "lan_home.json", current=lambda: now[0])


def test_until_a_network_is_remembered_any_will_do(tmp_path: Path) -> None:
    store = _store(tmp_path, [CAFE])
    assert not store.known() and store.at_home()


def test_only_the_remembered_router_is_home_not_its_address_range(tmp_path: Path) -> None:
    now = [HOME]
    store = _store(tmp_path, now)
    store.remember()

    assert store.known() and store.at_home()
    now[0] = CAFE
    assert not store.at_home()
    now[0] = Network()  # no network at all
    assert not store.at_home()
    now[0] = HOME
    assert _store(tmp_path, now).at_home()  # kept across restarts


def test_a_second_network_can_be_added(tmp_path: Path) -> None:
    now = [HOME]
    store = _store(tmp_path, now)
    store.remember()
    now[0] = CAFE
    store.remember()

    assert store.at_home()
    now[0] = HOME
    assert store.at_home()


def test_without_a_gateway_address_the_range_stands_in(tmp_path: Path) -> None:
    now = [Network(ranges=frozenset({"net-a"}))]
    store = _store(tmp_path, now)
    store.remember()

    assert store.at_home()
    now[0] = Network(ranges=frozenset({"net-b"}))
    assert not store.at_home()


def test_nothing_to_remember_says_so(tmp_path: Path) -> None:
    store = _store(tmp_path, [Network()])
    with pytest.raises(HomeNetworkError):
        store.remember()
    assert not store.known()


def test_the_address_range_counts_only_while_no_router_can_be_told(tmp_path: Path) -> None:
    now = [Network(ranges=frozenset({"net-common"}))]
    store = _store(tmp_path, now)
    store.remember()

    now[0] = CAFE  # the same range, and a router that is plainly not the one at home
    assert not store.at_home()


def test_a_router_that_did_not_answer_is_not_kept_as_an_address_range(tmp_path: Path) -> None:
    now = [Network(ranges=frozenset({"net-common"}), gateway_unread=True)]
    store = _store(tmp_path, now)

    with pytest.raises(HomeNetworkError):
        store.remember()
    assert not store.known()

    now[0] = HOME  # it answers a moment later
    store.remember()
    assert store.at_home()
    now[0] = Network(ranges=frozenset({"net-common"}), gateway_unread=True)
    assert not store.at_home()  # the range was never kept


def test_a_network_that_cannot_be_written_down_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: object) -> None:
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(homenet, "write_secret_file", refuse)
    with pytest.raises(HomeNetworkError):
        _store(tmp_path, [HOME]).remember()


def test_an_unreadable_file_means_no_network_is_home_until_the_next_pairing(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path, [HOME])
    (tmp_path / "lan_home.json").write_text("{broken", encoding="utf-8")

    assert store.known() and not store.at_home()
    store.remember()
    assert store.at_home()


def test_the_linux_gateway_is_read_from_its_default_route() -> None:
    header = "Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT\n"
    routes = header + (
        "eth0 00000000 010200C0 0003 0 0 100 00000000 0 0 0\n"
        "eth0 000200C0 00000000 0001 0 0 100 00FFFFFF 0 0 0\n"
    )
    arp = (
        "IP address       HW type  Flags  HW address         Mask  Device\n"
        "192.0.2.7        0x1      0x2    02:00:00:00:00:07  *     eth0\n"
        "192.0.2.1        0x1      0x2    02:00:00:00:00:01  *     eth0\n"
    )
    assert homenet._linux_gateway_macs(routes, arp) == ({"02:00:00:00:00:01"}, False)
    # Not answered yet: no address, rather than a wrong one, and said to be unread.
    silent = arp.replace("0x2    02:00:00:00:00:01", "0x0    00:00:00:00:00:00")
    assert homenet._linux_gateway_macs(routes, silent) == (set(), True)
    # No default route at all is not a failure to read one.
    assert homenet._linux_gateway_macs(header, arp) == (set(), False)


def test_a_range_kept_without_a_router_does_not_count_while_a_router_is_silent(
    tmp_path: Path,
) -> None:
    now = [Network(ranges=frozenset({"net-a"}))]
    store = _store(tmp_path, now)
    store.remember()

    # Somewhere with the same addresses and a router that did not answer this time.
    now[0] = Network(ranges=frozenset({"net-a"}), gateway_unread=True)
    assert not store.at_home()


def test_a_network_that_cannot_be_read_is_not_home(tmp_path: Path) -> None:
    now = [HOME]
    store = _store(tmp_path, now)
    store.remember()

    def broken() -> Network:
        raise OSError("the routing table could not be read")

    unreadable = HomeNetworks(tmp_path / "lan_home.json", current=broken)
    assert not unreadable.at_home()
    with pytest.raises(HomeNetworkError):
        unreadable.remember()


# ---- the address range ------------------------------------------------------------------------


def _adapters(
    monkeypatch: pytest.MonkeyPatch,
    route: str | None,
    adapters: dict[str, str],
    labels: dict[str, list[str]] | None = None,
) -> set[str]:
    """`_private_ranges` with made-up adapters: name -> address, each a /24."""
    addresses = {
        name: [SimpleNamespace(family=socket.AF_INET, address=a, netmask="255.255.255.0")]
        for name, a in adapters.items()
    }
    up = {name: SimpleNamespace(isup=True) for name in adapters}
    monkeypatch.setattr(homenet.psutil, "net_if_addrs", lambda: addresses)
    monkeypatch.setattr(homenet.psutil, "net_if_stats", lambda: up)
    monkeypatch.setattr(homenet, "_route_address", lambda: route, raising=False)
    named = {name: [name] for name in adapters} if labels is None else labels
    monkeypatch.setattr(homenet, "_adapter_labels", lambda: named, raising=False)
    return homenet._private_ranges()


def test_only_the_range_of_the_adapter_with_the_default_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapters = {"Ethernet": "192.0.2.10", "vEthernet (Default Switch)": "198.51.100.1"}
    assert _adapters(monkeypatch, "192.0.2.10", adapters) == {"192.0.2.0/24"}


@pytest.mark.parametrize(
    "name",
    ["tun0", "wg0", "docker0", "VirtualBox Host-Only Network", "vEthernet (WSL)", "Work VPN"],
)
def test_a_virtual_or_tunnel_adapter_names_no_network(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    adapters = {"eth0": "192.0.2.10", name: "198.51.100.7"}
    assert _adapters(monkeypatch, "198.51.100.7", adapters) == set()


def test_without_a_default_route_there_is_no_range(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _adapters(monkeypatch, None, {"eth0": "192.0.2.10"}) == set()


# ---- which default routes speak for the network -----------------------------------------------

_ROUTE_HEADER = "Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT\n"
_ARP_HEADER = "IP address       HW type  Flags  HW address         Mask  Device\n"


def _route(iface: str, gateway: str, metric: int) -> str:
    hop = socket.inet_aton(gateway)[::-1].hex().upper()
    return f"{iface} 00000000 {hop} 0003 0 0 {metric} 00000000 0 0 0\n"


def _neighbour(address: str, mac: str, iface: str) -> str:
    return f"{address}  0x1  0x2  {mac}  *  {iface}\n"


_HOME_ARP = _neighbour("192.0.2.1", "02:00:00:00:00:01", "eth0")


@pytest.mark.parametrize("other", ["br0", "br-1a2b", "vmbr0"])
def test_every_router_with_a_hardware_address_counts_whatever_the_adapter(other: str) -> None:
    """Behind a bridge or a virtual switch is where the home router is."""
    routes = _ROUTE_HEADER + _route(other, "198.51.100.1", 50)
    arp = _ARP_HEADER + _neighbour("198.51.100.1", "02:00:00:00:00:99", other)
    assert homenet._linux_gateway_macs(routes, arp) == ({"02:00:00:00:00:99"}, False)

    both = routes + _route("eth0", "192.0.2.1", 100)
    assert homenet._linux_gateway_macs(both, arp + _HOME_ARP) == (
        {"02:00:00:00:00:99", "02:00:00:00:00:01"},
        False,
    )


@pytest.mark.parametrize("tunnel", ["wg0", "tun0", "ppp0"])
def test_a_default_route_without_a_hardware_address_is_unread(tunnel: str) -> None:
    alone = _ROUTE_HEADER + _route(tunnel, "0.0.0.0", 50)
    assert homenet._linux_gateway_macs(alone, _ARP_HEADER) == (set(), True)
    beside = alone + _route("eth0", "192.0.2.1", 100)
    assert homenet._linux_gateway_macs(beside, _ARP_HEADER + _HOME_ARP) == (set(), True)


def test_every_router_of_every_physical_default_route_counts(tmp_path: Path) -> None:
    routes = _ROUTE_HEADER + _route("eth0", "192.0.2.1", 100) + _route("wlan0", "203.0.113.1", 600)
    other = _neighbour("203.0.113.1", "02:00:00:00:00:55", "wlan0")
    assert homenet._linux_gateway_macs(routes, _ARP_HEADER + _HOME_ARP + other) == (
        {"02:00:00:00:00:01", "02:00:00:00:00:55"},
        False,
    )
    # One of them silent, whatever its metric: the network cannot be told.
    assert homenet._linux_gateway_macs(routes, _ARP_HEADER + _HOME_ARP) == (set(), True)

    now = [HOME]
    store = _store(tmp_path, now)
    store.remember()
    now[0] = Network(gateways=HOME.gateways | CAFE.gateways)
    assert not store.at_home() and store.several
    store.remember(confirmed=store.networks)  # asked for by a person: every one of them
    assert store.at_home()
    now[0] = CAFE
    assert store.at_home() and not store.several


def test_an_unknown_router_among_equals_is_not_home(tmp_path: Path) -> None:
    now = [HOME]
    store = _store(tmp_path, now)
    store.remember()

    now[0] = Network(gateways=HOME.gateways | CAFE.gateways)
    assert not store.at_home()


def _windows_row(interface: int, metric: int, hop: str, destination: str = "0.0.0.0") -> bytes:
    def dword(address: str) -> int:
        return int.from_bytes(socket.inet_aton(address), "little")

    fields = [dword(destination), 0, 0, dword(hop), interface, 4, 3, 0, 0, metric, 0, 0, 0, 0]
    return struct.pack("<14L", *fields)


def _windows_table(*rows: bytes) -> bytes:
    return struct.pack("<L", len(rows)) + b"".join(rows)


def test_windows_counts_every_router_with_a_hardware_address() -> None:
    table = _windows_table(
        _windows_row(7, 5, "198.51.100.1"),  # an external virtual switch, say
        _windows_row(3, 25, "192.0.2.1"),
        _windows_row(4, 70, "203.0.113.1"),
        _windows_row(3, 1, "192.0.2.254", destination="203.0.113.0"),  # not a default route
    )
    asked: list[int] = []

    def mac_of(interface: int, _hop: int) -> str:
        asked.append(interface)
        return f"02:00:00:00:00:{interface:02x}"

    names = {
        3: ["Ethernet", "Example PCIe Controller"],
        4: ["WLAN", "Example Wireless Adapter"],
        7: ["vEthernet (External)", "Hyper-V Virtual Ethernet Adapter"],
    }
    found = homenet._windows_routers(
        homenet._windows_default_routes(table), lambda i: names[i], mac_of
    )

    assert asked == [7, 3, 4]
    assert found == ({f"02:00:00:00:00:{i:02x}" for i in (3, 4, 7)}, False)


def test_windows_counts_a_route_without_a_router_as_unread() -> None:
    table = _windows_table(_windows_row(7, 5, "0.0.0.0"), _windows_row(3, 25, "192.0.2.1"))
    found = homenet._windows_routers(
        homenet._windows_default_routes(table),
        lambda _i: ["Ethernet", "Example PCIe Controller"],
        lambda _i, _h: "02:00:00:00:00:03",
    )
    assert found == (set(), True)


def test_an_unread_router_is_named_as_the_reason(tmp_path: Path) -> None:
    with pytest.raises(HomeNetworkError, match=r"VPN.*PPPoE") as refused:
        _store(tmp_path, [Network(gateway_unread=True)]).remember()
    assert refused.value.reason == "router_unknown"


def test_more_than_one_network_is_noticed_before_any_was_remembered(tmp_path: Path) -> None:
    store = _store(tmp_path, [Network(gateways=HOME.gateways | CAFE.gateways)])
    assert store.at_home() and store.several


def test_the_range_sorts_adapters_like_the_routers(monkeypatch: pytest.MonkeyPatch) -> None:
    """A tunnel only its driver description gives away, or an adapter nobody can name."""
    adapters = {"Ethernet 3": "198.51.100.7"}
    tunnel = {"Ethernet 3": ["Ethernet 3", "TAP-Windows Adapter V9"]}
    assert _adapters(monkeypatch, "198.51.100.7", adapters, tunnel) == set()
    assert _adapters(monkeypatch, "198.51.100.7", adapters, {}) == set()
    plain = {"Ethernet 3": ["Ethernet 3", "Example PCIe Controller"]}
    assert _adapters(monkeypatch, "198.51.100.7", adapters, plain) == {"198.51.100.0/24"}


@pytest.mark.parametrize(
    "tunnel",
    [
        "tap0",
        "tun0",
        "wg0",
        "ppp0",
        "utun3",
        "ipsec0",
        "tailscale0",
        "ztabc",
        "nordvpn",
        "veth0",
        "docker0",
        "virbr0",
        "vmnet8",
        "vboxnet0",
        "br-vpn",
    ],
)
def test_a_default_route_through_a_tunnel_is_unread_whatever_answers(tunnel: str) -> None:
    """A VPN that replaces the default route brings the same router to every network."""
    alone = _ROUTE_HEADER + _route(tunnel, "198.51.100.1", 50)
    arp = _ARP_HEADER + _neighbour("198.51.100.1", "02:00:00:00:00:99", tunnel)
    assert homenet._linux_gateway_macs(alone, arp) == (set(), True)
    beside = alone + _route("eth0", "192.0.2.1", 100)
    assert homenet._linux_gateway_macs(beside, arp + _HOME_ARP) == (set(), True)


@pytest.mark.parametrize(
    "labels",
    [
        [],  # nobody can name it
        ["Ethernet 3", "TAP-Windows Adapter V9"],
        ["Ethernet 4", "Wintun Userspace Tunnel"],
        ["Office", "WireGuard Tunnel"],
        ["Ethernet 5", "Example SSL VPN Virtual Ethernet Adapter"],
        ["Tailscale", "Tailscale Tunnel"],
        ["ZeroTier One", "ZeroTier Virtual Port"],
        ["Ethernet 6", "Cisco AnyConnect Virtual Miniport Adapter"],
        ["Ethernet 7", "PANGP Virtual Ethernet Adapter"],
        ["Ethernet 8", "Example Tunnel Adapter"],
        ["Ethernet 9", "VirtualBox Host-Only Ethernet Adapter"],
        ["vEthernet (External)", "TAP-Windows Adapter V9"],  # a tunnel renamed to look like one
        ["vEthernet (VPN)", "Hyper-V Virtual Ethernet Adapter"],
    ],
    ids=[
        "unnamed",
        "tap",
        "wintun",
        "wireguard",
        "vpn",
        "tailscale",
        "zerotier",
        "anyconnect",
        "pangp",
        "tunnel",
        "virtualbox",
        "renamed",
        "vpn-switch",
    ],
)
def test_windows_counts_a_tunnel_as_unread_whatever_answers(labels: list[str]) -> None:
    table = _windows_table(_windows_row(9, 1, "198.51.100.1"))
    found = homenet._windows_routers(
        homenet._windows_default_routes(table),
        lambda _i: labels,
        lambda _i, _h: "02:00:00:00:00:09",
    )
    assert found == (set(), True)


def test_more_than_one_network_is_only_saved_once_exactly_these_were_shown(tmp_path: Path) -> None:
    two = Network(gateways=HOME.gateways | CAFE.gateways)
    now = [two]
    store = _store(tmp_path, now)
    with pytest.raises(HomeNetworkError) as refused:
        store.remember()
    assert refused.value.reason == "several_networks" and store.several
    shown = refused.value.networks
    assert shown and shown == store.networks
    assert not store.known()  # nothing was written

    now[0] = Network(gateways=two.gateways | {"gw-other"})  # another one joined meanwhile
    with pytest.raises(HomeNetworkError) as again:
        store.remember(confirmed=shown)
    assert again.value.networks != shown and not store.known()

    now[0] = two
    store.remember(confirmed=shown)
    assert store.at_home() and store.networks == shown
    store.remember()  # nothing new to save: nothing to say
    now[0] = HOME
    assert store.at_home() and store.networks == ""


def test_a_hyper_v_guest_adapter_still_has_a_router() -> None:
    table = _windows_table(_windows_row(5, 1, "192.0.2.1"))
    found = homenet._windows_routers(
        homenet._windows_default_routes(table),
        lambda _i: ["Ethernet", "Microsoft Hyper-V Network Adapter"],
        lambda _i, _h: "02:00:00:00:00:05",
    )
    assert found == ({"02:00:00:00:00:05"}, False)


def test_a_look_at_the_network_meanwhile_waits_and_changes_nothing_that_is_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = [Network(gateways=HOME.gateways | CAFE.gateways)]
    store = _store(tmp_path, seen)
    load = store._load
    looks: list[threading.Thread] = []
    waited: list[bool] = []

    def meanwhile() -> list[tuple[str, str]] | None:
        if not looks:
            seen[0] = HOME  # one network has gone by the time somebody else looks
            looks.append(threading.Thread(target=store.at_home))
            looks[0].start()
            looks[0].join(0.5)
            waited.append(looks[0].is_alive())
        return load()

    monkeypatch.setattr(store, "_load", meanwhile)
    with pytest.raises(HomeNetworkError) as refused:
        store.remember()
    looks[0].join(5)

    assert waited == [True]
    assert refused.value.reason == "several_networks" and refused.value.networks
    assert not (tmp_path / "lan_home.json").exists()
