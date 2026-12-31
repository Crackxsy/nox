"""Which networks count as home (`nox.lan.homenet`). Every network here is made up; nothing asks
the real one."""

from __future__ import annotations

from pathlib import Path

from nox.lan import homenet
from nox.lan.homenet import HomeNetworks, Network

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


def test_nothing_to_remember_keeps_nothing(tmp_path: Path) -> None:
    store = _store(tmp_path, [Network()])
    store.remember()
    assert not store.known()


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
        "192.0.2.7      0x1      0x2    02:00:00:00:00:07  *     eth0\n"
        "192.0.2.1      0x1      0x2    02:00:00:00:00:01  *     eth0\n"
    )
    assert homenet._linux_gateway_macs(routes, arp) == {"02:00:00:00:00:01"}
    # Not answered yet: no address, rather than a wrong one.
    assert (
        homenet._linux_gateway_macs(routes, arp.replace("0x2    02:00:00:00:00:01", "0x0    0"))
        == set()
    )
