"""What may not be written down or shown: secret values, and (for logs) personal data.

Two uses with opposite needs, so two separate sets of rules:

- `mask_for_prompt` is for a confirmation. The person has to see every program and destination, so
  in doubt it hides NOTHING. A name such as `password=`, `--key` or `Cookie:` says nothing about
  what follows in a command, and no rule about quotes holds for every shell, so no header value, URL
  part or named value is ever hidden in a command or free text. Hidden are only tokens with the
  exact shape their issuer gives them. (A structured field such as `headers.Authorization` is hidden
  by its name in `nox.security.display`.)
- `mask_personal` is for logs. There hiding too much is harmless: it hides whatever a name calls
  secret (`mask_secrets`), whole headers, and e-mail addresses, IBANs, phone numbers, IP addresses,
  street addresses, the account name wherever a path carries it, and long opaque strings. Times,
  dates, version numbers and loopback addresses stay: a log without them is no help.

Neither replaces anything but a run of token characters in `mask_for_prompt` and `mask_secrets`:
shell syntax, quotes, spaces and line breaks never belong to a mask.
"""

from __future__ import annotations

import ipaddress
import os
import re
from functools import lru_cache
from itertools import islice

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
# The log filter runs these on the event loop, over text of any length: each must stay linear.
#: Group 1 is what precedes `eyJ` in the same run of token characters. Matching from the start of
#: the run means a long run is read once, not once from every `eyJ` in it.
_JWT = re.compile(
    r"(?<![A-Za-z0-9_\-])((?:(?!\beyJ)[A-Za-z0-9_\-])*+)"
    r"\beyJ[A-Za-z0-9_\-]{5,}+\.[A-Za-z0-9_\-]{5,}+\.[A-Za-z0-9_\-]*+"
)
_PREFIXED = re.compile(
    r"\b(?:sk-[A-Za-z0-9_\-]{12,}|gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[abprs]-[A-Za-z0-9\-]{10,}|AKIA[0-9A-Z]{16}|\d{6,}:[A-Za-z0-9_\-]{30,})"
)
#: User info ends before the first `/ ? #`: what follows one of those is path, and an `@` there
#: does not turn the host before it into a password.
_URL_PASSWORD = re.compile(
    r"(?i)\b([a-z][a-z0-9+.\-]{0,63}://[A-Za-z0-9._~+\-]+:)([A-Za-z0-9._~+\-]+={0,2})(?=@)"
)

# ---- confirmation only ---------------------------------------------------------------------------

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
    r"(?i)\b([a-z][a-z0-9+.\-]{0,63}://[^/?#\s:@\"']+:)([^/?#\s@\"'$`]+)(?=@)"
)

#: Every run of local-part characters is matched whole, with or without an address behind it
#: (group 1): a long run without an `@` is then read once, not once from every position.
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]++(@(?:[A-Za-z0-9\-]*+\.)+[A-Za-z]{2,})?")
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

# Contact data. Each pattern starts only at the start of its own run and repeats a bounded number of
# times, so it stays linear.
#: With a country code: "+49 (0)30 1234567", "0049-171-1234567", "+1.555.010.0199".
_PHONE_COUNTRY = re.compile(
    r"(?<![\w+])(?:\+[1-9]\d{0,2}+(?:\.\d{2,4}+){2,4}"
    r"|(?:\+|(?<![.,\-/\\])00)[1-9]\d{0,14}+"
    r"(?:[ \t]?[\-/]?[ \t]?(?:\(\d{1,5}\)[ \t]?)?\d{1,14}+){0,8})(?!\w)"
)
#: With a trunk zero and no country code: "030 1234567", "(030) 1234567", "0171/123 45 67".
_PHONE_NATIONAL = re.compile(
    r"(?<![\w.,+\-/\\])(?<!\d:)(?:"
    r"(?:\(0[1-9]\d{1,4}+\)[ \t]?|0[1-9]\d{1,4}+(?:[ \t]?[\-/][ \t]?|[ \t]))"
    r"\d{3,12}+(?:[ \t\-]\d{2,8}+){0,4}"
    r"|0[1-9]\d{8,11}+"
    r")(?!\w|[.:]\d)"
)
_PHONE_GROUPED = re.compile(r"(?<![\w.\-/+])(?:\(\d{3}\)[ \t]?|\d{3}-)\d{3}-\d{4}(?![\w\-])")

_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
_IPV4 = re.compile(rf"(?<![\w.])(?:{_OCTET}\.){{3}}{_OCTET}(?!\w|\.\d)")
_IPV6 = re.compile(r"(?<![\w:.])(?:[0-9A-Fa-f]{0,4}+:){2,7}+[0-9A-Fa-f]{0,4}+(?![\w:]|\.\d)")
#: "version 1.2.3.4" is not an address.
_VERSION_BEFORE = re.compile(r"(?i)(?:version|release|build)[\"']?[ \t]*[=: \t][ \t]*[\"']?$")

#: A word or two, a house number and, if written, ", 12345 Town". `_street` decides.
_STREET = re.compile(
    r"(?<![\w\-])(?:(?P<lead>[A-ZÄÖÜ][\w\-]*+)[ \t]++)?(?P<name>[^\W\d_][\w\-]*+\.?+)"
    r"[ \t]++\d{1,4}+[a-z]?+(?!\w|[.:,]\d)"
    r"(?P<town>,[ \t]*+\d{5}[ \t]++[A-ZÄÖÜ][\w\-]*+)?+"
)
_STREET_EN = re.compile(
    r"(?<![\w.])\d{1,5}+[ \t]++(?:[A-Z][a-z]++[ \t]++){1,3}(?:Street|Road|Avenue|Lane|Boulevard)\b"
)
_ALWAYS_STREET = ("straße", "strasse", "str.")
#: Street words that are ordinary words too: alone they need a town name before them ("Berliner").
_OFTEN_STREET = ("gasse", "allee", "chaussee", "weg", "platz", "damm")
_STREET_SUFFIXES = (*_ALWAYS_STREET, *_OFTEN_STREET, "-ring", "-ufer")
_NO_STREET = frozenset(
    "umweg ausweg hinweg rückweg heimweg sackgasse speicherplatz arbeitsplatz sitzplatz "
    "steckplatz parkplatz startplatz".split()
)

#: Account names that say nothing about a person and are ordinary words in a log.
_GENERIC_ACCOUNTS = frozenset(
    "nox pi root user users admin administrator system default public owner home guest test "
    "runner ubuntu debian".split()
)


def mask_for_prompt(text: str) -> str:
    """`text` as a confirmation shows it. In doubt nothing is hidden."""
    text = _SHOWN_TOKEN.sub(HIDDEN, text)
    return _SHOWN_TWITCH.sub(lambda m: m.group(1) + HIDDEN, text)


def mask_secrets(text: str) -> str:
    """For logs: `text` with everything that looks or is named like a secret hidden."""
    text = _JWT.sub(lambda m: m.group(1) + HIDDEN, text)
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


def _phone(match: re.Match[str]) -> str:
    number = match.group(0)
    # A short run behind a plus is a change in rows, behind zeros a counter or a file mode.
    least = 8 if number.startswith("+") else 10 if number.startswith("00") else 9
    return "[phone]" if sum(char.isdigit() for char in number) >= least else number


def _ipv4(match: re.Match[str]) -> str:
    address = match.group(0)
    if address.startswith("127.") or address in ("0.0.0.0", "255.255.255.255"):  # noqa: S104
        return address
    before = match.string[max(0, match.start() - 16) : match.start()]
    return address if _VERSION_BEFORE.search(before) else "[ip]"


def _ipv6(match: re.Match[str]) -> str:
    candidate = match.group(0)
    # "::2" is a slice, "::1" this machine: one group says nothing about anybody.
    if sum(bool(group) for group in candidate.split(":")) < 2:
        return candidate
    try:
        ipaddress.IPv6Address(candidate)
    except ValueError:
        return candidate  # a time, a hardware address
    return "[ip]"


def _street(match: re.Match[str]) -> str:
    lead, name, town = match.group("lead", "name", "town")
    word = name.lower()
    named = bool(lead) and len(lead or "") >= 6 and (lead or "").endswith("er")
    if word in _ALWAYS_STREET or (word in _OFTEN_STREET and named):
        return "[address]"
    if (
        word not in _OFTEN_STREET
        and word not in _NO_STREET
        and word.endswith(_STREET_SUFFIXES)
        and (name[0].isupper() or word.endswith(_ALWAYS_STREET))
    ):
        return match.string[match.start() : match.start("name")] + "[address]"
    return "[address]" if town else match.group(0)


def _account_names(text: str) -> tuple[str, ...]:
    """Who runs Nox, as far as the environment says, and whose home folders `text` names."""
    found = [os.environ.get(variable, "") for variable in ("USERNAME", "USER", "LOGNAME")]
    for variable in ("USERPROFILE", "HOME"):
        found.append(re.split(r"[\\/]", os.environ.get(variable, "").rstrip("\\/"))[-1])
    found += [match.group(2) for match in islice(_HOME.finditer(text), 8)]
    names = {name.strip() for name in found}
    return tuple(
        sorted(
            (n for n in names if len(n) >= 3 and n.casefold() not in _GENERIC_ACCOUNTS),
            key=lambda n: (-len(n), n),
        )
    )


@lru_cache(maxsize=32)
def _name_pattern(names: tuple[str, ...]) -> re.Pattern[str]:
    either = "|".join(re.escape(name) for name in names)
    return re.compile(rf"(?i)(?<![^\W_])(?:{either})(?![^\W_])")


def account_names(text: str) -> tuple[str, ...]:
    """The account names a path in `text` may carry, longest first; generic ones left out."""
    return _account_names(text)


def mask_personal(text: str, *, contact: bool = True, account: bool = True) -> str:
    """Everything `mask_secrets` hides, plus what identifies a person.

    Without `contact`, phone numbers, IP and street addresses and the account name outside a home
    folder stay: for words the user is meant to read. Without `account`, the account name is only
    hidden in a home folder: the caller decides what else is a path."""
    for pattern in (_LOG_HEADER, _LOG_URL_PASSWORD):
        text = pattern.sub(lambda m: m.group(1) + HIDDEN, text)
    text = mask_secrets(text)
    if "@" in text:
        text = _EMAIL.sub(lambda m: "[email]" if m.group(1) else m.group(0), text)
    text = _IBAN.sub(lambda m: "[iban]" if _is_iban(m.group(0)) else m.group(0), text)
    names = _account_names(text) if contact and account else ()
    text = _HOME.sub(lambda m: m.group(1) + "[user]", text)
    if names:
        # In a path, or as the whole value. A sentence that greets the person stays as it is.
        pattern = _name_pattern(names)
        if "/" in text or "\\" in text:
            text = pattern.sub("[user]", text)
        elif pattern.fullmatch(text):
            text = "[user]"
    if contact:
        if ":" in text:
            text = _IPV6.sub(_ipv6, text)
        text = _IPV4.sub(_ipv4, text)
        for phone in (_PHONE_COUNTRY, _PHONE_NATIONAL, _PHONE_GROUPED):
            text = phone.sub(_phone, text)
        text = _STREET.sub(_street, text)
        text = _STREET_EN.sub("[address]", text)
    text = _HEX.sub("[hex]", text)
    return _B64.sub("[b64]", text)
