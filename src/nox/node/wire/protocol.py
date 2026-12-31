"""The node protocol: what a `nox node` and its core say to each other, and nothing more.

A node dials out to the core's node listener (`wss://<core>:47844/node/v1`, mutual TLS against
the installation's own authority, `nox.node.hub.listener`) and the two speak JSON-RPC 2.0 over that
one WebSocket. The core is an MCP *client* of the node (`tools/list`, `tools/call`); the node may
send only the handful of methods in `NODE_TO_CORE` - a node cannot chat, read memory, answer a
permission prompt or reach another node, because no such method exists on this channel.

Every model here bounds every string and every list: what a node sends is untrusted until it was
validated, and a frame larger than `MAX_FRAME_BYTES` ends the connection. **Unknown fields** in a
message from the other side are ignored (`_Peer`, `extra="ignore"`): a peer of the next protocol
may add a field without breaking this one, and the fields this release knows keep their strict
types. Only what is read from this machine's own files and what a receipt signs (`NoxCallMeta`,
`PairLink`) forbids unknown fields (`_Strict`): there an unknown field is never harmless.

Pairing link (shown as a QR code on a trusted core session):
`nox-node://pair?h=<host>&p=<port>&c=<code>&fp=<SHA-256 of the authority, 64 hex digits>`. The
fingerprint lets the new node pin the authority before it sends anything, so a device in the
home network that answers in the core's place is refused instead of trusted on first contact.
"""

from __future__ import annotations

import ipaddress
import json
import re
import unicodedata
from typing import Annotated, Any, Literal
from urllib.parse import parse_qs, urlencode, urlsplit

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

__all__ = [
    "BLOB_CHUNK_BYTES",
    "CONFIRM_TIMEOUT_S",
    "CORE_TO_NODE",
    "MAX_FRAME_BYTES",
    "MAX_RESULT_BYTES",
    "NODE_PATH",
    "NODE_PORT",
    "NODE_PROTOCOL",
    "NODE_PROTOCOL_RANGE",
    "NODE_TO_CORE",
    "Blob",
    "ConfirmResult",
    "Killed",
    "NodeHello",
    "NodeHelloHead",
    "NodePairRequest",
    "NodePairResponse",
    "NoxCallMeta",
    "PairLink",
    "PairLinkError",
    "Ping",
    "RENEW_WINDOW_DAYS",
    "RenewRequest",
    "SecurityKill",
    "escape_controls",
    "safe_name",
]

#: The protocol this release speaks, and the range of node protocols the core accepts. A node
#: outside the range is told "update needed" and offered nothing.
NODE_PROTOCOL = 1
NODE_PROTOCOL_RANGE: tuple[int, int] = (1, 1)
NODE_PORT = 47844
NODE_PATH = "/node/v1"
#: One WebSocket frame. Larger results (a screenshot) travel as `nox/blob` chunks.
MAX_FRAME_BYTES = 1024 * 1024
#: One tool result, all its blob chunks together.
MAX_RESULT_BYTES = 8 * 1024 * 1024
BLOB_CHUNK_BYTES = 512 * 1024
#: A node asks for a new certificate once its current one has this many days left (that is,
#: from day 20 of 30). The core refuses earlier requests (one more day of slack for clocks).
RENEW_WINDOW_DAYS = 10
#: How long the person at a device gets to answer a question there. The core adds it to its own
#: wait for a call that may ask (`NodeRegistry.call`, `ROUTED_TIMEOUT_S`); the device's dialog
#: gives up after exactly this long.
CONFIRM_TIMEOUT_S = 60

# ---- methods ---------------------------------------------------------------------------------

M_INITIALIZE = "initialize"
M_INITIALIZED = "notifications/initialized"
M_TOOLS_LIST = "tools/list"
M_TOOLS_CALL = "tools/call"
M_LIST_CHANGED = "notifications/tools/list_changed"
M_KILL = "nox/kill"
M_KILLED = "nox/killed"
M_RESUME = "nox/resume"
M_REVOKED = "nox/revoked"
M_POLICY = "nox/policy"
#: core -> node: games to watch on top of the node's own list (an addition, never a removal).
M_GAMES = "nox/games"
#: core -> node: the user's own privacy zones, on top of the shipped ones (an addition only).
M_ZONES = "nox/zones"
M_PING = "nox/ping"
M_PONG = "nox/pong"
M_CONFIRM_RESULT = "nox/confirm_result"
M_SECURITY_KILL = "security.kill"
M_BLOB = "nox/blob"
#: node -> core: a new certificate for the same key, over the already authenticated channel.
M_RENEW = "nox/renew"
#: A node signs off for good: the core removes it as a removal in the dashboard does.
M_LEAVE = "nox/leave"

# ---- satellites: only between a core and a node that agreed on them (`features`) ---------------

#: node -> core: what the voice satellite heard, as text (never audio). Answered at once with
#: `{accepted, reason}`; the answer to the question follows as `nox/voice/say`.
M_VOICE_HEARD = "nox/voice/heard"
#: node -> core: how loud the node's own speech is right now, for a pet (`tts.level`). A number.
M_VOICE_LEVEL = "nox/voice/level"
#: node -> core: a read-only overlay credential for this node's overlay relay
#: (`nox.node.device.overlay`).
M_OVERLAY_CREDENTIAL = "nox/overlay/credential"
#: core -> node: one sentence of the answer to an utterance this node sent (`turn_id`).
M_VOICE_SAY = "nox/voice/say"
#: core -> node: stop speaking the answer to `turn_id` (a new question, a stop).
M_VOICE_CANCEL = "nox/voice/cancel"
#: core -> node: whether this core's privacy lets the node's microphone listen right now.
M_VOICE_GATE = "nox/voice/gate"
#: core -> node: the panic button - OBS on that node goes to its privacy scene and stays as it is.
M_OBS_PANIC = "nox/obs/panic"

#: What a core of this release understands (`features` in its `initialize` answer). A node sends
#: a satellite method only to a core that named its feature: an older core would count it as a
#: violation and close the connection.
FEATURE_VOICE = "voice"
FEATURE_OVERLAY = "overlay"
FEATURE_OBS_PANIC = "obs_panic"
#: node -> core: a computer-use session there is bound to the program `session_start` names.
FEATURE_SESSION_PROGRAM = "session_program"
FEATURES: frozenset[str] = frozenset(
    {FEATURE_VOICE, FEATURE_OVERLAY, FEATURE_OBS_PANIC, FEATURE_SESSION_PROGRAM}
)

#: Everything a node may send to the core - the role `node` allow-list. Anything else is answered
#: with "method not found", counted, and after a few the connection is closed.
NODE_TO_CORE: frozenset[str] = frozenset(
    {
        M_INITIALIZE,
        M_INITIALIZED,
        M_KILLED,
        M_PING,
        M_PONG,
        M_CONFIRM_RESULT,
        M_SECURITY_KILL,
        M_LIST_CHANGED,
        M_BLOB,
        M_RENEW,
        M_LEAVE,
        M_VOICE_HEARD,
        M_VOICE_LEVEL,
        M_OVERLAY_CREDENTIAL,
    }
)
#: Everything the core sends to a node. `nox/policy` may only narrow what the node offers.
CORE_TO_NODE: frozenset[str] = frozenset(
    {
        M_TOOLS_LIST,
        M_TOOLS_CALL,
        M_KILL,
        M_RESUME,
        M_REVOKED,
        M_POLICY,
        M_GAMES,
        M_ZONES,
        M_PING,
        M_PONG,
        M_VOICE_SAY,
        M_VOICE_CANCEL,
        M_VOICE_GATE,
        M_OBS_PANIC,
    }
)
#: The satellite methods among them: the agent hands these to the satellite that registered.
SATELLITE_TO_NODE: frozenset[str] = frozenset(
    {M_VOICE_SAY, M_VOICE_CANCEL, M_VOICE_GATE, M_OBS_PANIC}
)

# ---- text from the other side ----------------------------------------------------------------

#: A tool, method or group name as it may be recorded verbatim. Anything else is recorded escaped.
_SAFE_NAME = re.compile(r"^[A-Za-z0-9_.*:/-]{1,96}$")


def escape_controls(text: str) -> str:
    """`text` with every C0/C1 control character, DEL, line break and format character (bidi
    overrides such as U+202E) written as an escape (`\\x1b`, `\\u202e`). What a node or a core
    sends can then neither drive a terminal nor fake a line of an audit display."""
    out: list[str] = []
    for char in text:
        code = ord(char)
        if code < 0x20 or 0x7F <= code <= 0x9F:
            out.append(f"\\x{code:02x}")
        elif unicodedata.category(char) in ("Cf", "Zl", "Zp", "Co", "Cs", "Cn"):
            out.append(f"\\u{code:04x}" if code <= 0xFFFF else f"\\U{code:08x}")
        else:
            out.append(char)
    return "".join(out)


#: Runs of spaces are counted, not shown: a wide gap can push the part that matters out of view.
_SPACE_RUN = re.compile(r" {3,}")


def _visible(char: str) -> bool:
    """Shown as itself: printable ASCII and the Latin-1 letters (umlauts, accents). Everything
    else - other scripts (look-alikes), bidi and zero-width characters, C1 controls - is escaped."""
    code = ord(char)
    return 0x20 <= code <= 0x7E or (0xC0 <= code <= 0xFF and code not in (0xD7, 0xF7))


def render(value: Any) -> str:
    """One value the way a person decides on it - the same text in the core's permission target
    and in the device's dialog: a string JSON-quoted (so a space or a quote inside it is visible
    and two arguments never read as one), every character outside `_visible` escaped
    (`\\u202e`), runs of spaces counted (`[40 spaces]`); a list token by token."""
    if isinstance(value, str):
        quoted = json.dumps(value, ensure_ascii=False)
        out = []
        for char in quoted:
            code = ord(char)
            if _visible(char):
                out.append(char)
            else:
                out.append(f"\\u{code:04x}" if code <= 0xFFFF else f"\\U{code:08x}")
        return _SPACE_RUN.sub(lambda m: f"[{len(m.group())} spaces]", "".join(out))
    if isinstance(value, list | tuple):
        return "[" + ", ".join(render(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{render(str(k))}: {render(v)}" for k, v in value.items()) + "}"
    return json.dumps(value, ensure_ascii=True, default=str)


def safe_name(value: object, limit: int = 96) -> str:
    """A name for an audit entry or a log line: itself when it is a plain name, otherwise its
    escaped form - never raw control characters."""
    text = value if isinstance(value, str) else repr(value)
    if _SAFE_NAME.fullmatch(text):
        return text
    return escape_controls(text)[:limit]


# ---- field types -----------------------------------------------------------------------------

_Id = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.:-]{1,64}$")]
_Hex64 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
_Short = Annotated[str, StringConstraints(max_length=64)]
OsName = Literal["windows", "linux", "macos"]
RiskName = Literal["read", "low", "medium", "high", "critical"]


class _Strict(BaseModel):
    """Local files and receipt-signed content: an unknown field is refused."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class _Peer(BaseModel):
    """A message from the other side of the channel: unknown fields are ignored (a newer peer may
    add one), every known field keeps its strict type and bound."""

    model_config = ConfigDict(extra="ignore", frozen=True)


#: A capability one side names in its hello (`features`): a short lower-case word.
_Feature = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,31}$")]


class SessionReport(_Peer):
    """The node's own truth about computer use on it, in every answer, pong and hello: the
    session generation (strictly increasing over the node's runs), whether a session is open
    now, and its id. The core derives its approval lock only from sessions it started itself
    (`nox.node.hub.world_routes.NodeControl`). Strict types: "no" is not a boolean here."""

    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)

    gen: int = Field(ge=0, le=2**62)
    active: bool
    id: str = Field(default="", max_length=64, pattern=r"^[0-9a-f]{0,64}$")


class NodeHelloHead(_Peer):
    """The least of a hello: enough to answer a node of another protocol `compatible: false`
    instead of dropping it when the rest of its hello is not what this release expects."""

    node_protocol: int = Field(ge=0, le=1000)
    protocolVersion: str = Field(default="", max_length=32)  # noqa: N815 - MCP's field name


class NodeHello(_Peer):
    """`initialize` from the node: who it is and what it offers (by hash; the list comes later)."""

    protocolVersion: str = Field(max_length=32)  # noqa: N815 - MCP's field name
    node_protocol: int = Field(ge=0, le=1000)
    node_version: str = Field(max_length=32)
    os: OsName
    arch: str = Field(max_length=16, pattern=r"^[A-Za-z0-9_]{1,16}$")
    manifest_hash: _Hex64
    #: Whether the person at this device can be asked (a screen and a working dialog). Only then
    #: does the core leave a high-risk confirmation to the device.
    confirmer: bool = False
    clientInfo: dict[_Short, _Short] = Field(default_factory=dict, max_length=4)  # noqa: N815
    #: Computer use on this device right now (`SessionReport`); None from a node without it.
    session: SessionReport | None = None
    #: This device's own network addresses: a paired browser connecting from one of them sits on
    #: this PC (`nox.node.hub.world_routes.NodeControl.from_controlled`).
    addresses: list[Annotated[str, StringConstraints(max_length=64)]] = Field(
        default_factory=list, max_length=16
    )
    #: What this node understands beyond the base protocol (`FEATURES` on the core's side). The
    #: core only reads it; an unknown word is no error.
    features: list[_Feature] = Field(default_factory=list, max_length=16)


class NoxCallMeta(_Strict):
    """`_nox` on every `tools/call`: which call this is, how risky the core judged it, the core's
    receipt for a side effect (checked on the node, `nox.node.device.gate`) and when it stops being
    valid."""

    call_id: _Id
    turn_id: str = Field(default="", max_length=64)
    risk: RiskName
    receipt: str | None = Field(default=None, max_length=512)
    deadline: float = Field(ge=0)
    #: Who allowed it on the core (`policy`, `user`, `core`), as signed in the receipt.
    decided_by: str = Field(default="", max_length=32)
    #: High risk: the core left the decision to this device.
    confirm_on_device: bool = False
    #: The conversation held content Nox did not write (the device's dialog says so).
    tainted: bool = False
    #: When the core made the receipt (its clock); validity is measured from here.
    issued_at: float = Field(default=0.0, ge=0)


class Ping(_Peer):
    seq: int = Field(ge=0)
    ts: float = Field(ge=0)
    #: In a node's `nox/pong`: why it refuses everything right now ("" = it does not).
    state: str = Field(default="", max_length=32)
    #: In a node's `nox/pong`: computer use on it right now (`SessionReport`).
    session: SessionReport | None = None
    #: In a node's `nox/pong`: its own addresses now (like `NodeHello.addresses`).
    addresses: list[Annotated[str, StringConstraints(max_length=64)]] | None = Field(
        default=None, max_length=16
    )


class ZonesAdd(_Peer):
    """`nox/zones`: program names or title words no input may go to (`privacy.zones`)."""

    add: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(
        default_factory=list, max_length=128
    )


class GamesAdd(_Peer):
    """`nox/games`: the core's watched games, added to the node's own list."""

    add: list[Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9 _.+()\-]{0,63}$")]] = Field(
        default_factory=list, max_length=64
    )


class Killed(_Peer):
    """The node's answer to `nox/kill`: the calls it stopped."""

    call_ids: list[_Id] = Field(default_factory=list, max_length=256)


class ConfirmResult(_Peer):
    """The outcome of a confirmation shown on the node itself."""

    call_id: _Id
    decision: Literal["allow", "deny", "timeout"]


class SecurityKill(_Peer):
    """A stop pressed on the node. Always honoured: stopping is always safe (DoS accepted)."""

    reason: str = Field(default="", max_length=200)


class Blob(_Peer):
    """One chunk of a large result; `data` is base64."""

    call_id: _Id
    seq: int = Field(ge=0, le=64)
    last: bool
    data: str = Field(max_length=(BLOB_CHUNK_BYTES * 4) // 3 + 8)


class RenewRequest(_Peer):
    """`nox/renew`: a certificate request for the key this node already holds. Only the key is
    used (`nox.lan.tls.issue_client_certificate`); another key is refused."""

    csr: str = Field(min_length=64, max_length=4096)


# ---- satellites: the parameters of their methods -----------------------------------------------

#: A turn the node started: 32 hex digits it chose itself.
_TurnId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
_OptionalTurn = Annotated[str, StringConstraints(pattern=r"^(?:[0-9a-f]{32})?$")]
#: Longest utterance a node may send, and longest sentence of an answer.
MAX_HEARD_CHARS = 500
MAX_SAY_CHARS = 600
Language = Literal["de", "en"]


class VoiceHeard(_Peer):
    """`nox/voice/heard`: one utterance the node's voice satellite recognised, as text."""

    turn_id: _TurnId
    text: str = Field(min_length=1, max_length=MAX_HEARD_CHARS)
    language: Language = "de"
    #: The room the satellite says it stands in; empty: not set (or an older node).
    room: str = Field(default="", max_length=40)


class VoiceLevel(_Peer):
    """`nox/voice/level`: the loudness of the node's own speech (RMS 0..1), never the words."""

    level: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    turn_id: _OptionalTurn = ""


class OverlayCredentialRequest(_Peer):
    """`nox/overlay/credential`: nothing to say - the node is who the credential is for."""


class VoiceSay(_Peer):
    """`nox/voice/say`: one sentence of the answer to the node's own utterance `turn_id`."""

    turn_id: _TurnId
    seq: int = Field(ge=0, le=200)
    text: str = Field(default="", max_length=MAX_SAY_CHARS)
    language: Language = "de"
    #: The last sentence of this answer (it may be empty: the answer simply ends).
    last: bool = False


class VoiceCancel(_Peer):
    turn_id: _OptionalTurn = ""


class VoiceGate(_Peer):
    """`nox/voice/gate`: whether the core's privacy lets the microphone listen (default: no)."""

    capture: bool
    reason: str = Field(default="", max_length=64)


class ObsPanic(_Peer):
    reason: str = Field(default="", max_length=64)


class NodePairRequest(_Peer):
    """`POST /api/node/pair` from a new node: the one-time code and a certificate request."""

    code: str = Field(min_length=4, max_length=16)
    csr: str = Field(min_length=64, max_length=4096)
    name: _Short = ""
    os: OsName
    arch: str = Field(max_length=16, pattern=r"^[A-Za-z0-9_]{1,16}$")
    version: str = Field(max_length=32)


class NodePairResponse(_Peer):
    node_id: str
    name: str
    cert: str
    ca_cert: str
    core_id: str
    node_port: int
    #: The core's receipt key (Ed25519, base64): the node pins it (`nox.node.wire.receipts`).
    receipt_key: str = ""


# ---- the pairing link ------------------------------------------------------------------------

LINK_SCHEME = "nox-node"
_CODE = re.compile(r"^[23456789ABCDEFGHJKMNPQRSTVWXYZ]{8}$")
_HOST = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62})(?:\.[a-z0-9](?:[a-z0-9-]{0,62}))*$")
_PAIR_HOST_SUFFIXES = (".local", ".home.arpa")


class PairLinkError(ValueError):
    """Not a pairing link this release understands."""


def _check_host(host: str) -> str:
    """A private or loopback address, or a `.local` / `.home.arpa` name - what the authority may
    vouch for. Anything else cannot be the core and is refused before any connection."""
    host = host.strip().lower().rstrip(".")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if host != "localhost" and not (
            _HOST.fullmatch(host) and host.endswith(_PAIR_HOST_SUFFIXES)
        ):
            raise PairLinkError("the link names a host Nox cannot be at") from None
        return host
    if not (address.is_private or address.is_loopback or address.is_link_local):
        raise PairLinkError("the link names a public address")
    return str(address)


class PairLink(_Strict):
    host: str
    port: int = Field(ge=1, le=65535)
    code: str
    ca_fingerprint: _Hex64

    def to_url(self) -> str:
        query = urlencode(
            {"h": self.host, "p": self.port, "c": self.code, "fp": self.ca_fingerprint}
        )
        return f"{LINK_SCHEME}://pair?{query}"

    @classmethod
    def make(cls, *, host: str, port: int, code: str, ca_fingerprint: str) -> PairLink:
        """`ca_fingerprint` may be written `AB:CD:..` (as `nox.lan.tls.fingerprint` returns it)."""
        return cls.parse_parts(host=host, port=str(port), code=code, fp=ca_fingerprint)

    @classmethod
    def parse_parts(cls, *, host: str, port: str, code: str, fp: str) -> PairLink:
        code = code.strip().upper()
        if not _CODE.fullmatch(code):
            raise PairLinkError("the link carries no valid pairing code")
        fp = fp.replace(":", "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", fp):
            raise PairLinkError("the link carries no valid fingerprint")
        if not port.isdigit() or not 0 < int(port) < 65536:
            raise PairLinkError("the link carries no valid port")
        return cls(host=_check_host(host), port=int(port), code=code, ca_fingerprint=fp)

    @classmethod
    def parse(cls, text: str) -> PairLink:
        parts = urlsplit(text.strip())
        if parts.scheme != LINK_SCHEME or parts.netloc != "pair" or parts.fragment:
            raise PairLinkError("not a Nox node pairing link")
        try:
            query = parse_qs(parts.query, strict_parsing=True, max_num_fields=8)
        except ValueError as exc:
            raise PairLinkError("the link is malformed") from exc
        if set(query) != {"h", "p", "c", "fp"} or any(len(v) != 1 for v in query.values()):
            raise PairLinkError("the link is incomplete")
        return cls.parse_parts(
            host=query["h"][0], port=query["p"][0], code=query["c"][0], fp=query["fp"][0]
        )
