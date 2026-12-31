"""Which networks are home: the network listener serves only in those.

A network is known by the hardware address of its default gateway - an address range alone says
little, most routers hand out the same ones. Where no gateway address can be read (macOS, a network
without a router) the private address ranges stand in. Only SHA-256 of either is kept, owner-only,
in `lan_home.json` next to Nox's data.

A network becomes home when its owner pairs a device in it (`nox.lan.install`). Until one is
remembered, any network will do; a file that cannot be read means none is home until the next
pairing.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import socket
import struct
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import psutil

from nox.core.logging import get_logger
from nox.ipc.tokens import write_secret_file

log = get_logger(__name__)

__all__ = ["HOME_FILE", "HomeNetworks", "Network", "current_network"]

HOME_FILE = "lan_home.json"
#: How many networks are kept; the oldest goes first.
MAX_REMEMBERED = 16


@dataclass(frozen=True)
class Network:
    """What this machine is connected to right now, as hashes."""

    #: One per default gateway whose hardware address could be read.
    gateways: frozenset[str] = frozenset()
    #: One per private IPv4 range this machine has an address in.
    ranges: frozenset[str] = frozenset()


def _hashed(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def current_network() -> Network:
    """The network as it is now. Nothing is sent beyond the local network (an ARP question to the
    router on Windows); whatever cannot be read is left out."""
    try:
        gateways = frozenset(_hashed(f"gw:{mac}") for mac in _gateway_macs())
    except (OSError, ValueError, AttributeError) as exc:
        log.warning("lan.gateway_unknown", error=type(exc).__name__)
        gateways = frozenset()
    try:
        ranges = frozenset(_hashed(f"net:{net}") for net in _private_ranges())
    except OSError as exc:
        log.warning("lan.ranges_unknown", error=type(exc).__name__)
        ranges = frozenset()
    return Network(gateways=gateways, ranges=ranges)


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


def _gateway_macs() -> set[str]:
    if sys.platform == "win32":
        return _windows_gateway_macs()
    if sys.platform.startswith("linux"):
        return _linux_gateway_macs(
            Path("/proc/net/route").read_text(encoding="ascii"),
            Path("/proc/net/arp").read_text(encoding="ascii"),
        )
    return set()


def _linux_gateway_macs(routes: str, arp: str) -> set[str]:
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
    return found


def _windows_gateway_macs() -> set[str]:  # pragma: no cover - Windows only
    if sys.platform != "win32":
        return set()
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
    for index in range(count):
        destination, mask, _policy, hop = struct.unpack_from("<4L", table.raw, 4 + index * 56)
        if destination or mask or not hop:
            continue
        mac = ctypes.create_string_buffer(8)
        length = wintypes.ULONG(len(mac))
        if (
            iphlpapi.SendARP(wintypes.DWORD(hop), 0, mac, ctypes.byref(length)) == 0
            and length.value
        ):
            found.add(mac.raw[: length.value].hex(":"))
    return found


class HomeNetworks:
    def __init__(self, path: Path, *, current: Callable[[], Network] = current_network) -> None:
        self._path = path
        self._current = current

    def _load(self) -> list[str] | None:
        """The remembered hashes; [] when there are none yet, None when the file is unreadable."""
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError):
            return None
        networks = raw.get("networks") if isinstance(raw, dict) else None
        if not isinstance(networks, list) or not all(isinstance(n, str) for n in networks):
            return None
        return networks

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
        return bool((now.gateways | now.ranges) & set(remembered))

    def remember(self) -> None:
        """The network this machine is in is home. By its gateway where that is known; the
        address range only when there is nothing better, as other places may use the same one."""
        now = self._current()
        found = now.gateways or now.ranges
        if not found:
            return
        kept = [n for n in self._load() or [] if n not in found]
        kept += sorted(found)
        try:
            write_secret_file(self._path, json.dumps({"networks": kept[-MAX_REMEMBERED:]}))
        except OSError as exc:
            log.error("lan.home_network_not_kept", error=type(exc).__name__)
            return
        log.info("lan.home_network_remembered", count=len(found))
