"""Which networks are home: the network listener serves only in those.

A network is known by the hardware addresses of its default gateways - an address range alone says
little, most routers hand out the same ones. Every router of every default route counts, also one
behind a bridge or a Hyper-V switch: all must be readable and known, or this is not home. A route
through any other virtual, tunnel or VPN adapter (it may bring its router along to every network)
or an unnamed one, and a route without a hardware address, count as unreadable. Only where there is
no router to ask (macOS) the private address range of the physical adapter holding the default
route stands in. Only SHA-256 is kept, owner-only, in `lan_home.json` next to Nox's data.

A network becomes home when its owner pairs a device in it at this computer, never by itself
(`nox.lan.install`, which also says what holds until one is remembered). A file that cannot be read
means none is home until the next pairing.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import socket
import struct
import sys
import threading
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

import psutil

from nox.core.logging import get_logger
from nox.ipc.tokens import write_secret_file
from nox.lan.tls import _primary_ipv4

log = get_logger(__name__)

__all__ = ["HOME_FILE", "HomeNetworkError", "HomeNetworks", "Network", "current_network"]

HOME_FILE = "lan_home.json"
#: How many networks are kept; the oldest goes first.
MAX_REMEMBERED = 16
#: Always a tunnel, whatever else its name says (a switch called after a VPN counts as one).
_TUNNEL = re.compile(
    r"^(tun|tap|wg|ppp|utun|ipsec|zt)|vpn|wireguard|wintun|tunnel|tap-windows|tailscale|zerotier",
    re.IGNORECASE,
)
#: Of those, the bridges and virtual switches: the router behind them is the network's own.
_SWITCH = re.compile(r"^br-|^vethernet|hyper-v", re.IGNORECASE)
#: Adapters whose address range says nothing about the network: tunnels, VPNs, virtual switches,
#: containers.
_VIRTUAL = re.compile(
    r"^(tun|tap|wg|ppp|utun|ipsec|veth|docker|br-|virbr|vmnet|vbox|zt)"
    r"|vethernet|virtual|vmware|hyper-v|vpn|wireguard|wintun|tunnel|tap-windows|tailscale|zerotier"
    r"|loopback|pseudo",
    re.IGNORECASE,
)
#: What reading the network can fail with.
_UNREADABLE = (OSError, ValueError, AttributeError)


class HomeNetworkError(RuntimeError):
    """The network could not be remembered. The message is for the person pairing; `reason` is
    the stable word the dashboard and `nox pair` translate."""

    def __init__(self, message: str, *, reason: str = "home_network", networks: str = "") -> None:
        super().__init__(message)
        self.reason = reason
        #: For `several_networks`: what to confirm with (`HomeNetworks.networks`).
        self.networks = networks


@dataclass(frozen=True)
class Network:
    """What this machine is connected to right now, as hashes."""

    #: One per router of a default route; none unless every one of them could be read.
    gateways: frozenset[str] = frozenset()
    #: The private IPv4 range of the adapter holding the default route, when it is a physical one.
    ranges: frozenset[str] = frozenset()
    #: A default route leads somewhere that could not be identified.
    gateway_unread: bool = False


def _hashed(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def current_network() -> Network:
    """The network as it is now. Nothing is sent beyond the local network (an ARP question to the
    router on Windows). Raises when it cannot be read."""
    macs, unread = _gateway_macs()
    return Network(
        gateways=frozenset(_hashed(f"gw:{mac}") for mac in macs),
        ranges=frozenset(_hashed(f"net:{net}") for net in _private_ranges()),
        gateway_unread=unread,
    )


def _route_address() -> str | None:
    """This computer's address on the adapter that holds the default route, or None."""
    return _primary_ipv4()


def _is_physical(labels: Sequence[str]) -> bool:
    """An adapter by what it can be called; one that cannot be named is not taken for physical."""
    return bool(labels) and not any(_VIRTUAL.search(label) for label in labels)


def _may_be_a_tunnel(labels: Sequence[str]) -> bool:
    """Anything called a tunnel, or virtual and not a bridge or switch; an unnamed one, too."""
    return not labels or any(
        _TUNNEL.search(label) or (_VIRTUAL.search(label) and not _SWITCH.search(label))
        for label in labels
    )


def _adapter_labels() -> dict[str, list[str]]:
    """Each adapter that can be named: its name and, on Windows, its driver's description."""
    if sys.platform == "win32":
        return {labels[0]: labels for labels in _windows_adapters()[1].values()}
    return {name: [name] for name in psutil.net_if_addrs()}


def _private_ranges() -> set[str]:
    """The private range of the adapter that holds the default route, never another one's: a
    virtual switch looks the same on every computer."""
    route = _route_address()
    labels = _adapter_labels()
    up = {name for name, stats in psutil.net_if_stats().items() if stats.isup}
    for name, addresses in psutil.net_if_addrs().items():
        if name not in up or not _is_physical(labels.get(name, [])):
            continue
        for entry in addresses:
            if entry.family != socket.AF_INET or entry.address != route or not entry.netmask:
                continue
            interface = ipaddress.ip_interface(f"{entry.address}/{entry.netmask}")
            if (
                interface.is_private
                and not (interface.is_loopback or interface.is_link_local)
                and interface.network.prefixlen < 31  # a point-to-point link names no network
            ):
                return {str(interface.network)}
    return set()


def _all_routers[Router](
    routes: Sequence[Router | None], mac_of: Callable[[Router], str | None]
) -> tuple[set[str], bool]:
    """The hardware addresses of the routers of every default route, each given as its router or
    None. The second value: one of them cannot be told, and then none counts."""
    macs = [None if router is None else mac_of(router) for router in routes]
    if None in macs:
        return set(), True
    return {mac for mac in macs if mac is not None}, False


def _gateway_macs() -> tuple[set[str], bool]:
    """The hardware addresses of the routers that stand for this network, and whether there is one
    that did not tell."""
    if sys.platform == "win32":
        return _windows_gateway_macs()
    if sys.platform.startswith("linux"):
        return _linux_gateway_macs(
            Path("/proc/net/route").read_text(encoding="ascii"),
            Path("/proc/net/arp").read_text(encoding="ascii"),
        )
    return set(), False


def _linux_gateway_macs(routes: str, arp: str) -> tuple[set[str], bool]:
    neighbours: dict[tuple[str, str], str] = {}
    for line in arp.splitlines()[1:]:
        fields = line.split()
        # Flag 0x2: the entry is complete.
        if len(fields) > 5 and int(fields[2], 16) & 0x2:
            neighbours[fields[0], fields[5]] = fields[3].lower()
    defaults: list[tuple[str, str] | None] = []
    for line in routes.splitlines()[1:]:
        fields = line.split()
        if len(fields) <= 7 or fields[1] != "00000000" or fields[7] != "00000000":
            continue
        address = socket.inet_ntoa(struct.pack("<L", int(fields[2], 16)))
        hidden = int(fields[2], 16) == 0 or _may_be_a_tunnel([fields[0]])
        defaults.append(None if hidden else (address, fields[0]))
    return _all_routers(defaults, neighbours.get)


def _windows_default_routes(table: bytes) -> list[tuple[int, int]]:
    """(interface, next hop) of each default route in a `MIB_IPFORWARDTABLE`: a count, then rows
    of 14 DWORDs (destination, mask, policy, next hop, interface, ..)."""
    found: list[tuple[int, int]] = []
    for index in range(struct.unpack_from("<L", table, 0)[0]):
        row = struct.unpack_from("<14L", table, 4 + index * 56)
        if not row[0] and not row[1]:
            found.append((row[4], row[3]))
    return found


def _windows_routers(
    rows: Iterable[tuple[int, int]],
    labels_of: Callable[[int], Sequence[str]],
    mac_of: Callable[[int, int], str | None],
) -> tuple[set[str], bool]:
    """`_all_routers` of (interface, next hop) rows; next hop 0: the route names no router."""
    defaults = [
        (interface, hop) if hop and not _may_be_a_tunnel(labels_of(interface)) else None
        for interface, hop in rows
    ]
    return _all_routers(defaults, lambda router: mac_of(*router))


def _windows_table(read: Callable[..., int]) -> bytes:  # pragma: no cover - Windows only
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    size = wintypes.ULONG(0)
    read(None, ctypes.byref(size), False)
    buffer = ctypes.create_string_buffer(size.value)
    if read(buffer, ctypes.byref(size), False) != 0:
        raise OSError("a network table could not be read")
    return buffer.raw


def _windows_adapters() -> tuple[dict[int, list[int]], dict[int, list[str]]]:  # pragma: no cover
    """Per interface: its own addresses, and its name and driver description where both can be
    told (a tunnel is often just "Ethernet 3" by name)."""
    if sys.platform != "win32":
        return {}, {}
    import ctypes  # noqa: PLC0415

    iphlpapi = ctypes.WinDLL("iphlpapi")
    # MIB_IPADDRTABLE: a count, then rows of 24 bytes starting with address and interface.
    rows = _windows_table(iphlpapi.GetIpAddrTable)
    addresses: dict[int, list[int]] = {}
    for position in range(struct.unpack_from("<L", rows, 0)[0]):
        address, interface = struct.unpack_from("<2L", rows, 4 + position * 24)
        if address:
            addresses.setdefault(interface, []).append(address)
    friendly = {
        entry.address: name
        for name, entries in psutil.net_if_addrs().items()
        for entry in entries
        if entry.family == socket.AF_INET
    }
    labels: dict[int, list[str]] = {}
    for interface, own in addresses.items():
        dotted = (socket.inet_ntoa(struct.pack("<L", a)) for a in own)
        names = [friendly[a] for a in dotted if a in friendly]
        row = ctypes.create_string_buffer(860)  # MIB_IFROW
        struct.pack_into("<L", row, 512, interface)
        if not names or iphlpapi.GetIfEntry(row) != 0:
            continue
        length = min(struct.unpack_from("<L", row.raw, 600)[0], 256)
        description = row.raw[604 : 604 + length].rstrip(b"\0").decode("mbcs", "replace")
        labels[interface] = [names[0], description]
    return addresses, labels


def _windows_gateway_macs() -> tuple[set[str], bool]:  # pragma: no cover - Windows only
    if sys.platform != "win32":
        return set(), False
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    iphlpapi = ctypes.WinDLL("iphlpapi")
    addresses, labels = _windows_adapters()

    def mac_of(interface: int, hop: int) -> str | None:
        own = addresses.get(interface, [])
        mac = ctypes.create_string_buffer(8)
        length = wintypes.ULONG(len(mac))
        source = wintypes.DWORD(own[0] if own else 0)  # asked on that very adapter
        if iphlpapi.SendARP(wintypes.DWORD(hop), source, mac, ctypes.byref(length)) or not (
            length.value
        ):
            return None
        return mac.raw[: length.value].hex(":")

    routes = [
        (interface, 0 if hop in addresses.get(interface, []) else hop)  # on-link: no router
        for interface, hop in _windows_default_routes(_windows_table(iphlpapi.GetIpForwardTable))
    ]
    return _windows_routers(routes, lambda interface: labels.get(interface, []), mac_of)


def _entries(now: Network) -> list[tuple[str, str]]:
    """What stands for this network, as (kind, hash): nothing while a router cannot be told; an
    address range only where there is no router to ask."""
    if now.gateway_unread:
        return []
    if now.gateways:
        return [("gateway", value) for value in sorted(now.gateways)]
    return [("range", value) for value in sorted(now.ranges)]


class HomeNetworks:
    def __init__(
        self,
        path: Path,
        *,
        current: Callable[[], Network] = current_network,
    ) -> None:
        self._path = path
        self._current = current
        #: Whether more than one router was connected when last looked, and then what stands
        #: for exactly these: a person confirms this set and no other.
        self.several = False
        self.networks = ""
        #: Looking and remembering run in threads: one at a time.
        self._lock = threading.Lock()

    def _look(self, now: Network) -> tuple[bool, str]:
        """`several` and `networks` of this very snapshot, also kept for the status."""
        several = len(now.gateways) > 1
        networks = _hashed(repr(_entries(now))) if several else ""
        self.several, self.networks = several, networks
        return several, networks

    def _load(self) -> list[tuple[str, str]] | None:
        """The remembered (kind, hash) pairs; [] when there are none yet, None when the file is
        unreadable."""
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError):
            return None
        try:
            return [(str(n["kind"]), str(n["id"])) for n in raw["networks"]]
        except (KeyError, TypeError):
            return None

    def known(self) -> bool:
        return self._load() != []

    def at_home(self) -> bool:
        """Whether the listener may serve here."""
        with self._lock:
            return self._at_home()

    def _at_home(self) -> bool:
        remembered = self._load()
        try:
            now = self._current()
        except _UNREADABLE as exc:
            log.warning("lan.network_unreadable", error=type(exc).__name__)
            return remembered == []
        self._look(now)
        if remembered == []:
            return True
        if remembered is None:
            return False
        entries = _entries(now)
        # Every one of them: a router nobody confirmed must not come in beside a known one.
        return bool(entries) and all(entry in remembered for entry in entries)

    def remember(self, *, confirmed: str = "") -> None:
        """The network this machine is in is home: by its router, or by the address range where
        there is none to be told. More than one network is only saved when `confirmed` names
        exactly these (`networks`): the person was told. Raises `HomeNetworkError` when nothing
        was kept."""
        with self._lock:
            self._remember(confirmed)

    def _remember(self, confirmed: str) -> None:
        try:
            now = self._current()
        except _UNREADABLE as exc:
            raise HomeNetworkError("this computer's network could not be read") from exc
        several, networks = self._look(now)
        if now.gateway_unread:
            raise HomeNetworkError(
                "a connection of this computer has no router that can be identified (a VPN or "
                "virtual adapter, direct dial-up/PPPoE, mobile data or a silent router): "
                "disconnect it, connect through your home router and pair again",
                reason="router_unknown",
            )
        found = _entries(now)
        if not found:
            raise HomeNetworkError(
                "no home network to be told apart: connect this computer to your home router "
                "(not through a VPN or virtual adapter) and pair again"
            )
        before = self._load() or []
        # Judged on the very networks that get written below.
        if several and confirmed != networks and any(n not in before for n in found):
            raise HomeNetworkError(
                "more than one network is connected, and all of them would be saved as home; "
                "confirm that, or disconnect the others",
                reason="several_networks",
                networks=networks,
            )
        kept = [n for n in before if n not in found] + found
        entries = [{"kind": kind, "id": value} for kind, value in kept[-MAX_REMEMBERED:]]
        try:
            write_secret_file(self._path, json.dumps({"networks": entries}))
        except OSError as exc:
            log.error("lan.home_network_not_kept", error=type(exc).__name__)
            raise HomeNetworkError("the home network could not be saved") from exc
        log.info("lan.home_network_remembered", kind=found[0][0], count=len(found))
