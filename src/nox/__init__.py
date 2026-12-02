"""Nox - persistent, local-first personal digital companion.

Package layout (see the Architecture section in README.md):
core, security, ipc, ai, voice, memory, pet, supervisor, shell, worker, plugins.
"""

#: The one place Nox's version is written: pyproject.toml, the Windows installer, the node bundle
#: and the release workflow all read it from here. `X.Y.Z.devN` on develop, `X.Y.ZrcN` for a
#: release candidate, `X.Y.Z` for a release (docs/RELEASES.md, "Release train"). Change it with
#: `python scripts/release_train.py set <version>`.
__version__ = "0.6.0.dev0"
