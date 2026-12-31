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
_KEYWORD = r"(?:passwor[dt]|passwd|kennwort|pwd|api[_\-]?key|secret|token)"
# No two neighbouring parts of a pattern may take the same character: two runs of blanks with an
# optional sign between them try every split, which on a long run costs time by its square.
_TEXT = re.compile(
    r"(?im)-----BEGIN [A-Z ]*PRIVATE KEY"
    rf"|{_KEYWORD}[\"']?[ \t]*[=:][ \t]*\S{{4,}}"
    # A table is read with a tab between its cells: the value in the next cell ...
    rf"|{_KEYWORD}[\"']?[ ]*(?::[ ]*)?\t[ \t]*\S{{4,}}"
    # ... or a whole column headed by the word, the values further down.
    rf"|(?:^|\t)[ ]*{_KEYWORD}[ ]*(?::[ ]*)?\t|\t[ ]*{_KEYWORD}[ ]*(?::[ ]*)?(?=\r?$)"
    r"|\b[A-Z]{2}[0-9]{2}(?: ?[0-9]{4}){3,}(?: ?[0-9]{1,4})?\b"
    r"|\b(?:ghp|gho|github_pat)_[A-Za-z0-9_]{16,}|\bAKIA[0-9A-Z]{16}\b"
)


def looks_sensitive(path: Path, head: bytes) -> bool:
    if _NAME.search(path.name):
        return True
    text = head.decode("utf-8", errors="replace")
    return _TEXT.search(text) is not None or mask_for_prompt(text) != text
