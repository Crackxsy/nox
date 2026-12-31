"""Persistent, read-only credentials for the stream overlay (IPC role `overlay`).

The session token changes on every core start, which is right for the dashboard and the desktop
pet - the shell hands them the new one - but wrong for a browser source in OBS: OBS keeps the URL
it was given, so an overlay built on the session token broke with every restart of Nox.

An overlay credential survives restarts and is worth almost nothing to someone who copies it:
the `overlay` role may subscribe to the pet's events and read the public state snapshot, and
nothing else (`nox.ipc.dispatch.ROLE_ALLOWLIST`, `nox.ipc.server.OVERLAY_EVENTS`). Only its
SHA-256 is stored - the token itself is 256 random bits, so a fast hash is enough - in an
owner-only file next to the rest of Nox's data. The plaintext exists once, in the URL handed to
OBS; showing the URL again means issuing a new credential, which replaces the old one.

A credential nobody has used for `MAX_IDLE` runs out: it is refused and no longer shown, and
setting the overlay up again issues a new one. An open connection counts as use (`note_in_use`),
so an overlay that runs for months is not cut off. What closes and revokes works on every stored
credential (`credentials`), what is shown on the good ones (`usable`).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import shutil
import threading
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from nox.ipc._log import get_logger
from nox.ipc.tokens import generate_token, write_secret_file

log = get_logger(__name__)

OVERLAY_TOKENS_FILE = "overlay_tokens.json"  # noqa: S105 - a file name, not a secret
#: The label `stream.overlay.setup` issues under; one credential per label.
OBS_LABEL = "obs"
#: How long a credential stays good without being used. OBS uses it at every start of Nox.
MAX_IDLE = timedelta(days=90)
#: A use is written down at most this often.
_NOTE_USE_EVERY = timedelta(days=1)
#: What a last use that cannot be read stands for: long ago.
_NEVER = datetime.min.replace(tzinfo=UTC)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class OverlayCredential:
    """One stored credential, without anything that would let it be used."""

    credential_id: str
    label: str
    created_at: str

    def public(self) -> dict[str, str]:
        return {"id": self.credential_id, "label": self.label, "created_at": self.created_at}


@dataclass(frozen=True)
class _Stored:
    credential: OverlayCredential
    digest: str
    last_used: datetime


class OverlayTokenStore:
    """Issue, verify and revoke overlay credentials; persisted as hashes in one JSON file."""

    def __init__(self, path: Path, *, clock: Callable[[], datetime] | None = None) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._clock = clock or (lambda: datetime.now(UTC))
        #: The file holds something that could not be read; it is kept aside when written over.
        self._unreadable = False
        #: Entries from before last uses were recorded: their count starts with this load.
        self._unstamped = False
        self._entries: list[_Stored] = self._load()
        if self._unstamped and not self._unreadable:
            self._try_save(self._entries)

    @property
    def path(self) -> Path:
        return self._path

    def _load(self) -> list[_Stored]:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as exc:
            # A damaged file means no overlay can connect until one is issued again - never that
            # an unknown token is accepted.
            log.warning("overlay_tokens_unreadable", path=str(self._path), error=str(exc))
            self._unreadable = True
            return []
        entries: list[_Stored] = []
        items = raw.get("credentials", []) if isinstance(raw, dict) else None
        if not isinstance(items, list):
            self._unreadable, items = True, []
        for item in items:
            try:
                entries.append(
                    _Stored(
                        OverlayCredential(
                            credential_id=str(item["id"]),
                            label=str(item["label"]),
                            created_at=str(item["created_at"]),
                        ),
                        str(item["sha256"]),
                        self._last_use(item),
                    )
                )
            except (KeyError, TypeError):
                self._unreadable = True
        return entries

    def _last_use(self, item: dict[str, Any]) -> datetime:
        if "last_used_at" not in item:
            self._unstamped = True
            return self._clock()
        try:
            stamp = datetime.fromisoformat(item["last_used_at"])
        except (TypeError, ValueError):
            return _NEVER
        return stamp if stamp.tzinfo is not None else _NEVER

    def _expired(self, entry: _Stored) -> bool:
        return self._clock() - entry.last_used > MAX_IDLE

    def _try_save(self, entries: list[_Stored]) -> None:
        """A note about use: a failure to write it must not refuse or end anything."""
        try:
            self._save(entries)
        except OSError as exc:
            log.warning("overlay_tokens_use_not_noted", error=type(exc).__name__)

    def _save(self, entries: list[_Stored]) -> None:
        """Write `entries`; the caller takes them over only once this returned."""
        data: dict[str, Any] = {
            "credentials": [
                {
                    **e.credential.public(),
                    "sha256": e.digest,
                    "last_used_at": e.last_used.isoformat(timespec="seconds"),
                }
                for e in entries
            ]
        }
        kept = self._keep_unreadable() if self._unreadable else None
        try:
            write_secret_file(self._path, json.dumps(data, indent=2))
        except BaseException:
            if kept is not None:
                kept.unlink(missing_ok=True)  # the original is still where it was
            raise
        if kept is not None:
            log.warning("overlay_tokens_set_aside", path=str(kept))
        self._unreadable = False

    def _keep_unreadable(self) -> Path | None:
        """Give what could not be read a second name, without taking the first away: the write
        replaces the file in one step. Raises rather than lose it."""
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
        kept = self._path.with_name(f"{self._path.name}.unreadable-{stamp}")
        try:
            os.link(self._path, kept)
        except FileNotFoundError:
            return None
        except OSError:
            shutil.copy2(self._path, kept)  # a filesystem without hard links
        return kept

    def issue(self, label: str = OBS_LABEL) -> tuple[OverlayCredential, str]:
        """A new credential for `label`, replacing (revoking) any earlier one with that label.
        Returns the credential and its token - the only time the token is ever available. The
        returned credential's id is what `adopt`/`revoke` take."""
        token = generate_token()
        now = self._clock()
        credential = OverlayCredential(
            credential_id=uuid.uuid4().hex[:12],
            label=label,
            created_at=now.isoformat(timespec="seconds"),
        )
        with self._lock:
            entries = [e for e in self._entries if e.credential.label != label]
            entries.append(_Stored(credential, _digest(token), now))
            self._save(entries)  # first: a failed write keeps the access there was
            self._entries = entries
        log.info("overlay_credential_issued", credential=credential.credential_id, label=label)
        return credential, token

    def verify(self, token: str) -> OverlayCredential | None:
        """The credential `token` belongs to, or None. Compares against every stored digest in
        constant time, without stopping at the first match."""
        if not token:
            return None
        digest = _digest(token)
        found: _Stored | None = None
        with self._lock:
            for entry in self._entries:
                if hmac.compare_digest(entry.digest, digest):
                    found = entry
            if found is None:
                return None
            if self._expired(found):
                log.warning("overlay_credential_expired", credential=found.credential.credential_id)
                return None
            now = self._clock()
            if now - found.last_used >= _NOTE_USE_EVERY:
                used = replace(found, last_used=now)
                self._entries = [used if e is found else e for e in self._entries]
                self._try_save(self._entries)
        return found.credential

    def adopt(self, credential_id: str, label: str) -> list[str]:
        """Give `credential_id` the label `label`, revoking any other credential that had it.
        Returns the revoked ids. Used to make a credential the overlay's only after the browser
        source actually points at it - until then the previous overlay keeps working."""
        with self._lock:
            target = next(
                (e for e in self._entries if e.credential.credential_id == credential_id), None
            )
            if target is None:
                raise KeyError(credential_id)
            doomed = [
                e.credential.credential_id
                for e in self._entries
                if e.credential.label == label and e is not target
            ]
            relabelled = _Stored(
                OverlayCredential(
                    credential_id=credential_id,
                    label=label,
                    created_at=target.credential.created_at,
                ),
                target.digest,
                target.last_used,
            )
            entries = [
                relabelled if e is target else e
                for e in self._entries
                if e.credential.credential_id not in doomed
            ]
            self._save(entries)
            self._entries = entries
        return doomed

    def revoke(self, credential_id: str) -> bool:
        with self._lock:
            kept = [e for e in self._entries if e.credential.credential_id != credential_id]
            if len(kept) == len(self._entries):
                return False
            self._save(kept)
            self._entries = kept
        log.info("overlay_credential_revoked", credential=credential_id)
        return True

    def revoke_label(self, label: str) -> list[str]:
        """Revoke every credential with `label`; returns their ids."""
        with self._lock:
            doomed = [
                e.credential.credential_id for e in self._entries if e.credential.label == label
            ]
            if not doomed:
                return []
            entries = [e for e in self._entries if e.credential.label != label]
            self._save(entries)
            self._entries = entries
        log.info("overlay_credentials_revoked", label=label, count=len(doomed))
        return doomed

    def note_in_use(self, credential_ids: Iterable[str]) -> None:
        """These credentials have a connection open right now."""
        wanted = set(credential_ids)
        with self._lock:
            now = self._clock()
            entries = [
                replace(e, last_used=now)
                if e.credential.credential_id in wanted and now - e.last_used >= _NOTE_USE_EVERY
                else e
                for e in self._entries
            ]
            if entries != self._entries:
                self._entries = entries
                self._try_save(entries)

    def credentials(self) -> list[OverlayCredential]:
        """Every stored credential, run-out ones too: nothing that must be closed or revoked may
        hide behind its age."""
        with self._lock:
            return [e.credential for e in self._entries]

    def usable(self) -> list[OverlayCredential]:
        """The credentials that still authenticate."""
        with self._lock:
            return [e.credential for e in self._entries if not self._expired(e)]
