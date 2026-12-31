"""Which networks are home: the network listener serves only in those.

A network is known by the hardware address of its default gateway - an address range alone says
little, most routers hand out the same ones. Only where no gateway address can be read (macOS, a
network without a router) the private address ranges stand in. Only SHA-256 of either is kept,
owner-only, in `lan_home.json` next to Nox's data.

A network becomes home when its owner pairs a device in it at this computer, never by itself
(`nox.lan.install`, which also says what holds until one is remembered). A file that cannot be read
means none is home until the next pairing.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import socket
import struct
import sys
import time
from collections.abc import Callable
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


class HomeNetworkError(RuntimeError):
    """The network could not be remembered. The message is for the person pairing."""


@dataclass(frozen=True)
class Network:
    """What this machine is connected to right now, as hashes."""

    #: One per default gateway whose hardware address could be read.
    gateways: frozenset[str] = frozenset()
    #: One per private IPv4 range this machine has an address in.
    ranges: frozenset[str] = frozenset()
    #: There is a router, but it could not be identified this time.
    gateway_unread: bool = False


def _hashed(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def current_network() -> Network:
    """The network as it is now. Nothing is sent beyond the local network (an ARP question to the
    router on Windows); whatever cannot be read is left out."""
    try:
        macs, unread = _gateway_macs()
    except (OSError, ValueError, AttributeError) as exc:
        log.warning("lan.gateway_unknown", error=type(exc).__name__)
        macs, unread = set(), True
    gateways = frozenset(_hashed(f"gw:{mac}") for mac in macs)
    try:
        ranges = frozenset(_hashed(f"net:{net}") for net in _private_ranges())
    except OSError as exc:
        log.warning("lan.ranges_unknown", error=type(exc).__name__)
        ranges = frozenset()
    return Network(gateways=gateways, ranges=ranges, gateway_unread=unread)


def _private_ranges() -> set[str]:
    up = {name for name, stats in psutil.net_if_stats().items() if stats.isup}
    found: set[str] = set()
    for name, addresses in psutil.net_if_addrs().items():
        for entry in addresses:
            if name not in up or entry.family != socket.AF_INET or not entry.netmask:
                continue
            interface = ipaddress.ip_interface(f"{entry.address}/{entry.netmask}")
            if interface.is_private and not (interface.is_loopback or interface.is_link_local):
                found.add(str(interface.network))
    return found


def _gateway_macs() -> tuple[set[str], bool]:
    """The default routers' hardware addresses, and whether there is one that did not tell."""
    if sys.platform == "win32":
        return _windows_gateway_macs()
    if sys.platform.startswith("linux"):
        return _linux_gateway_macs(
            Path("/proc/net/route").read_text(encoding="ascii"),
            Path("/proc/net/arp").read_text(encoding="ascii"),
        )
    return set(), False


def _linux_gateway_macs(routes: str, arp: str) -> tuple[set[str], bool]:
    gateways: set[str] = set()
    for line in routes.splitlines()[1:]:
        fields = line.split()
        if len(fields) > 7 and fields[1] == "00000000" and fields[7] == "00000000":
            address = socket.inet_ntoa(struct.pack("<L", int(fields[2], 16)))
            if address != "0.0.0.0":  # noqa: S104 - a comparison, nothing is bound
                gateways.add(address)
    found: set[str] = set()
    for line in arp.splitlines()[1:]:
        fields = line.split()
        # Flag 0x2: the entry is complete.
        if len(fields) > 3 and fields[0] in gateways and int(fields[2], 16) & 0x2:
            found.add(fields[3].lower())
    return found, bool(gateways) and not found


def _windows_gateway_macs() -> tuple[set[str], bool]:  # pragma: no cover - Windows only
    if sys.platform != "win32":
        return set(), False
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    iphlpapi = ctypes.WinDLL("iphlpapi")
    size = wintypes.ULONG(0)
    iphlpapi.GetIpForwardTable(None, ctypes.byref(size), False)
    table = ctypes.create_string_buffer(size.value)
    if iphlpapi.GetIpForwardTable(table, ctypes.byref(size), False) != 0:
        raise OSError("the routing table could not be read")
    # MIB_IPFORWARDTABLE: a count, then rows of 14 DWORDs (destination, mask, policy, next hop...).
    count = struct.unpack_from("<L", table.raw, 0)[0]
    found: set[str] = set()
    routers = 0
    for index in range(count):
        destination, mask, _policy, hop = struct.unpack_from("<4L", table.raw, 4 + index * 56)
        if destination or mask or not hop:
            continue
        routers += 1
        mac = ctypes.create_string_buffer(8)
        length = wintypes.ULONG(len(mac))
        if (
            iphlpapi.SendARP(wintypes.DWORD(hop), 0, mac, ctypes.byref(length)) == 0
            and length.value
        ):
            found.add(mac.raw[: length.value].hex(":"))
    return found, bool(routers) and not found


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
        now = self._current()
        # An address range says little: it counts only while no router can be told at all.
        kind, here = ("gateway", now.gateways) if now.gateways else ("range", now.ranges)
        return any((kind, value) in remembered for value in here)

    def remember(self) -> None:
        """The network this machine is in is home: by its router, or by the address range where
        there is none to be told. Raises `HomeNetworkError` when nothing could be kept."""
        now = self._current()
        if now.gateways:
            found = [("gateway", value) for value in sorted(now.gateways)]
            self._unread_at = None
        elif now.gateway_unread and not self._asked_again():
            raise HomeNetworkError(
                "this network's router could not be identified; please try again in half a minute"
            )
        else:
            found = [("range", value) for value in sorted(now.ranges)]
        if not found:
            raise HomeNetworkError("this computer is not connected to a home network")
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
