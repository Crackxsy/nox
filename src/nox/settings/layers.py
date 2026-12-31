"""User-layer (layer 2, `user.yaml`) read/write helpers shared by `nox onboard` and the dashboard.

The four layers are Defaults -> User -> Profile/Preset -> Runtime Override. Both writers
that exist - the onboarding wizard and `config.set` - must touch exactly the same file, in the
same way, or the two would silently disagree about where a setting lives. The implementation
therefore lives here and `nox.onboarding.wizard` re-exports it.

The document is round-tripped through `ruamel.yaml` (#22): comments, key order, quoting style and
unknown keys all survive a write, and only the keys named in the patch change. What lands on disk
is plain YAML - every reader (`nox.core.config`, `load_existing_user_layer` below) still parses it
with `yaml.safe_load`, and a file this module has never seen is adopted as it is written.
"""

from __future__ import annotations

import io
import os
import re
import shutil
import tempfile
import threading
from collections.abc import Mapping, MutableMapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import yaml
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from nox import paths
from nox.core.config import NoxConfig, load_config, migrations
from nox.paths import user_config_path

#: Where copies of `user.yaml` are kept before Nox changes it, and how many.
BACKUP_FOLDER = "config-backups"
KEPT_COPIES = 10

#: One read-merge-replace of `user.yaml` at a time in this process.
_WRITING = threading.Lock()

#: `<repo>/config/defaults.yaml` - from `nox.paths`, not from the working directory or this file's
#: depth, so a plugin worker, a test and an installed copy all find the file the core uses.
REPO_ROOT = paths.REPO_ROOT
DEFAULTS_PATH = paths.DEFAULTS_PATH

USER_CONFIG_HEADER = (
    "# Nox user configuration - layer 2 of 4 (Defaults -> User -> Profile -> Runtime).\n"
    "# Written by `nox onboard` and by the dashboard's Settings page (`config.set`).\n"
    "# Never edited by the Defaults layer; never contains secrets (those live in the OS keyring).\n"
    "# Your own comments and keys are kept when Nox writes this file.\n"
)


class UserConfigError(ValueError):
    """`user.yaml` exists but does not parse as YAML.

    Raised instead of writing: a syntax error in a hand-edited file must not cost the user the
    rest of the file, and it must not be silently "fixed" by overwriting it with a fresh document.
    """

    def __init__(self, message: str, *, cause: Exception | None = None) -> None:
        super().__init__(message)
        mark = getattr(cause, "problem_mark", None)
        #: The line the parser stopped at, counted from 1; None when it does not say.
        self.line: int | None = None if mark is None else mark.line + 1


def default_user_config_path(appdata: Path | str | None = None) -> Path:
    """`user.yaml` in `<appdata>/Nox` when `appdata` is given, else in `nox_home()`.

    The same default `nox.app.build_config` falls back to.
    """
    if appdata is None:
        return user_config_path()
    return Path(appdata) / "Nox" / "user.yaml"


def resolve_defaults_path() -> Path:
    """The Defaults layer the running core uses (`NOX_CONFIG_DEFAULTS` wins, as in `nox.app`)."""
    return Path(os.environ.get("NOX_CONFIG_DEFAULTS", DEFAULTS_PATH))


def resolve_user_config_path() -> Path:
    """Where `config.set` writes: `NOX_USER_CONFIG` if set, else `user.yaml` in `nox_home()`.

    Unlike `nox.app.build_config` this returns the path even when the file does not exist yet -
    the point of a writer is to create it.
    """
    return user_config_path()


def deep_merge(base: Mapping[str, Any], overlay: Mapping[str, Any]) -> dict[str, Any]:
    """Nested dicts merged recursively, the rest replaced (same rule as `nox.core.config`)."""
    merged: dict[str, Any] = dict(base)
    for key, value in overlay.items():
        current = merged.get(key)
        if isinstance(value, Mapping) and isinstance(current, Mapping):
            merged[key] = deep_merge(current, value)
        else:
            merged[key] = value
    return merged


def load_existing_user_layer(path: Path) -> dict[str, Any]:
    """Parse `user.yaml` with the same loader the core uses.

    An absent, empty or non-mapping file is an empty layer, never an error; a file that does not
    parse at all raises `UserConfigError`, so a caller about to write cannot merge its patch into
    a silently empty document and drop everything the user had in there.
    """
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        raise UserConfigError(f"{path} is not valid YAML: {exc}", cause=exc) from exc
    return data if isinstance(data, dict) else {}


def _round_trip_yaml() -> YAML:
    """The one round-trip parser/emitter configuration both halves of a write share."""
    editor = YAML(typ="rt")
    editor.preserve_quotes = True
    editor.allow_unicode = True
    editor.width = 4096  # never re-wrap a line the user wrote (or a long path/URL)
    return editor


def _load_round_trip(path: Path, editor: YAML) -> tuple[Any, str]:
    """`(document, header)` for a write.

    `document` is the existing mapping with its comments attached, or `None` when there is nothing
    to merge into (no file, an empty one, or a document that is not a mapping at all - the same
    cases `load_existing_user_layer` reports as an empty layer).

    `header` is the comment text to put in front of the document ruamel emits. A file that is
    *only* comments parses to nothing, so its lines would be lost on the dump; they are carried
    here instead, because a comment someone wrote is exactly what #22 is about.
    """
    if not path.is_file():
        return None, USER_CONFIG_HEADER
    text = path.read_text(encoding="utf-8")
    try:
        document = editor.load(text)
    except YAMLError as exc:
        raise UserConfigError(f"{path} is not valid YAML: {exc}", cause=exc) from exc
    if isinstance(document, MutableMapping):
        return document, ""
    comments_only = all(
        not line.strip() or line.lstrip().startswith("#") for line in text.splitlines()
    )
    return None, (text if comments_only and text.strip() else USER_CONFIG_HEADER)


def _merge_into(target: MutableMapping[str, Any], overlay: Mapping[str, Any]) -> None:
    """Deep-merge `overlay` *into* `target` in place - the round-trip twin of `deep_merge`.

    In place is the whole point: ruamel keeps a node's comments on the container it was loaded
    into, so assigning only the changed leaves leaves every comment, key order and quoting style
    of the rest of the document exactly as the user wrote it.
    """
    for key, value in overlay.items():
        current = target.get(key)
        if isinstance(value, Mapping) and isinstance(current, MutableMapping):
            _merge_into(current, value)
        else:
            target[key] = value


def keep_copy(path: Path, *, now: datetime | None = None) -> Path:
    """Copy `path` into `config-backups/` beside it, keeping the newest `KEPT_COPIES`."""
    folder = path.parent / BACKUP_FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%S%fZ")
    copy = folder / f"{path.stem}-{stamp}{path.suffix}"
    counter = 1
    while copy.exists():
        copy = folder / f"{path.stem}-{stamp}-{counter}{path.suffix}"
        counter += 1
    shutil.copy2(path, copy)  # keeps the file mode: owner-only stays owner-only
    ours = re.compile(rf"{re.escape(path.stem)}-\d{{8}}T\d{{12}}Z(-\d+)?{re.escape(path.suffix)}")
    copies = sorted((f for f in folder.iterdir() if ours.fullmatch(f.name)), reverse=True)
    for old in copies[KEPT_COPIES:]:
        old.unlink()
    return copy


def _replace_file(path: Path, text: str) -> None:
    """Write `text` to `path` in one step, so an interrupted write cannot leave half a file."""
    target = path.resolve() if path.is_symlink() else path
    handle, name = tempfile.mkstemp(dir=target.parent, prefix=f"{target.name}.tmp-")
    os.close(handle)
    temporary = Path(name)
    try:
        temporary.write_text(text, encoding="utf-8")
        if target.exists():
            shutil.copymode(target, temporary)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def write_user_config(path: Path, patch: Mapping[str, Any]) -> dict[str, Any]:
    """Deep-merge `patch` into whatever `user.yaml` already has and write it back.

    Comments, key order, quoting and keys Nox does not know survive (#22); an absent or empty file
    is created with the header above. Before an existing file is changed, a copy of it is kept in
    `config-backups/` (the newest `KEPT_COPIES`); if that copy cannot be made, nothing is written.
    A file of an older configuration version is migrated on the way. Never touches
    `config/defaults.yaml`. Returns the merged document written.

    Raises `UserConfigError` - leaving the file untouched - when it does not parse as YAML.
    """
    with _WRITING:
        return _write_merged(path, patch)


def _write_merged(path: Path, patch: Mapping[str, Any]) -> dict[str, Any]:
    editor = _round_trip_yaml()
    document, header = _load_round_trip(path, editor)
    if document is None:
        # Nothing to merge into: the header (this module's, or the comment-only file's own text)
        # is written verbatim in front of a fresh block mapping. From the next write on it is the
        # document's leading comment and ruamel carries it along by itself.
        document = editor.map()
    version = document.get(migrations.VERSION_KEY, 1)
    if isinstance(version, int) and 1 <= version < migrations.CONFIG_SCHEMA_VERSION:
        migrations.migrate_layer(document)
    _merge_into(document, patch)
    if header and not header.endswith("\n"):
        header += "\n"

    buffer = io.StringIO()
    editor.dump(document, buffer)
    text = header + buffer.getvalue()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        if path.read_text(encoding="utf-8") == text:
            return cast(dict[str, Any], document)
        keep_copy(path)
    _replace_file(path, text)
    return cast(dict[str, Any], document)


def load_merged_config(profile_id: str | None = None) -> NoxConfig:
    """Load Defaults + User (+ profile) exactly as the core does, from the environment alone.

    For processes that do not get a `NoxConfig` handed to them - notably a plugin worker, which
    only receives its own manifest block - and for validating a candidate `user.yaml` before
    writing it.
    """
    user_path = resolve_user_config_path()
    user = user_path if user_path.is_file() else None
    return load_config(resolve_defaults_path(), user, profile_id)
