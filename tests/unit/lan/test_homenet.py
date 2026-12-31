"""Which networks count as home (`nox.lan.homenet`). Every network here is made up; nothing asks
the real one."""

from __future__ import annotations

import socket
import struct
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


def test_a_router_that_never_answers_does_not_keep_its_owner_out(tmp_path: Path) -> None:
    now = [Network(ranges=frozenset({"net-a"}), gateway_unread=True)]
    seconds = [100.0]
    store = HomeNetworks(
        tmp_path / "lan_home.json", current=lambda: now[0], monotonic=lambda: seconds[0]
    )
    with pytest.raises(HomeNetworkError, match="again"):
        store.remember()
    seconds[0] += 5
    with pytest.raises(HomeNetworkError):
        store.remember()

    seconds[0] += homenet.UNREAD_CONFIRM_S
    store.remember()  # asked for again, and still no answer: it is not a passing failure

    assert store.at_home()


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
    monkeypatch: pytest.MonkeyPatch, route: str | None, adapters: dict[str, str]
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


@pytest.mark.parametrize("virtual", ["tap0", "wg0", "docker0", "vmnet8"])
def test_a_virtual_default_route_beside_a_physical_one_is_not_a_router(virtual: str) -> None:
    routes = _ROUTE_HEADER + _route(virtual, "198.51.100.1", 50) + _route("eth0", "192.0.2.1", 100)
    arp = _ARP_HEADER + _neighbour("198.51.100.1", "02:00:00:00:00:99", virtual) + _HOME_ARP

    assert homenet._linux_gateway_macs(routes, arp) == ({"02:00:00:00:00:01"}, False)


def test_only_the_router_of_the_lowest_metric_speaks_for_the_network() -> None:
    routes = _ROUTE_HEADER + _route("eth0", "192.0.2.1", 600) + _route("wlan0", "203.0.113.1", 100)
    other = _neighbour("203.0.113.1", "02:00:00:00:00:55", "wlan0")

    assert homenet._linux_gateway_macs(routes, _ARP_HEADER + _HOME_ARP + other) == (
        {"02:00:00:00:00:55"},
        False,
    )
    # That one silent: the other's answer does not stand in for it.
    assert homenet._linux_gateway_macs(routes, _ARP_HEADER + _HOME_ARP) == (set(), True)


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


def test_windows_takes_the_router_of_a_physical_adapter_only() -> None:
    rows = [
        _windows_row(7, 5, "198.51.100.1"),  # a tunnel with the lowest metric of all
        _windows_row(3, 25, "192.0.2.1"),
        _windows_row(4, 70, "203.0.113.1"),
        _windows_row(3, 1, "192.0.2.254", destination="203.0.113.0"),  # not a default route
    ]
    table = struct.pack("<L", len(rows)) + b"".join(rows)
    names = {
        3: ["Ethernet", "Example PCIe Controller"],
        4: ["WLAN", "Example Wireless Adapter"],
        7: ["Ethernet 3", "TAP-Windows Adapter V9"],  # only the description gives it away
    }
    asked: list[int] = []

    def mac_of(interface: int, _hop: int) -> str:
        asked.append(interface)
        return f"02:00:00:00:00:{interface:02x}"

    found = homenet._windows_primary(
        homenet._windows_default_routes(table), lambda i: names.get(i, []), mac_of
    )

    assert found == ({"02:00:00:00:00:03"}, False) and asked == [3]


def test_windows_counts_an_adapter_it_cannot_name_as_virtual() -> None:
    table = struct.pack("<L", 1) + _windows_row(9, 1, "192.0.2.1")
    found = homenet._windows_primary(
        homenet._windows_default_routes(table), lambda _i: [], lambda _i, _h: "02:00:00:00:00:09"
    )
    assert found == (set(), False)
