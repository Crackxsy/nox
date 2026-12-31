"""What may not leave Nox while others are watching: the screening stage of the stream guard.

Deterministic and local: patterns and a list of names, no model, no network. `screen` answers with
the text as it may go out - with the private places replaced where they can be pointed at - or with
None: hold the whole text back. It never repairs what it cannot point at (spelled out, said in
number words, look-alike letters).

What is looked for: secret values (`nox.core.redact`, plus "the password is ..." when a value
follows), e-mail addresses (also spelled "at ... dot"), IBANs, phone numbers (also in words or
single digits, when they begin like one or are announced), IP and street addresses, user names in
paths, the account name inside paths, and full names from the person's own data. In a link only
what is really private counts: a secret parameter or a known key format, a mail address, a phone
number, an address, an IP address, a name. The rest of a link is what links look like.

What it cannot do, and must not be relied on for: a name nobody told Nox about, a first name or
nickname alone, private things in ordinary words ("I am at the doctor on Friday"), spelling
alphabets, something spelled out with no word announcing it, a number with neither a leading zero
nor a word announcing it, one dictated two digits at a time, numbers glued into one word, other
languages' number words, a secret without a shape or a word announcing it, a password that reads
like a remark about one, a key inside a link path of a service it does not know, and anything
already said before the rest of a split value arrived. Pictures and sounds are not looked at.
"""

from __future__ import annotations

import re
import time
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import unquote

from nox.core.logging import get_logger
from nox.core.redact import account_names, mask_personal, mask_secrets
from nox.voice.tts.normalize import strip_markup

log = get_logger(__name__)

__all__ = [
    "ON_AIR_PATH",
    "MAX_CHARS",
    "Screened",
    "StreamGuard",
    "as_read",
    "full_names",
    "names_in_facts",
    "screen",
]

#: Longer than anything said, captioned or written to a chat in one piece: held back unread.
#: What a plugin asks the core (`state.get`) before it relaxes: may others be watching?
ON_AIR_PATH = "stream.on_air"
MAX_CHARS = 8000
#: How much of what went out last is read together with the next piece, and for how long.
TAIL_CHARS = 200
TAIL_S = 30.0
#: Both halves of a number cut in two have at least this many digits; scores and countdowns,
#: which replace each other, have fewer.
_HALF_A_NUMBER = 3
_MAX_LINKS = 1000


@dataclass(frozen=True, slots=True)
class Screened:
    """`text` is what may go out, None: nothing of it. `kinds` names what was found (never the
    values); empty: nothing, and `text` is the text as it came in."""

    text: str | None
    kinds: tuple[str, ...] = ()


# -- views of a text -------------------------------------------------------------------------------

#: Hangul fillers: letters by their category, blank on screen, so they can sit inside a word.
_BLANK_LETTERS = frozenset({0x115F, 0x1160, 0x3164, 0xFFA0})
#: Cyrillic and Greek letters that look like a Latin one, as code points. For detection only.
_LOOKALIKES = str.maketrans(
    "\u0430\u0435\u043e\u0440\u0441\u0443\u0445\u0456\u0458\u0455\u043a\u043c\u043d\u0442\u0432"
    "\u03bf\u03bd\u03b9\u03ba\u03b1\u03b5\u03c1\u03c4"
    "\u0410\u0412\u0415\u041a\u041c\u041d\u041e\u0420\u0421\u0422\u0425",
    "aeopcyxijskmhtbovikaeptABEKMHOPCTX",
)


def _normalise(text: str) -> str:
    """Compatibility forms plain (full-width, ligatures), invisible characters gone."""
    out: list[str] = []
    for char in unicodedata.normalize("NFKC", text):
        code = ord(char)
        category = unicodedata.category(char)
        if category in ("Cf", "Co") or 0xFE00 <= code <= 0xFE0F or 0xE0100 <= code <= 0xE01EF:
            continue
        if code in _BLANK_LETTERS:
            continue
        out.append(" " if category == "Cc" and char != "\n" else char)
    return "".join(out)


def _fold(text: str) -> str:
    """Without accents and with look-alike letters turned Latin."""
    decomposed = unicodedata.normalize("NFKD", text)
    unmarked = "".join(c for c in decomposed if not unicodedata.category(c).startswith("M"))
    return unmarked.translate(_LOOKALIKES)


# -- places that can be pointed at -----------------------------------------------------------------

#: `mask_personal`'s placeholders, and what each one found.
_PLACEHOLDERS = {
    "[hidden]": "secret",
    "[hex]": "secret",
    "[b64]": "secret",
    "[email]": "email",
    "[iban]": "iban",
    "[phone]": "phone",
    "[ip]": "ip",
    "[address]": "address",
    "[user]": "path",
}

#: "the password is X", "Passwort: X". Only `value` is private.
_SPOKEN_SECRET = re.compile(
    r"(?:passwor[td]|kennwort|passphrase|passcode|zugangscode|sicherheitscode|sicherungscode"
    r"|wiederherstellungscode|recovery[ \-]?codes?|stream[ \-]?(?:key|schlüssel)"
    r"|(?<![^\W_])(?:pin|tan|token|secret|api[ \-]?key)(?![^\W_]))"
    r"[^.!?\n]{0,40}?"
    r"(?:(?<![^\W_])(?:ist|is|lautet|heißt|heisst)(?![^\W_])[ \t]{0,3}[=:]?|[=:])"
    r"[ \t]{0,3}[\"'\u201e\u00bb]?"
    r"(?:(?:jetzt|gerade|übrigens|einfach|nun|leider|wirklich|eigentlich|heute|natürlich"
    r"|now|actually|just|unfortunately|really)[ \t]{1,3}){0,2}"
    r"(?P<value>[^\s,;!?\"'\u201c\u00ab]{2,64})",
    re.IGNORECASE,
)
#: What follows such a word in an ordinary sentence ("the password is wrong").
_NO_SECRET = frozenset(
    "falsch richtig korrekt sicher unsicher zu nicht abgelaufen geändert neu alt kurz lang dein "
    "deine der die das den ein eine einen kein keine gesperrt gespeichert leer da weg gut okay ok "
    "sehr schon noch auch immer nur so wie was bei im in an auf von mit für und oder ungültig "
    "gültig vergessen zurückgesetzt wrong right incorrect correct secure safe not expired too "
    "short long the a your my saved changed set required missing empty still very also only same "
    "invalid valid reset forgotten geheim leider wirklich privat unbekannt bekannt egal schwer "
    "leicht stark schwach secret private unknown important strong weak hidden needed".split()
)
#: Endings of words that say something about a password rather than being one, in lower case.
_DESCRIBES = re.compile(r"(?:ig|lich|isch|bar|los|sam|haft|iert)$|^ge[a-zäöü]{2,}(?:t|en)$")
_COUNTS = re.compile(
    r"[ \t]{0,3}(?:zeichen|stellen|stellig|buchstaben|ziffern|characters|digits|letters)",
    re.IGNORECASE,
)

_AT = (
    r"(?:[(\[{][ \t]?(?:at|ät)[ \t]?[)\]}]"
    r"|(?<![^\W_])(?:at|ät|klammeraffe|at-zeichen)(?![^\W_]))"
)
_DOT = (
    r"(?:\.|[ \t]{0,3}[(\[{]?[ \t]?(?<![^\W_])(?:punkt|dot)(?![^\W_])[ \t]?[)\]}]?[ \t]{0,3}"
    r"|[ \t]{0,3}[(\[{]\.[)\]}][ \t]{0,3})"
)
#: "name at host dot de", "name (at) host.org". Starts only at the start of its own run.
_SPOKEN_EMAIL = re.compile(
    r"(?P<value>(?<![\w.+\-])[\w.+\-]{1,64}(?:[ \t]{1,3}(?:punkt|dot)[ \t]{1,3}[\w\-]{1,32}){0,3}"
    rf"[ \t]{{0,3}}{_AT}[ \t]{{0,3}}[\w\-]{{1,63}}(?:{_DOT}[\w\-]{{1,63}}){{0,3}}?{_DOT}"
    r"(?:de|com|net|org|ch|io|eu|gg|tv|me|info|at|uk)(?![^\W_]))",
    re.IGNORECASE,
)
#: A post code behind a comma with its town, or behind "PLZ".
_TOWN = (
    r"(?!(?:Punkte|Euro|Abonnenten|Follower|Zuschauer|Subs|Bits|Funken|Stunden|Minuten|Sekunden"
    r"|Jahre|Leute|Meter)\b)[A-ZÄÖÜ][^\W\d_]{1,40}"
)
_POST_CODE = re.compile(rf",[ \t]{{0,3}}(?P<value>\d{{5}}(?![^\W_])[ \t]{{1,3}}{_TOWN})")
_PLZ = re.compile(
    rf"(?<![^\W_])(?i:PLZ)(?![^\W_])[ :]{{0,3}}(?P<value>\d{{5}}(?![^\W_])(?:[ \t]{{1,3}}{_TOWN})?)"
)
#: A street named after "I live in ...", with or without a house number. Endings that ordinary
#: words share ("sharing", "unterwegs") count only in a capitalised word.
_LIVES_IN = re.compile(
    r"(?<![^\W_])(?:wohne|wohnst|wohnt|wohnen|adresse|anschrift|live|lives|living|address)"
    r"(?![^\W_])[^.!?\n]{0,40}?"
    r"(?P<value>(?<![^\W_])(?:[^\W\d_]{2,30}(?:straße|strasse|str\.|gasse|allee|chaussee)"
    r"|(?-i:[A-ZÄÖÜ])[^\W\d_]{2,30}(?:weg|platz|ring|damm|ufer)"
    r"|(?-i:[A-ZÄÖÜ])[^\W\d_]{2,30}er[ \t](?:Straße|Strasse|Str\.|Allee|Gasse|Platz|Ring"
    r"|Chaussee|Weg|Damm))(?![^\W_]))",
    re.IGNORECASE,
)
#: A user folder: behind a separator, or with another one behind the name (so "home/away" is none).
_USER_FOLDER = re.compile(
    r"(?:(?<=[\\/])(?:users|benutzer|home)[\\/]{1,4}"
    r"|(?<![^\W_])(?:users|benutzer)[\\/]{1,4}(?=[^\\/\s]{1,64}[\\/]))"
    r"(?P<value>(?!(?:public|default|shared)(?![^\W_]))[^\\/\s\"':*?<>|\[\u2022]{1,64})",
    re.IGNORECASE,
)
#: Twitch's own stream key.
_STREAM_KEY = re.compile(r"(?<![A-Za-z0-9])(?P<value>live_\d{4,20}_[A-Za-z0-9]{20,64})")
#: Where an address names a place in a game and not where someone lives.
_IN_GAME = re.compile(r"(?<![^\W_])(?:spiel|game|ingame|minecraft)(?![^\W_])", re.IGNORECASE)
_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("secret", _STREAM_KEY),
    ("email", _SPOKEN_EMAIL),
    ("address", _POST_CODE),
    ("address", _PLZ),
    ("address", _LIVES_IN),
    ("path", _USER_FOLDER),
)
#: Anything that reads like a path on a disk or share.
_PATH = re.compile(
    r"(?:(?<![^\W_])[A-Za-z]:[\\/]|\\\\[\w.\-]{1,63}\\|(?<![\w/.:\\])~?/(?=[\w.\-]{1,64}/))"
    r"(?:[^\\/:*?\"<>|\r\n]{0,64}[\\/]){0,24}[^\\/:*?\"<>|\s]{0,128}"
)

# -- links -----------------------------------------------------------------------------------------

_URL = re.compile(
    r"(?<![\w@.\-])(?:(?:https?|wss?|rtmps?|file)://"
    r"|(?:[a-z0-9\-]{1,63}\.){1,4}(?:com|tv|de|org|net|io|gg|be|ly|me|app|dev|co)(?=/))"
    r"[^\s<>\"'`\u2022]{0,2000}+",
    re.IGNORECASE,
)
_SECRET_IN_URL = re.compile(
    r"[?&#;][\w\-.]{0,40}?"
    r"(?:token|secret|passw(?:or)?d|pwd|auth|signature|sig|api[_\-]?key|(?<![a-z])key)="
    r"[^&#\s]{8,}"
    r"|discord(?:app)?\.com/api/webhooks/\d{1,24}/[\w\-]{20,}"
    r"|streamlabs\.com/(?:alert-box|widgets?)/(?:[\w\-]{1,40}/){0,4}[0-9a-f]{16,}"
    r"|streamelements\.com/overlay/[0-9a-f]{24}/[\w\-]{20,}",
    re.IGNORECASE,
)
_EMAIL_IN_URL = re.compile(r"(?<![\w.+\-])[\w.+\-]{1,64}@(?:[\w\-]{1,63}\.){1,4}[A-Za-z]{2,}")
_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
_IP_IN_URL = re.compile(rf"(?<![\w.])(?!127\.|0\.0\.0\.0)(?:{_OCTET}\.){{3}}{_OCTET}(?![\w.])")
_PHONE_LINK = re.compile(r"(?:wa\.me/\+?|(?<![a-z])tel:\+?)\d{7,}", re.IGNORECASE)
_QUERY_KINDS = (("[phone]", "phone"), ("[address]", "address"), ("[iban]", "iban"))


def _link_kinds(url: str, names: tuple[str, ...]) -> list[str]:
    """What is private in one link."""
    plain = url
    for _ in range(4):
        decoded = unquote(plain)
        if decoded == plain:
            break
        plain = decoded
    kinds = []
    if mask_secrets(plain) != plain or _SECRET_IN_URL.search(plain) or _STREAM_KEY.search(plain):
        kinds.append("secret")
    for kind, pattern in (
        ("email", _EMAIL_IN_URL),
        ("ip", _IP_IN_URL),
        ("phone", _PHONE_LINK),
        ("path", _USER_FOLDER),
    ):
        if pattern.search(plain):
            kinds.append(kind)
    for view in (plain, plain.replace("+", " ")):
        parts = re.split(r"[?#]", view, maxsplit=1)
        query = parts[1].replace("&", " & ").replace("=", " = ") if len(parts) > 1 else ""
        masked = mask_personal(query, account=False)
        kinds += [kind for mark, kind in _QUERY_KINDS if masked.count(mark) > query.count(mark)]
        if _has_name(view, names):
            kinds.append("name")
    if plain.lower().startswith("file:"):
        accounts = account_names(plain)
        if accounts and _account_pattern(accounts).search(plain):
            kinds.append("path")
    return list(dict.fromkeys(kinds))


def _park_links(text: str, names: tuple[str, ...], mark: str) -> tuple[str, list[str], list[str]]:
    """`text` with each link set aside (a private-use sign stands for it) or, if it carries
    something private, replaced by `mark`; the links set aside, and what was found."""
    links: list[str] = []
    kinds: list[str] = []

    def _park(match: re.Match[str]) -> str:
        whole = match.group(0)
        url = whole.rstrip(".,;:!?)]}")
        rest = whole[len(url) :]
        found = _link_kinds(url, names)
        if found:
            kinds.extend(found)
            return mark + rest
        if len(links) >= _MAX_LINKS:
            return whole
        links.append(url)
        return chr(0xE000 + len(links) - 1) + rest

    return _URL.sub(_park, text), links, kinds


@lru_cache(maxsize=32)
def _account_pattern(names: tuple[str, ...]) -> re.Pattern[str]:
    either = "|".join(re.escape(name) for name in names)
    return re.compile(rf"(?<![^\W_])(?:{either})(?![^\W_])", re.IGNORECASE)


def _is_value(value: str) -> bool:
    # A link set aside stands as one private-use sign.
    return any(char.isalnum() or "\ue000" <= char <= "\uf8ff" for char in value)


def _says_a_value(value: str, after: str) -> bool:
    """Whether the word behind "the password is" is the password and not a remark about it."""
    word = value.rstrip(".:")
    folded = word.casefold()
    if folded in _DIGIT_WORDS or folded in _TWO_DIGITS:
        return True
    if folded in _NO_SECRET or (word.islower() and _DESCRIBES.search(folded)):
        return False
    return not (word.isdigit() and _COUNTS.match(after))


def _announced_secret(text: str, mark: str) -> int | None:
    """Where an announced secret begins, or None."""
    for match in _SPOKEN_SECRET.finditer(text):
        value = match.group("value")
        after = text[match.end("value") : match.end("value") + 20]
        if value != mark and _is_value(value) and _says_a_value(value, after):
            return match.start("value")
    return None


def _replace(text: str, names: tuple[str, ...], mark: str) -> tuple[str, list[str]]:
    """`text` with every private place that can be pointed at replaced by `mark`."""
    kinds: list[str] = []
    masked = mask_personal(text, account=False)
    if masked != text:
        for placeholder, kind in _PLACEHOLDERS.items():
            if masked.count(placeholder) > text.count(placeholder):
                kinds.append(kind)
                masked = masked.replace(placeholder, mark)
    text = masked
    accounts = account_names(text)
    if accounts:

        def _in_path(match: re.Match[str]) -> str:
            path, count = _account_pattern(accounts).subn(mark, match.group(0))
            if count:
                kinds.append("path")
            return path

        text = _PATH.sub(_in_path, text)
    start = _announced_secret(text, mark)
    if start is not None:
        # A passphrase has spaces and a PIN is said digit by digit: nothing behind it stays.
        text = text[:start] + mark
        kinds.append("secret")
    for kind, pattern in _RULES:

        def _hide(match: re.Match[str], kind: str = kind) -> str:
            value = match.group("value")
            if value == mark or not _is_value(value):
                return match.group(0)
            start = match.start("value") - match.start()
            if match.re is _LIVES_IN and _IN_GAME.search(match.group(0)[:start]):
                return match.group(0)
            kinds.append(kind)
            end = start + len(value.rstrip(".:"))
            return match.group(0)[:start] + mark + match.group(0)[end:]

        text = pattern.sub(_hide, text)
    if names:
        squeezed = _squeeze(text)
        for name in names:
            if not _may_contain(squeezed, name):
                continue
            own = _name_pattern(name)
            if own is not None:
                text, count = own.subn(mark, text)
                if count:
                    kinds.append("name")
    return text, kinds


# -- full names ------------------------------------------------------------------------------------

_WORD = re.compile(r"[^\W_]+")
_UMLAUTS = {"ä": "(?:ä|ae|a)", "ö": "(?:ö|oe|o)", "ü": "(?:ü|ue|u)"}
#: Between the letters of a word (spelled out) and between the words of a name.
_IN_WORD = r"[\s.\-_*\u00b7]{0,3}?"
_BETWEEN_WORDS = r"[\s.,;:\-_*\u00b7|/+]{0,4}?"


def _squeeze(text: str) -> tuple[str, str]:
    """Letters and digits only, lower case and without accents: once as written and once with
    "ae", "oe", "ue" as one letter. A cheap test before a name's own pattern runs."""
    plain = "".join(c for c in _fold(text).casefold() if c.isalnum())
    return plain, plain.replace("ae", "a").replace("oe", "o").replace("ue", "u")


def _may_contain(squeezed: tuple[str, str], name: str) -> bool:
    words = [_squeeze(word) for word in _WORD.findall(name)]
    return any(all(word[form] in squeezed[form] for word in words) for form in (0, 1))


def _has_name(text: str, names: tuple[str, ...]) -> bool:
    if not names:
        return False
    squeezed = _squeeze(text)
    for name in names:
        if _may_contain(squeezed, name):
            own = _name_pattern(name)
            if own is not None and own.search(text):
                return True
    return False


def _letter(char: str) -> str:
    if char in _UMLAUTS:
        return _UMLAUTS[char]
    if char == "ß":
        return "(?:ß|ss)"
    base = _fold(char)
    return f"(?:{re.escape(char)}|{re.escape(base)})" if base and base != char else re.escape(char)


@lru_cache(maxsize=256)
def _name_pattern(name: str) -> re.Pattern[str] | None:
    words = [
        _IN_WORD.join(_letter(c) for c in word.lower())
        for word in _WORD.findall(unicodedata.normalize("NFKC", name))
    ]
    if not words:
        return None
    orders = [words]
    if len(words) > 1:
        orders.append([words[-1], *words[:-1]])  # "Family, Given"
    either = "|".join(_BETWEEN_WORDS.join(order) for order in orders)
    return re.compile(rf"(?<![^\W_])(?:{either})(?:['\u2019]?s)?(?![^\W_])", re.IGNORECASE)


def full_names(entries: Iterable[str]) -> tuple[str, ...]:
    """The entries that are a full name (two words or more): a first name or a nickname alone is
    what viewers call a person, not something to hide."""
    found = (" ".join(entry.split()) for entry in entries)
    return tuple(dict.fromkeys(name for name in found if len(_WORD.findall(name)) >= 2))


#: A word that announces a person, then two or three capitalised words.
_ANNOUNCED_NAME = re.compile(
    r"(?<![^\W_])(?i:heißt|heisst|name ist|name is|namens|named|called|freund|freundin|bruder"
    r"|schwester|vater|mutter|sohn|tochter|partner|partnerin|mann|frau|kollege|kollegin|chef"
    r"|chefin|lehrer|lehrerin|nachbar|nachbarin|friend|brother|sister|father|mother|wife|husband"
    r"|boss|colleague|teacher|neighbour|neighbor)(?![^\W_])[,:]?[ \t]{1,3}"
    r"(?P<name>[A-ZÄÖÜ][a-zäöüßéèáàç'\-]{1,30}"
    r"(?:[ \t](?:(?:von|van|de)[ \t])?[A-ZÄÖÜ][a-zäöüßéèáàç'\-]{1,30}){1,2})"
)


def names_in_facts(facts: Iterable[str]) -> tuple[str, ...]:
    """Full names in what Nox has stored about the person, where a word announces them."""
    found = (
        match.group("name")
        for fact in facts
        for match in _ANNOUNCED_NAME.finditer(fact[:MAX_CHARS])
    )
    return full_names(found)


# -- what can only be held back --------------------------------------------------------------------

_DIGIT_WORDS = {
    "null": "0", "zero": "0", "oh": "0", "eins": "1", "ein": "1", "eine": "1", "one": "1",
    "zwei": "2", "zwo": "2", "two": "2", "drei": "3", "three": "3", "vier": "4", "four": "4",
    "fünf": "5", "fuenf": "5", "funf": "5", "five": "5", "sechs": "6", "six": "6",
    "sieben": "7", "seven": "7", "acht": "8", "eight": "8", "neun": "9", "nine": "9",
}  # fmt: skip
_UNITS = tuple(_DIGIT_WORDS)
_TENS = (
    "zwanzig", "dreissig", "vierzig", "fünfzig", "funfzig", "sechzig", "siebzig", "achtzig",
    "neunzig",
)  # fmt: skip
_TWO_DIGITS = frozenset(
    [
        *"zehn elf zwölf zwolf dreizehn vierzehn fünfzehn funfzehn sechzehn siebzehn achtzehn "
        "neunzehn ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen "
        "twenty thirty forty fifty sixty seventy eighty ninety".split(),
        *_TENS,
        *(f"{unit}und{ten}" for unit in _UNITS for ten in _TENS),
    ]
)
_FILLERS = frozenset({"und", "and", "dann", "then"})
_TOKEN = re.compile(r"\d+|[^\W\d_]+")
_NUMBER_GAP = re.compile(r"[\s.,;:\-_/|*+()]{0,6}")
_DATE = re.compile(r"(?<!\d)\d{1,2}\.\d{1,2}\.(?:\d{4}|\d{2})(?!\d)")
_CHUNK = re.compile(r"[^\W_]+")
_SPELL_GAP = re.compile(r"[\s.,;:\-_/|*]{1,4}")


#: Words after which a row of digits is a phone number even without a leading zero.
_PHONE_CUE = re.compile(
    r"nummer|telefon|handy|phone|number|whatsapp|erreichbar|(?<![^\W_])(?:ruf|call)(?![^\W_])",
    re.IGNORECASE,
)
#: Words after which single characters in a row spell something private.
_SPELL_CUE = re.compile(
    r"buchstabier|spell|(?<![^\W_])(?:code|pin|iban|konto)(?![^\W_])|passwor|kennwort|heißt|heisst"
    r"|name|adresse|address|nummer|number|mail|schlüssel|(?:api|stream)[ \-]?key|token",
    re.IGNORECASE,
)
#: "2 - 1", "04:59": a score or a time, not part of a number.
_SCORE = re.compile(
    r"(?<!\d)(?<![-\u2013:][ \t])\d{1,2}"
    r"(?:[ \t]{0,2}:[ \t]{0,2}|[ \t]{1,2}[-\u2013][ \t]{1,2})"
    r"\d{1,2}(?!\d|[ \t]{0,2}[-\u2013:][ \t]{0,2}\d)"
)


def _digits(token: str) -> int:
    if token.isdigit():
        return len(token)
    return 2 if token in _TWO_DIGITS else 1 if token in _DIGIT_WORDS else 0


def _digit_count(text: str) -> int:
    return sum(_digits(match.group(0).casefold()) for match in _TOKEN.finditer(text))


def _counting(run: list[str]) -> bool:
    """One, two, three, ... up or down."""
    written = [_DIGIT_WORDS.get(token, token) for token in run]
    if len(written) < 4 or not all(token.isdigit() for token in written):
        return False
    steps = {int(b) - int(a) for a, b in zip(written, written[1:], strict=False)}
    return steps in ({1}, {-1})


def _is_number(run: list[str], span: str, *, announced: bool) -> bool:
    """Whether a run of number tokens reads like a phone number: it begins like one (a zero, then
    another digit) or a word announced it."""
    digits = sum(_digits(t) for t in run)
    spelled = sum(not t.isdigit() or len(t) == 1 for t in run)
    written = "".join(t if t.isdigit() else _DIGIT_WORDS.get(t, "x") for t in run[:4])
    leading = re.match(r"0{1,2}[1-9x]", written) is not None
    if not (leading or announced) or _counting(run):
        return False
    if digits >= 7 and spelled >= 4:
        return True
    # "0171.234.56.78": groups behind a leading zero. A date or a time of day is neither.
    return leading and digits >= 9 and len(run) >= 3 and ":" not in span and not _DATE.search(span)


def _spoken_number(text: str) -> bool:
    text = _SCORE.sub(" \u2022 ", text)
    cue = _PHONE_CUE.search(text)
    run: list[str] = []
    start = end = 0
    plus = False
    previous = ""

    def _found() -> bool:
        announced = plus or (cue is not None and cue.start() < start)
        return bool(run) and _is_number(run, text[start:end], announced=announced)

    for match in _TOKEN.finditer(text):
        token = match.group(0).casefold()
        if run and not _NUMBER_GAP.fullmatch(text, end, match.start()):
            if _found():
                return True
            run = []
        if token.isdigit() or token in _DIGIT_WORDS or token in _TWO_DIGITS:
            if not run:
                start = match.start()
                plus = previous == "plus"
            run.append(token)
        elif not (run and token in _FILLERS):
            if _found():
                return True
            run = []
        previous = token
        end = match.end()
    return _found()


def _spelled_out(text: str) -> bool:
    """Eight or more single characters in a row behind a word that announces something."""
    if not _SPELL_CUE.search(text):
        return False
    count = end = 0
    for match in _CHUNK.finditer(text):
        single = len(match.group(0)) == 1
        if single and count and _SPELL_GAP.fullmatch(text, end, match.start()):
            count += 1
        else:
            count = 1 if single else 0
        if count >= 8:
            return True
        end = match.end()
    return False


def _hidden_ways(text: str) -> list[str]:
    kinds = []
    if _spoken_number(text):
        kinds.append("number")
    if _spelled_out(text):
        kinds.append("spelled")
    return kinds


# -- the screening ---------------------------------------------------------------------------------


def screen(text: str, *, names: Iterable[str] = (), mark: str = "[hidden]") -> Screened:
    """`text` as it may go out while others are watching. `names` are the full names to hide."""
    if len(text) > MAX_CHARS:
        return Screened(None, ("too_long",))
    known = tuple(names)
    plain, links, linked = _park_links(_normalise(text), known, mark)
    replaced, kinds = _replace(plain, known, mark)
    kinds = linked + kinds
    if kinds:
        # Read again with the places gone: anything left means they were not all pointed at.
        rest = replaced.replace(mark, " \u2022 ")
        left = _replace(rest, known, mark)[1] + _hidden_ways(rest)
        folded = _fold(rest)
        if folded != rest:
            left += _replace(folded, known, mark)[1] + _hidden_ways(folded)
        if left:
            return Screened(None, tuple(dict.fromkeys(kinds + left)))
        restored = replaced.translate({0xE000 + i: link for i, link in enumerate(links)})
        return Screened(restored, tuple(dict.fromkeys(kinds)))
    found = _hidden_ways(plain)
    folded = _fold(plain)
    if folded != plain:
        found += _replace(folded, known, mark)[1] + _hidden_ways(folded)
    if found:
        return Screened(None, tuple(dict.fromkeys(found)))
    return Screened(text)


def as_read(text: str, language: str = "de") -> str:
    """`text` without markup: the way the voice says it and a viewer reads it. Signs between the
    letters must not hide what they spell."""
    if len(text) > MAX_CHARS:
        return text  # held as too long anyway
    for _ in range(3):
        plain = strip_markup(text, language)
        if plain == text:
            break
        text = plain
    return text


class StreamGuard:
    """`screen` with memory: each piece is also read together with what just went out, so a value
    cut in two (a sentence each) is still seen when its second half arrives."""

    def __init__(
        self,
        names: Callable[[], Iterable[str]],
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._names = names
        self._clock = clock
        self._known: tuple[str, ...] = ()
        self._tail = ""
        self._last = ""
        self._at = 0.0

    def check_line(self, line: str, *, only: frozenset[str] | None = None) -> tuple[str, ...]:
        """For a line that goes out as it is or not at all: what keeps it back, read as written
        and without its markup."""
        plain = as_read(line)
        if plain != line:
            kinds = self.check(line, whole=True, keep=False, only=only).kinds
            if kinds:
                return kinds
        return self.check(plain, whole=True, only=only).kinds

    def check(
        self,
        text: str,
        *,
        mark: str = "[hidden]",
        whole: bool = False,
        keep: bool = True,
        only: frozenset[str] | None = None,
    ) -> Screened:
        """`screen`, with what went out before. `whole`: the text goes out as it is or not at all,
        so one with a find leaves the memory as it was. `keep=False` only asks. `only`: the kinds
        that count; a text with none of them goes out as it is."""
        try:
            self._known = tuple(self._names())
        except Exception as exc:  # noqa: BLE001 - the names last read still count
            log.warning("stream.guard_names_unreadable", error=type(exc).__name__)
        result = screen(text, names=self._known, mark=mark)
        if only is not None and only.isdisjoint(result.kinds):
            result = Screened(text)
        if result.text is None:
            return result
        now = self._clock()
        tail = self._tail if now - self._at < TAIL_S else ""
        # What actually goes out, a hidden place as a neutral sign. Read together with what went
        # out before even when something was found here: a find must not excuse the rest.
        out = result.text.replace(mark, " \u2022 ")
        if tail:
            joined = f"{tail} {out}"[-MAX_CHARS:]
            # A sentence end after a number may be only the splitter's.
            for view in (joined, re.sub(r"(?<=\d)[.!?](?=\s)", "", joined)):
                found = screen(view, names=self._known, mark=mark).kinds
                if min(_digit_count(self._last), _digit_count(out)) < _HALF_A_NUMBER:
                    # Scores and countdowns replace each other; together they are no number.
                    found = tuple(kind for kind in found if kind not in ("number", "phone"))
                if only is not None:
                    found = tuple(kind for kind in found if kind in only)
                if found:
                    return Screened(None, found)
        if not keep or (whole and result.kinds):
            return result
        tail = f"{tail} {out}".strip()
        if len(tail) > TAIL_CHARS:
            cut = tail[-TAIL_CHARS:]
            tail = cut[cut.find(" ") + 1 :]
        self._tail, self._last, self._at = tail, out, now
        return result
