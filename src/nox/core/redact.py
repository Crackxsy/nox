"""What may not be written down or shown: secret values, and (for logs) personal data.

Two uses with different needs, so two functions:

- `mask_secrets` is for a confirmation prompt. The person has to see everything that decides what
  a call does, so only opaque secret values are hidden. No pattern replaces anything but a run of
  token characters (`_CHARS`): shell syntax (`$ ( ) ; | & < > { } * ? ! # % ^ backslash, backticks,
  quotes, spaces, line breaks) never belongs to a mask, so nothing that runs can hide behind one.
  A secret with such a character in it is shown in part rather than hidden too much.
- `mask_personal` is for logs and adds e-mail addresses, IBANs, the user name in paths and long
  opaque strings; there hiding too much is harmless, so headers and URL passwords go as a whole.
"""

from __future__ import annotations

import re

HIDDEN = "[hidden]"

#: Names that announce a secret, as a header, a URL parameter, a variable or a long option.
_NAMES = (
    r"(?:access|refresh|auth|client|session|id|api|private|secret)?[_\-]?"
    r"(?:token|secret|password|passwd|pwd|api[_\-]?key|key|credential|jwt|pin|cookie|signature)"
)
#: The only characters a mask may replace (plus trailing `=` padding).
_CHARS = r"[A-Za-z0-9._~+/\-]"
#: One secret value. It may not start like a path or an option, so `--token /etc/x` stays visible.
_VALUE = rf"(?![./~\-]){_CHARS}{{4,}}={{0,2}}"
#: Blanks between a name and its value. Never a line break: the next line is its own command.
_GAP = r"[ \t]"

_ASSIGNED = re.compile(
    rf"(?i)(?<![A-Za-z0-9])((?:x[_\-])?(?!key\b){_NAMES}[\"']?{_GAP}*[=:]{_GAP}*[\"']?)({_VALUE})"
)
_OPTION = re.compile(rf"(?i)((?<![\w\-])--{_NAMES}{_GAP}+[\"']?)({_VALUE})")
_SCHEME = re.compile(
    rf"(?i)\b((?:bearer|basic){_GAP}+)((?={_CHARS}*\d)(?![./~\-]){_CHARS}{{6,}}={{0,2}})"
)
#: `Authorization: token abc123`, `Cookie: name=...` - the value that follows; a name stays.
_HEADER = re.compile(
    rf"(?i)\b((?:authorization|set-cookie|cookie){_GAP}*:{_GAP}*(?:token{_GAP}+)?"
    rf"(?:[A-Za-z0-9_.\-]+=)?)(?!(?:bearer|basic|token)\b)({_VALUE})"
)
_TWITCH = re.compile(r"(?i)\b(oauth:)([a-z0-9]{6,})")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]*")
_PREFIXED = re.compile(
    r"\b(?:sk-[A-Za-z0-9_\-]{12,}|gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[abprs]-[A-Za-z0-9\-]{10,}|AKIA[0-9A-Z]{16}|\d{6,}:[A-Za-z0-9_\-]{30,})"
)
_URL_PASSWORD = re.compile(
    rf"(?i)\b([a-z][a-z0-9+.\-]*://[A-Za-z0-9._~+\-]+:)({_CHARS}+={{0,2}})(?=@)"
)

#: Logs only: the whole header value or URL password, whatever it consists of.
_LOG_HEADER = re.compile(
    r"(?i)\b((?:authorization|set-cookie|cookie)\s*:\s*(?:token\s+)?)(?!bearer\b|basic\b|token\b|\[hidden\])([^\s\"'$`;|&<>()]{4,})"
)
_LOG_URL_PASSWORD = re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://[^/\s:@\"']+:)([^/\s@\"'$`]+)(?=@)")

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_HEX = re.compile(r"\b[0-9a-fA-F]{32,}\b")
#: base64/url-safe tokens: 32+ chars with a digit and a letter (not long words or plain paths).
_B64 = re.compile(
    r"(?<![A-Za-z0-9+/_-])(?=[A-Za-z0-9+/_-]*\d)(?=[A-Za-z0-9+/_-]*[A-Za-z])[A-Za-z0-9+/_-]{32,}={0,2}"
)
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){2,7}(?:[ ]?[A-Z0-9]{1,3})?\b")
_HOME = re.compile(
    r"(?i)((?:\b[A-Z]:[\\/]+Users[\\/]+)|(?<![\w.])/(?:home|Users)/)"
    r"((?:[^\\/:*?\"<>|\r\n]{1,64}(?=[\\/]))|[^\\/:*?\"<>|\s',;)\]]{1,64})"
)


def mask_secrets(text: str) -> str:
    """`text` with opaque secret values replaced by `[hidden]`."""
    text = _JWT.sub(HIDDEN, text)
    text = _PREFIXED.sub(HIDDEN, text)
    for pattern in (_TWITCH, _SCHEME, _HEADER, _URL_PASSWORD, _ASSIGNED, _OPTION):
        text = pattern.sub(lambda m: m.group(1) + HIDDEN, text)
    return text


def _is_iban(candidate: str) -> bool:
    compact = candidate.replace(" ", "")
    if not 15 <= len(compact) <= 34:
        return False
    digits = "".join(str(int(char, 36)) for char in compact[4:] + compact[:4])
    return int(digits) % 97 == 1


def mask_personal(text: str) -> str:
    """Everything `mask_secrets` hides, plus what identifies a person."""
    for pattern in (_LOG_HEADER, _LOG_URL_PASSWORD):
        text = pattern.sub(lambda m: m.group(1) + HIDDEN, text)
    text = mask_secrets(text)
    text = _EMAIL.sub("[email]", text)
    text = _IBAN.sub(lambda m: "[iban]" if _is_iban(m.group(0)) else m.group(0), text)
    text = _HOME.sub(lambda m: m.group(1) + "[user]", text)
    text = _HEX.sub("[hex]", text)
    return _B64.sub("[b64]", text)
