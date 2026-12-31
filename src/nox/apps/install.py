"""`install(core)`: register `app.open` and, while the web is allowed, `web.open` (Windows).

Returns `None`: nothing to shut down."""

from __future__ import annotations

import os
import sys
from typing import Protocol

from nox.apps.tools import AppCatalogue, register_open_tools, windows_start, windows_start_apps
from nox.core.config import NoxConfig
from nox.core.extension import ExtensionRuntime
from nox.tools.registry import ToolRegistry

__all__ = ["install"]


class CoreLike(Protocol):
    config: NoxConfig
    tool_registry: ToolRegistry


def install(core: CoreLike) -> ExtensionRuntime:
    if sys.platform == "win32":
        register_open_tools(
            core.tool_registry,
            AppCatalogue(windows_start_apps),
            start=windows_start,
            show=os.startfile if core.config.hands.web_enabled else None,
        )
    return None
