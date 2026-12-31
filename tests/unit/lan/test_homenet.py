"""Which networks count as home (`nox.lan.homenet`). Every network here is made up; nothing asks
the real one."""

from __future__ import annotations

import socket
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
