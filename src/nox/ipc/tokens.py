"""Session and one-time worker tokens for the IPC hub.

- The session token is generated once per core start and written to `<runtime>/session.token` with
  owner-only permissions; on Windows `icacls` removes inheritance and grants only the current
  user. If that does not work, no token file is written at all (`write_secret_file`);
  `session_file_restricted` is then `False`, and the core turns it into a `limited` health entry -
  so a token that could not be protected is visible rather than lying around readable.
- Worker and plugin tokens are issued per spawn, delivered through the environment
  (`NOX_WORKER_TOKEN`, never on a command line), expire after a short lifetime and are consumed by
  the first authentication attempt, successful or not.
- Paired devices (`device`, see `nox.lan`) authenticate with their own long-lived token, checked
  by the device registry the network extension plugs in (`use_device_verifier`). They are only
  accepted on connections the network listener bridged in, and nothing else is accepted on those:
  a device in the home network can never pose as the shell, the pet or a worker.
- Overlay credentials (role `overlay`) are persistent and read-only; they live in
  `nox.ipc.overlay_tokens` and are checked here when a store for them is attached.
- Every comparison is constant-time.
"""

from __future__ import annotations

import contextlib
import hmac
import os
import secrets
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from nox.core.hooks import NamedHooks
from nox.ipc._log import get_logger
from nox.ipc.roles import DEVICE_ROLE

if TYPE_CHECKING:
    from nox.ipc.overlay_tokens import OverlayTokenStore

log = get_logger(__name__)

SESSION_TOKEN_FILE = "session.token"  # noqa: S105 - a file name, not a secret
WORKER_TOKEN_ENV = "NOX_WORKER_TOKEN"  # noqa: S105 - an env var name, not a secret
DEFAULT_WORKER_TOKEN_TTL_S = 60.0

TokenKind = Literal["session", "worker", "device", "overlay"]
SESSION_ROLES: frozenset[str] = frozenset({"shell", "pet", "dashboard"})
WORKER_ROLES: frozenset[str] = frozenset({"worker", "plugin"})
DEVICE_CLIENT_PREFIX = "device:"
#: token -> the paired device's id, or None for an unknown or revoked token.
DeviceVerifier = Callable[[str], "str | None"]
#: Roles whose one-time token is bound to the role itself: a token issued for one of these works
#: only for that role, and the role works only with such a token. `mcp` is Nox's MCP bridge
#: (`nox.mcp.bridge`), which may call `mcp.tools.list` and `mcp.tools.call` and nothing else.
BOUND_ROLES: frozenset[str] = frozenset({"mcp"})
#: The id prefix every plugin connection carries (`nox.plugins.manager.PLUGIN_CLIENT_PREFIX`).
PLUGIN_ID_PREFIX = "plugin:"
#: Roles that never authenticate over the hub (the core itself, the supervisor, the LAN gateway,
#: and `nox node`, which talks to its own listener with a client certificate).
HUBLESS_ROLES: frozenset[str] = frozenset({"core", "supervisor", "remote", "node"})
#: Paired devices: their own long-lived token, and only through the network listener.
DEVICE_ROLES: frozenset[str] = frozenset({DEVICE_ROLE})
#: Authenticated by a persistent overlay credential, never by the session token.
OVERLAY_ROLES: frozenset[str] = frozenset({"overlay"})
#: The label of an overlay credential issued to a paired node's overlay relay (`node:<id>`): the
#: only overlay credentials accepted through the network listener.
NODE_OVERLAY_PREFIX = "node:"

_CREATE_NO_WINDOW = 0x08000000


def generate_token() -> str:
    """256 bits of randomness, URL-safe (fits in a query string and an env var)."""
    return secrets.token_urlsafe(32)


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def restrict_to_owner(path: Path, *, directory: bool = False, strict: bool = True) -> bool:
    """Make `path` readable/writable by the current user only.

    Windows: `icacls <path> /inheritance:r /grant:r <DOMAIN\\user>:F` (pywin32 is not a dependency);
    for a `directory` the grant is inherited by what is created in it (`(OI)(CI)F`). Returns False
    when that did not work - whatever went wrong, an exception included.
    POSIX: chmod 600 (700 for a directory). With `strict` (the default, and what every writer of a
    secret relies on) a failing chmod raises `OSError`; with `strict=False` - only for callers that
    act on the result themselves, such as backups (`nox.data.backup`) - it returns False instead.
    """
    if sys.platform != "win32":
        try:
            os.chmod(path, 0o700 if directory else 0o600)
        except OSError as exc:
            if strict:
                raise
            log.warning("token_acl_failed", error=f"{type(exc).__name__}: {exc}")
            return False
        return True
    user = os.environ.get("USERNAME")
    if not user:
        log.warning("token_acl_skipped", reason="USERNAME not set")
        return False
    domain = os.environ.get("USERDOMAIN")
    principal = f"{domain}\\{user}" if domain else user
    grant = f"{principal}:(OI)(CI)F" if directory else f"{principal}:F"
    cmd = ["icacls", str(path), "/inheritance:r", "/grant:r", grant]
    try:
        # Bytes, not text: icacls writes in the console's OEM code page, and a name with an
        # umlaut in it must not turn a refused - or a granted - restriction into an exception.
        result = subprocess.run(  # noqa: S603 - fixed argv, no shell
            cmd, capture_output=True, check=False, creationflags=_CREATE_NO_WINDOW
        )
    except Exception as exc:  # noqa: BLE001 - any failure means "not restricted"
        log.warning("token_acl_failed", error=f"{type(exc).__name__}: {exc}")
        return False
    if result.returncode != 0:
        log.warning("token_acl_failed", returncode=result.returncode, stderr=_console_text(result))
        return False
    return True


def _console_text(result: subprocess.CompletedProcess[bytes]) -> str:
    """What icacls said, readable whatever its code page - for the log only."""
    raw = result.stderr or result.stdout or b""
    if isinstance(raw, str):
        return raw.strip()
    return raw.decode("utf-8", errors="replace").strip()


class SecretNotProtectedError(PermissionError):
    """A secret file could not be made the current user's alone, so nothing was written to it."""


#: A new file only, never through a link: whatever stood at the path before is removed first.
_SECRET_FLAGS = (
    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
)


def write_secret_file(path: Path, content: str) -> bool:
    """Write `content` to `path`, readable by the current user only - or not at all.

    Whatever is at `path` already (an old copy, a planted link, someone else's file) is removed,
    not reused: the file is created new with mode 0600, restricted (`restrict_to_owner`, the ACL on
    Windows) while it is still empty, and only then written. If the restriction fails, the empty
    file is removed and `SecretNotProtectedError` (a `PermissionError`) is raised - no caller can
    leave a secret in a file others may read. Returns True.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(FileNotFoundError):
        path.unlink()
    fd = os.open(path, _SECRET_FLAGS, 0o600)
    try:
        if not restrict_to_owner(path):
            raise SecretNotProtectedError(
                f"{path.name} could not be made readable by this user only"
            )
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            handle.write(content)
    except BaseException:
        if fd != -1:
            os.close(fd)
        path.unlink(missing_ok=True)
        raise
    return True


def read_session_token(runtime_dir: Path) -> str:
    """Read the session token written by the core (used by the shell)."""
    token = (runtime_dir / SESSION_TOKEN_FILE).read_text(encoding="utf-8").strip()
    if len(token) < 16:
        raise ValueError("session token file is empty or too short")
    return token


@dataclass(frozen=True)
class WorkerToken:
    worker_id: str
    expires_at: float
    #: Empty for worker/plugin tokens; one of `BOUND_ROLES` for a role-bound token.
    role: str = ""


@dataclass(frozen=True)
class AuthDecision:
    ok: bool
    kind: TokenKind | None = None
    reason: str = ""
    #: The paired device behind a `device` token.
    device_id: str = ""
    #: Which persistent credential authenticated the connection (overlay only), so revoking the
    #: credential can close the connections that used it.
    credential_id: str = ""
    #: The paired node an overlay credential was issued to (`node:<id>`), or "".
    overlay_node: str = ""


class TokenStore:
    """Holds the per-start session token and outstanding one-time worker tokens."""

    def __init__(
        self,
        session_token: str | None = None,
        *,
        worker_ttl_s: float = DEFAULT_WORKER_TOKEN_TTL_S,
        clock: Callable[[], float] = time.monotonic,
        overlay: OverlayTokenStore | None = None,
    ) -> None:
        self._session = session_token or generate_token()
        self._overlay = overlay
        self._worker_ttl_s = worker_ttl_s
        self._clock = clock
        self._worker: dict[str, WorkerToken] = {}
        self._session_file: Path | None = None
        self._session_file_restricted: bool | None = None
        self._device_verifier: DeviceVerifier | None = None
        #: Whether the node an overlay credential was issued to (`node:<id>`) may still hold one
        #: (`add_node_overlay_check`). None registered, or one failing: no node overlay over the
        #: network.
        self._node_overlay_checks: NamedHooks[Callable[[str], bool]] = NamedHooks(
            "node overlay check"
        )

    def add_node_overlay_check(self, name: str, check: Callable[[str], bool]) -> None:
        """Ask `check(device_id)` whenever a node's overlay credential is used over the network.
        Every registered check must say yes (a check can only narrow what the others allow), and
        with none registered the answer is no. A name registers once: a second registration under
        it raises `DuplicateHookError`."""
        self._node_overlay_checks.add(name, check)

    @property
    def session_token(self) -> str:
        return self._session

    @property
    def overlay(self) -> OverlayTokenStore | None:
        return self._overlay

    @property
    def session_file(self) -> Path | None:
        return self._session_file

    @property
    def session_file_restricted(self) -> bool | None:
        """None until written; False means the ACL could not be tightened, so the file was not
        written (report as degraded)."""
        return self._session_file_restricted

    def write_session_token(self, runtime_dir: Path) -> Path:
        path = runtime_dir / SESSION_TOKEN_FILE
        try:
            self._session_file_restricted = write_secret_file(path, self._session)
        except SecretNotProtectedError:
            # Not written rather than written readable; the health page says so.
            self._session_file_restricted = False
            log.error("session_token_not_written", file=path.name)
            return path
        self._session_file = path
        log.info("session_token_written", path=str(path), restricted=self._session_file_restricted)
        return path

    def remove_session_token(self) -> None:
        if self._session_file is not None:
            self._session_file.unlink(missing_ok=True)
            self._session_file = None

    # -- worker tokens ------------------------------------------------------------

    def issue_worker_token(
        self, worker_id: str, *, ttl_s: float | None = None, role: str = ""
    ) -> str:
        """Issue a one-time token for a spawn of `worker_id` (e.g. "worker:stt"); `role` binds it
        to one of `BOUND_ROLES` (e.g. the MCP bridge) instead of the worker roles."""
        if role and role not in BOUND_ROLES:
            raise ValueError(f"role {role!r} cannot hold a bound token")
        self.purge_expired()
        ttl = self._worker_ttl_s if ttl_s is None else ttl_s
        token = generate_token()
        self._worker[token] = WorkerToken(
            worker_id=worker_id, expires_at=self._clock() + ttl, role=role
        )
        log.debug("worker_token_issued", worker_id=worker_id, ttl_s=ttl)
        return token

    def worker_env(self, worker_id: str, *, ttl_s: float | None = None) -> Mapping[str, str]:
        """Environment additions for a worker spawn (never pass the token on the command line)."""
        return {WORKER_TOKEN_ENV: self.issue_worker_token(worker_id, ttl_s=ttl_s)}

    def outstanding_worker_tokens(self) -> int:
        self.purge_expired()
        return len(self._worker)

    def purge_expired(self) -> int:
        now = self._clock()
        expired = [t for t, meta in self._worker.items() if meta.expires_at <= now]
        for t in expired:
            del self._worker[t]
        return len(expired)

    # -- devices --------------------------------------------------------------------------------

    def use_device_verifier(self, verifier: DeviceVerifier | None) -> None:
        """Plug in (or, with None, remove) the registry that recognises paired devices."""
        self._device_verifier = verifier

    # -- authentication -------------------------------------------------------------------------

    def authenticate(
        self, token: str, role: str, client_id: str, *, via_lan: bool = False
    ) -> AuthDecision:
        """Check `token` for a connection claiming `role`/`client_id`; worker tokens are used up.

        `via_lan` says the connection came through the network listener. Such a connection may
        only be a paired device - or the read-only overlay of a paired node's overlay relay,
        with a credential the core issued to that node (label `node:<id>`) - and a paired
        device may only come that way.
        """
        if via_lan:
            if role in OVERLAY_ROLES:
                credential = self._overlay.verify(token) if self._overlay is not None else None
                if credential is None or not credential.label.startswith(NODE_OVERLAY_PREFIX):
                    return AuthDecision(ok=False, reason="no overlay credential of a paired node")
                if not self._node_may_hold(credential.label[len(NODE_OVERLAY_PREFIX) :]):
                    return AuthDecision(ok=False, reason="the node may not show an overlay now")
                return AuthDecision(
                    ok=True,
                    kind="overlay",
                    credential_id=credential.credential_id,
                    overlay_node=credential.label[len(NODE_OVERLAY_PREFIX) :],
                )
            if role != DEVICE_ROLE:
                return AuthDecision(ok=False, reason="only paired devices connect over the network")
            return self._authenticate_device(token, client_id)
        if role == DEVICE_ROLE:
            return AuthDecision(ok=False, reason="a device connects over the network listener only")
        if role in SESSION_ROLES:
            if constant_time_equals(token, self._session):
                return AuthDecision(ok=True, kind="session")
            return AuthDecision(ok=False, reason="invalid token")
        if role in WORKER_ROLES:
            # A plugin is `plugin:<id>` with role `plugin`, and only that: a plugin's token may
            # not connect as a `worker` (which would skip what the hub applies to plugins), and
            # a worker may not take a plugin's identity.
            decision = self._authenticate_worker(token, client_id, role="")
            if decision.ok and (role == "plugin") != client_id.startswith(PLUGIN_ID_PREFIX):
                return AuthDecision(ok=False, reason="the client id does not match the role")
            return decision
        if role in BOUND_ROLES:
            return self._authenticate_worker(token, client_id, role=role)
        if role in OVERLAY_ROLES:
            # Never the session token: an overlay connection is read-only whatever it holds.
            credential = self._overlay.verify(token) if self._overlay is not None else None
            if credential is None:
                return AuthDecision(ok=False, reason="invalid or revoked overlay credential")
            return AuthDecision(ok=True, kind="overlay", credential_id=credential.credential_id)
        return AuthDecision(ok=False, reason=f"role {role!r} cannot authenticate over the hub")

    def _node_may_hold(self, device_id: str) -> bool:
        if not self._node_overlay_checks:
            return False
        try:
            return all(check(device_id) for check in self._node_overlay_checks)
        except Exception:  # noqa: BLE001 - cannot tell: no
            return False

    def _authenticate_worker(self, token: str, client_id: str, *, role: str) -> AuthDecision:
        now = self._clock()
        matched: str | None = None
        # Scan every outstanding token with a constant-time compare (no early exit on match).
        for candidate in list(self._worker):
            if constant_time_equals(token, candidate):
                matched = candidate
        if matched is None:
            return AuthDecision(ok=False, reason="invalid token")
        meta = self._worker.pop(matched)  # consumed on first use, valid or not
        if meta.expires_at <= now:
            return AuthDecision(ok=False, reason="token expired")
        if meta.worker_id != client_id:
            return AuthDecision(ok=False, reason="token was issued for a different worker id")
        if meta.role != role:
            return AuthDecision(ok=False, reason="token was issued for a different role")
        return AuthDecision(ok=True, kind="worker")

    def _authenticate_device(self, token: str, client_id: str) -> AuthDecision:
        verifier = self._device_verifier
        if verifier is None:
            return AuthDecision(ok=False, reason="network access is off")
        device_id = verifier(token)
        if device_id is None:
            return AuthDecision(ok=False, reason="unknown or revoked device")
        if client_id != f"{DEVICE_CLIENT_PREFIX}{device_id}":
            return AuthDecision(ok=False, reason="the token belongs to a different device")
        return AuthDecision(ok=True, kind="device", device_id=device_id)
