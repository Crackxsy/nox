"""`nox-node unpair`: sign off at the Nox at home and drop this device's key.

The key, the certificate and the pairing go from this device in any case. Telling the core is one
short connection with the certificate that is about to be dropped; when the core cannot be
reached, the person is told to remove the device there. The uninstaller offers this."""

from __future__ import annotations

import asyncio
import json
import platform
from typing import NamedTuple

from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from nox import __version__
from nox.mcp.protocol import PROTOCOL_VERSION
from nox.node.device.cli.runtime import open_audit, refuse_during_session
from nox.node.device.cli_text import t
from nox.node.device.enroll import local_os
from nox.node.device.home import NodeHome, NodeIdentity
from nox.node.device.keystore import NodeKeyStore
from nox.node.wire import protocol as p
from nox.node.wire.manifest import manifest_hash
from nox.security.model import SecretStore

#: A person (or the uninstaller) is waiting: longer than this and the core counts as away.
LEAVE_TIMEOUT_S = 10.0
#: `nox node unpair` ends with this when this device is clean but still listed at home.
EXIT_STILL_LISTED = 3


class Unpaired(NamedTuple):
    message: str
    #: False: the core did not take the sign-off, so it still lists this device.
    home_told: bool


def _hello() -> str:
    return json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": p.M_INITIALIZE,
            "params": {
                "protocolVersion": PROTOCOL_VERSION,
                "node_protocol": p.NODE_PROTOCOL,
                "node_version": __version__[:32],
                "os": local_os(),
                "arch": (platform.machine() or "unknown")[:16].replace("-", "_"),
                "manifest_hash": manifest_hash(frozenset(), []),
            },
        }
    )


async def _tell_core(home: NodeHome, keystore: NodeKeyStore, identity: NodeIdentity) -> bool:
    """True when the core answered that this node is removed."""
    host = f"[{identity.core_host}]" if ":" in identity.core_host else identity.core_host
    context = keystore.client_context(ca_file=home.ca_file, cert_file=home.cert_file)
    async with connect(
        f"wss://{host}:{identity.node_port}{p.NODE_PATH}",
        ssl=context,
        server_hostname=identity.core_host,
        open_timeout=5,
        close_timeout=1,
        ping_interval=None,
        compression=None,
        max_size=p.MAX_FRAME_BYTES,
    ) as ws:
        await ws.send(_hello())
        answer = json.loads(await ws.recv())
        result = answer.get("result") if isinstance(answer, dict) else None
        if not isinstance(result, dict) or result.get("core_id") != identity.ca_fingerprint:
            return False
        await ws.send(json.dumps({"jsonrpc": "2.0", "id": 2, "method": p.M_LEAVE}))
        while True:
            message = json.loads(await ws.recv())
            if not isinstance(message, dict):
                return False
            method = message.get("method")
            if method == p.M_REVOKED:
                return True
            # The core's own requests carry a method; only the answer to ours does not. A core
            # that does not know the request refuses it.
            if method is None and message.get("id") == 2 and "error" in message:
                return False


async def _sign_off(home: NodeHome, keystore: NodeKeyStore, identity: NodeIdentity) -> bool:
    try:
        return await asyncio.wait_for(_tell_core(home, keystore, identity), LEAVE_TIMEOUT_S)
    except (OSError, TimeoutError, ValueError, WebSocketException):
        return False


def unpair(home: NodeHome, *, secrets: SecretStore | None) -> Unpaired:
    """Remove this device's pairing; returns what to tell the person."""
    identity = home.load_identity()
    if identity is None:
        return Unpaired(t("status_unpaired"), home_told=True)
    refuse_during_session(home)
    keystore = NodeKeyStore(home.key_file, secrets)
    told = asyncio.run(_sign_off(home, keystore, identity))
    keystore.delete()
    home.forget()
    open_audit(home).append(
        actor="local",
        tool="node",
        action="node.unpair",
        target="",
        decision="allow",
        result="core_told" if told else "core_unreachable",
    )
    return Unpaired(t("unpair_done" if told else "unpair_local_only"), home_told=told)
