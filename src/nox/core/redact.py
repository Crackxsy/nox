"""What may not be written down or shown: secret values, and (for logs) personal data.

Two uses with opposite needs, so two separate sets of rules:

- `mask_for_prompt` is for a confirmation. The person has to see every program and destination, so
  in doubt it hides NOTHING. A name such as `password=` or `--key` says nothing about what follows
  in a command, so names alone never hide anything there. Hidden are only: tokens with the exact
  shape their issuer gives them, an opaque value in a quoted `Authorization`/`Cookie`/`x-api-key`
  header or a URL's secret parameter, and the password part of a URL (never its host).
- `mask_personal` is for logs. There hiding too much is harmless: it hides whatever a name calls
  secret (`mask_secrets`), whole headers, and e-mail addresses, IBANs, the user name in paths and
  long opaque strings.

Neither replaces anything but a run of token characters in `mask_for_prompt` and `mask_secrets`:
shell syntax, quotes, spaces and line breaks never belong to a mask.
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
#: User info ends before the first `/ ? #`: what follows one of those is path, and an `@` there
#: does not turn the host before it into a password.
_URL_PASSWORD = re.compile(
    r"(?i)\b([a-z][a-z0-9+.\-]*://[A-Za-z0-9._~+\-]+:)([A-Za-z0-9._~+\-]+={0,2})(?=@)"
)

# ---- confirmation only ---------------------------------------------------------------------------

#: A value a prompt may hide: letters and digits mixed, and nothing a host, path or file name
#: needs (no dot, slash, backslash or colon), followed by nothing that would continue one.
_OPAQUE_VALUE = (
    r"(?=[A-Za-z0-9_+\-]*[0-9])(?=[A-Za-z0-9_+\-]*[A-Za-z])(?!-)[A-Za-z0-9_+\-]{6,}={0,2}"
    r"(?![A-Za-z0-9_+\-=./\\:@])"
)
#: Matched only against what stands between one pair of quotes, from its first character on.
_SHOWN_HEADER = re.compile(
    r"(?i)\A((?:authorization|set-cookie|cookie|x-api-key)[ \t]*:[ \t]*"
    r"(?:(?:bearer|basic|token)[ \t]+)?(?:[A-Za-z0-9_\-]+=)?)"
    r"(?!(?:bearer|basic|token)\b)"
    rf"({_OPAQUE_VALUE})"
)
#: A quoted stretch, paired from left to right.
_QUOTED = re.compile(r"\"[^\"]*\"|'[^']*'")
#: A quote behind an escape character: which quotes pair up can no longer be told.
_ESCAPED_QUOTE = re.compile(r"[\\`^][\"']")
_SHOWN_QUERY = re.compile(
    r"(?i)(://[^\s\"'`<>|;&?#]*\?(?:[^\s\"'`<>|;#]*?&)?"
    r"(?:access_token|refresh_token|auth_token|token|api_key|apikey|client_secret|secret"
    rf"|password|signature)=)({_OPAQUE_VALUE})"
)
#: No `.` in the password and a host right after the `@`.
_SHOWN_URL_PASSWORD = re.compile(
    r"(?i)\b([a-z][a-z0-9+.\-]*://[A-Za-z0-9._~+\-]*:)([A-Za-z0-9_~+\-]+={0,2})(?=@[A-Za-z0-9\[])"
)
#: Tokens in exactly the shape their issuer makes them, standing on their own: never part of a
#: longer name, a path or a host (`sk-my-backups`, `eyJ-host.example`).
_SHOWN_TOKEN = re.compile(
    r"(?<![A-Za-z0-9_.\-/\\])(?:"
    r"sk-(?:ant-|proj-|svcacct-)?(?=[A-Za-z0-9_\-]*[0-9])(?=[A-Za-z0-9_\-]*[a-z])"
    r"(?=[A-Za-z0-9_\-]*[A-Z])[A-Za-z0-9_\-]{32,}"
    r"|gh[pousr]_[A-Za-z0-9]{36,}"
    r"|github_pat_[A-Za-z0-9_]{50,}"
    r"|xox[abprs]-[0-9]{6,}-[A-Za-z0-9\-]{10,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|[0-9]{8,10}:[A-Za-z0-9_\-]{35}"
    # A signed JWT: two JSON parts and a signature longer than any top-level domain.
    r"|eyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{40,}"
    r")(?![A-Za-z0-9_.\-/\\])"
)
_SHOWN_TWITCH = re.compile(r"\b(oauth:)([a-z0-9]{30})(?![A-Za-z0-9_.\-/\\])")

# ---- logs only -----------------------------------------------------------------------------------

#: The whole header value or URL password, whatever it consists of.
_LOG_HEADER = re.compile(
    r"(?i)\b((?:authorization|set-cookie|cookie)\s*:\s*(?:token\s+)?)(?!bearer\b|basic\b|token\b|\[hidden\])([^\s\"'$`;|&<>()]{4,})"
)
_LOG_URL_PASSWORD = re.compile(
    r"(?i)\b([a-z][a-z0-9+.\-]*://[^/?#\s:@\"']+:)([^/?#\s@\"'$`]+)(?=@)"
)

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


def _mask_quoted_headers(text: str) -> str:
    """Hide a header's value only when a quote opens right before the header's name and the value
    stands inside that same pair. Without quotes the word after `cookie:` is an argument of its
    own - a folder to delete, a host to send to - and stays visible."""
    if _ESCAPED_QUOTE.search(text):
        return text

    def quoted(match: re.Match[str]) -> str:
        whole = match.group(0)
        inner = _SHOWN_HEADER.sub(lambda m: m.group(1) + HIDDEN, whole[1:-1])
        return whole[0] + inner + whole[-1]

    return _QUOTED.sub(quoted, text)


def mask_for_prompt(text: str) -> str:
    """`text` as a confirmation shows it. In doubt nothing is hidden."""
    text = _mask_quoted_headers(_SHOWN_TOKEN.sub(HIDDEN, text))
    for pattern in (_SHOWN_TWITCH, _SHOWN_QUERY, _SHOWN_URL_PASSWORD):
        text = pattern.sub(lambda m: m.group(1) + HIDDEN, text)
    return text


def mask_secrets(text: str) -> str:
    """For logs: `text` with everything that looks or is named like a secret hidden."""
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
