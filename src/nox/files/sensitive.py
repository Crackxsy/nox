"""Whether a file looks like something to ask about before its text goes into a prompt.

A prompt may leave the machine when a cloud model is in use. The check reads the file name and the
text that would be returned; in doubt it says yes, because the cost is one question.
"""

from __future__ import annotations

import re
from pathlib import Path

from nox.core.redact import mask_for_prompt

__all__ = ["looks_sensitive"]

_NAME = re.compile(
    r"(?i)passw|kennw|secret|token|credential|zugangsdaten|private.?key|recovery|steuer|lohn"
    r"|gehalt|arzt|befund|diagnose|versicherung|kontoauszug|\biban\b|medical|salary|\btax"
)
_TEXT = re.compile(
    r"(?i)-----BEGIN [A-Z ]*PRIVATE KEY"
    r"|(?:passwor[dt]|passwd|kennwort|pwd|api[_\-]?key|secret|token)[\"']?[ \t]*[=:][ \t]*\S{4,}"
    r"|\b[A-Z]{2}[0-9]{2}(?: ?[0-9]{4}){3,}(?: ?[0-9]{1,4})?\b"
    r"|\b(?:ghp|gho|github_pat)_[A-Za-z0-9_]{16,}|\bAKIA[0-9A-Z]{16}\b"
)


def looks_sensitive(path: Path, head: bytes) -> bool:
    if _NAME.search(path.name):
        return True
    text = head.decode("utf-8", errors="replace")
    return _TEXT.search(text) is not None or mask_for_prompt(text) != text
