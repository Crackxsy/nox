"""Minimal YAML-frontmatter read/render for vault notes (Data Model Layer 3).

Deliberately independent from `nox.pm.vault_repo`'s note helpers (same shape, different owner
package) to avoid a cross-epic import; `nox.memory` and `nox.pm` may evolve their frontmatter
handling separately. Frontmatter is parsed with `yaml.safe_load`; the body is returned untouched.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

# Forgiving about spaces around the two `---` lines: a stray one must not hide `nox: ignore`.
_OPENING_RE = re.compile(r"\A\s*---(?!-)")
_BLOCK = r"\A\s*---[^\S\n]*\n(?P<fm>(?:[^\n]*\n)*?){indent}---[^\S\n]*(?:\n|\Z)(?P<body>(?s:.*))"
# A closing line at the margin wins; an indented one only counts when there is no other.
_FRONTMATTER_RES = (
    re.compile(_BLOCK.format(indent="")),
    re.compile(_BLOCK.format(indent=r"[^\S\n]*")),
)


class FrontmatterError(ValueError):
    """No frontmatter block, or the block is not a YAML mapping."""


@dataclass(frozen=True, slots=True)
class VaultNote:
    path: Path
    frontmatter: dict[str, Any]
    body: str
    raw_hash: str
    raw_text: str


def hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_note(path: Path, text: str | None = None) -> VaultNote:
    """Parse `path` (or `text` if given, to avoid a second read). No frontmatter -> empty dict, the
    whole file is the body (many vault notes, especially non-Nox ones, have none). A note that
    opens a block which cannot be read raises `FrontmatterError`."""
    raw = path.read_text(encoding="utf-8") if text is None else text
    content = raw.removeprefix("\ufeff")
    match = next((m for r in _FRONTMATTER_RES if (m := r.match(content))), None)
    if match is None:
        if _OPENING_RE.match(content):
            raise FrontmatterError(f"{path}: frontmatter block is not readable")
        return VaultNote(
            path=path, frontmatter={}, body=content, raw_hash=hash_text(raw), raw_text=raw
        )
    fm_text = match.group("fm")
    body = match.group("body")
    try:
        loaded = yaml.safe_load(fm_text)
    except (yaml.YAMLError, ValueError, RecursionError) as exc:  # ValueError: an impossible date
        raise FrontmatterError(f"{path}: frontmatter is not readable") from exc
    if loaded is None:
        loaded = {}
    if not isinstance(loaded, dict):
        raise FrontmatterError(f"{path}: frontmatter is not a mapping")
    return VaultNote(
        path=path, frontmatter=loaded, body=body, raw_hash=hash_text(raw), raw_text=raw
    )


def render_note(frontmatter: dict[str, Any], body: str) -> str:
    if not frontmatter:
        return body
    fm_text = yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=True).rstrip("\n")
    return f"---\n{fm_text}\n---\n{body}"


def is_ignored(note: VaultNote) -> bool:
    """`nox: { ignore: true }`."""
    nox = note.frontmatter.get("nox")
    return isinstance(nox, dict) and bool(nox.get("ignore", False))


def owner(note: VaultNote) -> str | None:
    value = note.frontmatter.get("owner")
    return str(value) if value else None
