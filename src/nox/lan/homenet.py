"""Which networks are home: the network listener serves only in those.

A network is known by the hardware address of its default gateway - an address range alone says
little, most routers hand out the same ones. Only the routers of physical adapters count, and of
those only the ones on the default route with the lowest metric: all of them must be known. Only
where no gateway address can be read the private
address range of the adapter holding the default route stands in - never of a virtual or tunnel
adapter; a range kept while a router stayed silent is a kind of its own and counts only then. Only
SHA-256 of either is kept, owner-only, in `lan_home.json` next to Nox's data.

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
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

import psutil

from nox.core.logging import get_logger
from nox.ipc.tokens import write_secret_file

log = get_logger(__name__)

__all__ = ["HOME_FILE", "HomeNetworkError", "HomeNetworks", "Network", "current_network"]

HOME_FILE = "lan_home.json"
#: How many networks are kept; the oldest goes first.
MAX_REMEMBERED = 16
#: A router that did not answer is not passed over for the address range at once: only when the
#: person asks again this much later, and the first time was not too long ago.
UNREAD_CONFIRM_S = 30.0
UNREAD_FORGET_S = 600.0
#: Adapters that are no physical network: tunnels, VPNs, virtual switches, containers.
_VIRTUAL = re.compile(
    r"^(tun|tap|wg|ppp|utun|ipsec|veth|docker|br-|virbr|vmnet|vbox|zt)"
    r"|vethernet|virtual|vmware|hyper-v|vpn|wireguard|wintun|tunnel|tap-windows|tailscale|zerotier"
    r"|loopback|pseudo",
    re.IGNORECASE,
)
#: A documentation address: it is nobody's, so the way to it is the default route.
_ANYWHERE = ("192.0.2.1", 9)
#: What reading the network can fail with.
_UNREADABLE = (OSError, ValueError, AttributeError)


class HomeNetworkError(RuntimeError):
    """The network could not be remembered. The message is for the person pairing."""


@dataclass(frozen=True)
class Network:
    """What this machine is connected to right now, as hashes."""

    #: One per router on the physical default route with the lowest metric.
    gateways: frozenset[str] = frozenset()
    #: The private IPv4 range of the adapter holding the default route, when it is a physical one.
    ranges: frozenset[str] = frozenset()
    #: There is a router, but it could not be identified this time.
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
    """This computer's address on the adapter that holds the default route, or None. Connecting a
    UDP socket only picks the route: nothing is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(_ANYWHERE)
        except OSError:
            return None
        return str(probe.getsockname()[0])


def _private_ranges() -> set[str]:
    """The private range of the adapter that holds the default route, never another one's: a
    virtual switch looks the same on every computer."""
    route = _route_address()
    up = {name for name, stats in psutil.net_if_stats().items() if stats.isup}
    for name, addresses in psutil.net_if_addrs().items():
        if name not in up or _VIRTUAL.search(name):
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


def _primary_routers[Router](
    routes: Sequence[tuple[int, Router | None]], mac_of: Callable[[Router], str | None]
) -> tuple[set[str], bool]:
    """The hardware addresses of the routers on the default route with the lowest metric, out of
    (metric, router or None) for every physical default route. The second value: one of them did
    not tell, and then none counts. A lowest route without any router has none to count either."""
    if not routes:
        return set(), False
    lowest = min(metric for metric, _ in routes)
    routers = [router for metric, router in routes if metric == lowest]
    found: set[str] = set()
    for router in routers:
        if router is None:
            return set(), False
        mac = mac_of(router)
        if mac is None:
            return set(), True
        found.add(mac)
    return found, False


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
    defaults: list[tuple[int, tuple[str, str] | None]] = []
    for line in routes.splitlines()[1:]:
        fields = line.split()
        if len(fields) <= 7 or fields[1] != "00000000" or fields[7] != "00000000":
            continue
        if _VIRTUAL.search(fields[0]):
            continue
        address = socket.inet_ntoa(struct.pack("<L", int(fields[2], 16)))
        router = None if int(fields[2], 16) == 0 else (address, fields[0])
        defaults.append((int(fields[6]), router))
    return _primary_routers(defaults, neighbours.get)


def _windows_default_routes(table: bytes) -> list[tuple[int, int, int]]:
    """(interface, metric, next hop) of each default route in a `MIB_IPFORWARDTABLE`: a count,
    then rows of 14 DWORDs (destination, mask, policy, next hop, interface, .., metric, ..)."""
    found: list[tuple[int, int, int]] = []
    for index in range(struct.unpack_from("<L", table, 0)[0]):
        row = struct.unpack_from("<14L", table, 4 + index * 56)
        if not row[0] and not row[1]:
            found.append((row[4], row[9], row[3]))
    return found


def _windows_primary(
    rows: Iterable[tuple[int, int, int]],
    names_of: Callable[[int], Sequence[str]],
    mac_of: Callable[[int, int], str | None],
) -> tuple[set[str], bool]:
    """`_primary_routers` of the physical adapters; one that cannot be named is not one."""
    defaults: list[tuple[int, tuple[int, int] | None]] = []
    for interface, metric, hop in rows:
        names = names_of(interface)
        if not names or any(_VIRTUAL.search(name) for name in names):
            continue
        defaults.append((metric, (interface, hop) if hop else None))
    return _primary_routers(defaults, lambda router: mac_of(*router))


def _windows_gateway_macs() -> tuple[set[str], bool]:  # pragma: no cover - Windows only
    if sys.platform != "win32":
        return set(), False
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    iphlpapi = ctypes.WinDLL("iphlpapi")

    def table(read: Callable[..., int]) -> bytes:
        size = wintypes.ULONG(0)
        read(None, ctypes.byref(size), False)
        buffer = ctypes.create_string_buffer(size.value)
        if read(buffer, ctypes.byref(size), False) != 0:
            raise OSError("a network table could not be read")
        return buffer.raw

    # MIB_IPADDRTABLE: a count, then rows of 24 bytes starting with address and interface.
    rows = table(iphlpapi.GetIpAddrTable)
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

    def names_of(interface: int) -> list[str]:
        """The adapter's name and its driver's description: a tunnel is often just
        "Ethernet 3" by name."""
        own = (socket.inet_ntoa(struct.pack("<L", a)) for a in addresses.get(interface, []))
        names = [friendly[a] for a in own if a in friendly]
        row = ctypes.create_string_buffer(860)  # MIB_IFROW
        struct.pack_into("<L", row, 512, interface)
        if not names or iphlpapi.GetIfEntry(row) != 0:
            return []
        length = min(struct.unpack_from("<L", row.raw, 600)[0], 256)
        return [*names, row.raw[604 : 604 + length].rstrip(b"\0").decode("mbcs", "replace")]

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
        (interface, metric, 0 if hop in addresses.get(interface, []) else hop)  # on-link: none
        for interface, metric, hop in _windows_default_routes(table(iphlpapi.GetIpForwardTable))
    ]
    return _windows_primary(routes, names_of, mac_of)


def _entries(now: Network) -> list[tuple[str, str]]:
    """What stands for this network, as (kind, hash). An address range says little: only where no
    router can be told, and one seen while a router stayed silent is kept apart."""
    if now.gateways:
        return [("gateway", value) for value in sorted(now.gateways)]
    kind = "range-unread" if now.gateway_unread else "range"
    return [(kind, value) for value in sorted(now.ranges)]


class HomeNetworks:
    def __init__(
        self,
        path: Path,
        *,
        current: Callable[[], Network] = current_network,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._path = path
        self._current = current
        self._monotonic = monotonic
        #: When a router first failed to answer somebody who asked to remember it.
        self._unread_at: float | None = None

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
        remembered = self._load()
        if remembered == []:
            return True
        if remembered is None:
            return False
        try:
            now = self._current()
        except _UNREADABLE as exc:
            log.warning("lan.network_unreadable", error=type(exc).__name__)
            return False
        entries = _entries(now)
        # Every one of them: a router nobody confirmed must not come in beside a known one.
        return bool(entries) and all(entry in remembered for entry in entries)

    def remember(self) -> None:
        """The network this machine is in is home: by its router, or by the address range where
        there is none to be told. Raises `HomeNetworkError` when nothing could be kept."""
        try:
            now = self._current()
        except _UNREADABLE as exc:
            raise HomeNetworkError("this computer's network could not be read") from exc
        if now.gateways:
            self._unread_at = None
        elif now.gateway_unread and not self._asked_again():
            raise HomeNetworkError(
                "this network's router could not be identified; please try again in half a minute"
            )
        found = _entries(now)
        if not found:
            raise HomeNetworkError(
                "no home network to be told apart: connect this computer to your home router "
                "(not through a VPN or virtual adapter) and pair again"
            )
        kept = [n for n in self._load() or [] if n not in found] + found
        entries = [{"kind": kind, "id": value} for kind, value in kept[-MAX_REMEMBERED:]]
        try:
            write_secret_file(self._path, json.dumps({"networks": entries}))
        except OSError as exc:
            log.error("lan.home_network_not_kept", error=type(exc).__name__)
            raise HomeNetworkError("the home network could not be saved") from exc
        log.info("lan.home_network_remembered", kind=found[0][0], count=len(found))

    def _asked_again(self) -> bool:
        """Whether this was already asked a while ago and the router still does not answer: not a
        passing failure then, and its owner must not stay shut out."""
        at = self._monotonic()
        if self._unread_at is None or at - self._unread_at > UNREAD_FORGET_S:
            self._unread_at = at
        return at - self._unread_at >= UNREAD_CONFIRM_S
