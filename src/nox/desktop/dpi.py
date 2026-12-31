"""Per-monitor DPI awareness, set when a process that moves the pointer starts.

Without it Windows answers sizes and positions in scaled coordinates, and the first screen grab
(mss sets the awareness itself) would change them in the middle of a session: a move and the click
after it could mean different places.
"""

from __future__ import annotations

import ctypes
import os
from typing import Any

__all__ = ["DRY_RUN_ENV", "set_dpi_aware"]

#: Set by the test suite: the real process is left as it is.
DRY_RUN_ENV = "NOX_DPI_DRY_RUN"
_PER_MONITOR_AWARE = 2


def set_dpi_aware(windll: Any = None) -> bool:
    """Whether Windows was asked. `windll`: a stand-in for `ctypes.windll`."""
    if windll is None:
        if os.environ.get(DRY_RUN_ENV):
            return False
        windll = getattr(ctypes, "windll", None)  # Windows only
        if windll is None:
            return False
    try:
        # Answers "access denied" when it is set already, which is as good.
        windll.shcore.SetProcessDpiAwareness(_PER_MONITOR_AWARE)
    except (AttributeError, OSError):
        try:
            windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            return False
    return True
