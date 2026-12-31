"""Text as it is said: numbers, dates, times, units and abbreviations written out for the voice.

A speech engine reads what it is given. "22.11.2026" becomes a string of digits or the wrong
words, "1.500 Euro" is read as one-point-five-hundred, "4 °C" loses its unit, and "z. B." is read
as two letters - and as a sentence end, with the pause and falling voice that come with it. This
module turns such text into plain words before it reaches the engine, in German (the default
language) and, for abbreviations and two symbols, in English.

**When in doubt, the text stays as it is.** A rewrite that is wrong is worse than none: the engine
reads digits its own way, but it cannot undo a wrong word. So only what is unambiguous is written
out:

* a number is left alone when it looks like part of something else - a telephone or account number
  (digit groups, a leading zero, "+49"), a code ("DE89", "#42", "A4"), a ratio or score ("16:9",
  "2:1"), a range ("5-10"), a version or address ("1.2.3"), "100%ig" - and so is a plain number of
  four or more digits without a thousands separator (it may be a year);
* a number followed by a full stop is an ordinal, a list marker or the end of a sentence, and which
  one is often not clear: it is only written out at the end of a line, or as an ordinal where the
  words around it make it certain ("am 4. komme", "im 21. Jahrhundert", "Der 3. Versuch" at the
  start of a sentence; "der 3." in the middle of one is left, its ending is unknown);
* a date without a year needs a word such as "am" or "bis" in front of it;
* a time needs "Uhr" or a word such as "um".

**A sentence end is never removed.** Wherever a full stop that is written out also ends a
sentence (the end of a line, or a typical sentence opener after it), it stays.

It is deterministic and local: a table of abbreviations, a few patterns and the rules for German
number words. No model, no network, no state. The text shown to the user and the words sent over
the wire are not touched: only what the engine is asked to say is normalised
(`nox.voice.pipeline`), and a request can opt out (`TtsRequest.normalize`).
"""

from __future__ import annotations

import re

from nox.voice.tts.sentences import MAY_END_ABBREVIATIONS, starts_sentence

__all__ = ["german_cardinal", "german_ordinal", "normalize_for_speech"]

_UNITS = (
    "null ein zwei drei vier fünf sechs sieben acht neun zehn elf zwölf dreizehn vierzehn "
    "fünfzehn sechzehn siebzehn achtzehn neunzehn"
).split()
_TENS = {2: "zwanzig", 3: "dreißig", 4: "vierzig", 5: "fünfzig", 6: "sechzig", 7: "siebzig"}
_TENS |= {8: "achtzig", 9: "neunzig"}
_ORDINAL_STEMS = {
    1: "erst",
    2: "zweit",
    3: "dritt",
    4: "viert",
    5: "fünft",
    6: "sechst",
    7: "siebt",
    8: "acht",
}
#: Digit strings longer than this are an identifier, not a quantity.
_MAX_QUANTITY_DIGITS = 9
#: A plain number (no unit, no separator) with more digits than this may be a year or a code.
_MAX_PLAIN_DIGITS = 3


def _below_hundred(n: int, *, ein: bool) -> str:
    if n < 20:
        return ("eins" if n == 1 and not ein else _UNITS[n]) if n else "null"
    unit, ten = n % 10, n // 10
    if unit == 0:
        return _TENS[ten]
    return f"{_UNITS[unit]}und{_TENS[ten]}"


def _below_thousand(n: int, *, ein: bool) -> str:
    hundreds, rest = divmod(n, 100)
    out = f"{_UNITS[hundreds]}hundert" if hundreds else ""
    if rest or not hundreds:
        out += _below_hundred(rest, ein=ein)
    return out


def german_cardinal(n: int, *, ein: bool = False) -> str:
    """`n` in German words: 1500 -> "eintausendfünfhundert". With `ein`, 1 is "ein" ("ein Euro")
    instead of "eins"."""
    if n < 0:
        return "minus " + german_cardinal(-n, ein=ein)
    if n == 0:
        return "null"
    parts: list[str] = []
    millions, rest = divmod(n, 1_000_000)
    if millions:
        words = german_cardinal(millions, ein=True)
        parts.append("eine Million " if millions == 1 else f"{words} Millionen ")
    thousands, rest = divmod(rest, 1000)
    if thousands:
        parts.append(f"{_below_thousand(thousands, ein=True)}tausend")
    if rest:
        parts.append(_below_thousand(rest, ein=ein))
    return "".join(parts).strip()


def german_ordinal(n: int, *, dative: bool = False) -> str:
    """`n` as an ordinal: 3 -> "dritte" ("dritten" with `dative`, after am, zum, vom, ...)."""
    ending = "en" if dative else "e"
    if n in _ORDINAL_STEMS:
        return _ORDINAL_STEMS[n] + ending
    if n < 20:
        return german_cardinal(n) + "t" + ending
    if n < 100 or n % 100 == 0 or n % 1000 == 0:
        return german_cardinal(n) + "st" + ending
    tail = n % 100
    head = n - tail
    if tail < 20 and tail:
        return german_cardinal(head) + german_ordinal(tail, dative=dative)
    return german_cardinal(n) + "st" + ending


def _digits(text: str) -> str:
    """Digit by digit, for what follows a decimal comma: "14" -> "eins vier"."""
    return " ".join("eins" if c == "1" else _UNITS[int(c)] for c in text)


def _year(n: int) -> str:
    if 1100 <= n <= 1999:
        hundreds, rest = divmod(n, 100)
        return german_cardinal(hundreds) + "hundert" + (german_cardinal(rest) if rest else "")
    return german_cardinal(n)


_MONTH_NAMES = (
    "januar februar märz april mai juni juli august september oktober november dezember"
).split()
_MONTH_PATTERN = "|".join(m.capitalize() for m in _MONTH_NAMES)

_ABBREVIATIONS_DE: dict[str, str] = {
    "z. B.": "zum Beispiel",
    "z.B.": "zum Beispiel",
    "z. T.": "zum Teil",
    "z.T.": "zum Teil",
    "d. h.": "das heißt",
    "d.h.": "das heißt",
    "u. a.": "unter anderem",
    "u.a.": "unter anderem",
    "i. d. R.": "in der Regel",
    "i.d.R.": "in der Regel",
    "o. ä.": "oder ähnliches",
    "o.ä.": "oder ähnliches",
    "usw.": "und so weiter",
    "bzw.": "beziehungsweise",
    "bspw.": "beispielsweise",
    "ggf.": "gegebenenfalls",
    "evtl.": "eventuell",
    "vgl.": "vergleiche",
    "inkl.": "inklusive",
    "zzgl.": "zuzüglich",
    "etc.": "et cetera",
    "ca.": "circa",
    "Dr.": "Doktor",
    "Prof.": "Professor",
    "Nr.": "Nummer",
    "Mio.": "Millionen",
    "Mrd.": "Milliarden",
    "max.": "maximal",
    "sog.": "sogenannte",
}
_ABBREVIATIONS_EN: dict[str, str] = {
    "e.g.": "for example",
    "i.e.": "that is",
    "etc.": "et cetera",
    "vs.": "versus",
    "Dr.": "Doctor",
    "Mr.": "Mister",
    "Mrs.": "Missus",
    "Prof.": "Professor",
    "approx.": "approximately",
}

#: unit symbol -> (singular, plural). Case matters ("m" metre, "M" is not a unit here).
_UNIT_WORDS_DE: dict[str, tuple[str, str]] = {
    "km/h": ("Kilometer pro Stunde", "Kilometer pro Stunde"),
    "km": ("Kilometer", "Kilometer"),
    "kg": ("Kilogramm", "Kilogramm"),
    "mm": ("Millimeter", "Millimeter"),
    "cm": ("Zentimeter", "Zentimeter"),
    "ml": ("Milliliter", "Milliliter"),
    "GB": ("Gigabyte", "Gigabyte"),
    "MB": ("Megabyte", "Megabyte"),
    "kB": ("Kilobyte", "Kilobyte"),
    "TB": ("Terabyte", "Terabyte"),
    "Hz": ("Hertz", "Hertz"),
    "m": ("Meter", "Meter"),
    "g": ("Gramm", "Gramm"),
    "l": ("Liter", "Liter"),
    "€": ("Euro", "Euro"),
    "$": ("Dollar", "Dollar"),
    "%": ("Prozent", "Prozent"),
    "°C": ("Grad Celsius", "Grad Celsius"),
    "°F": ("Grad Fahrenheit", "Grad Fahrenheit"),
    "°": ("Grad", "Grad"),
}
_UNIT_PATTERN = "|".join(re.escape(u) for u in sorted(_UNIT_WORDS_DE, key=len, reverse=True))
_CURRENCIES = {"€": "Euro", "Euro": "Euro", "EUR": "Euro", "$": "Dollar", "Dollar": "Dollar"}
_CURRENCIES |= {"USD": "Dollar"}

#: Nothing of these may stand directly in front of a number: letters and digits, and the marks of
#: codes, ratios, ranges, versions, addresses and international telephone numbers.
_LEFT = r"(?<![\w.,:/+#=*@$€\-−–])"
_SIGN = r"(?P<sign>[-−])?"
_NUM = r"\d{1,3}(?:\.\d{3})+|\d+"
_MONEY = re.compile(
    _LEFT + _SIGN + r"(?P<int>" + _NUM + r")(?:,(?P<dec>\d{1,2}))?\s?"
    r"(?P<cur>€|\$|Euro|EUR|Dollar|USD)(?![\wÄÖÜäöü])"
)
_WITH_UNIT = re.compile(
    _LEFT + _SIGN + r"(?P<int>" + _NUM + r")(?:,(?P<dec>\d+))?\s?"
    r"(?P<unit>" + _UNIT_PATTERN + r")(?![\wÄÖÜäöü²³/])"
)
#: What may not follow a bare number: it would be part of something else.
_RIGHT = r"(?![\w%‰°$€]|[.,]\d|[:/+*=#×]|[-−–]\w|\s?:\s?\d)"
_DECIMAL = re.compile(_LEFT + _SIGN + r"(?P<int>" + _NUM + r"),(?P<dec>\d+)" + _RIGHT)
_PLAIN_NUMBER = re.compile(_LEFT + _SIGN + r"(?P<int>" + _NUM + r")" + _RIGHT)

_BEFORE_DATE = r"(?<![\w.,/:\-])"
_DATE = re.compile(
    _BEFORE_DATE + r"(?:(?P<cue>(?i:am|vom|zum|bis|ab|seit|dem|den|der|heute|morgen))\s+)?"
    r"(?P<d>\d{1,2})\.(?P<m>\d{1,2})\.(?:(?P<y>\d{4}|\d{2})(?!\w|[.,]\d))?(?!\d)"
)
_ORDINAL_MONTH = re.compile(
    _BEFORE_DATE + r"(?P<cue>(?i:am|vom|zum|bis|ab|seit|dem|den|der|im))(?P<space>\s+)"
    r"(?P<d>\d{1,2})\.\s+(?P<month>" + _MONTH_PATTERN + r")\b(?:\s+(?P<y>\d{4})(?!\d))?"
)
#: The words after which an ordinal's ending is certain. "der" only counts at the start of a
#: sentence (in the middle of one it may be "-e" or "-en"), "die" never.
_ORDINAL_CUE = re.compile(
    _BEFORE_DATE + r"(?P<cue>(?i:am|im|zum|zur|vom|beim|dem|den|des)|[Dd]as|Der)(?P<space>\s+)"
    r"(?P<d>[1-9]\d{0,2})\.(?!\d)"
)
#: Nouns that follow an ordinal ("das 3. Mal"). Another capitalised word after "N." may open a
#: new sentence, so the text is left alone then.
_ORDINAL_NOUNS = frozenset(
    (
        "Jahrhundert Jahrhunderts Jahrtausend Mal Versuch Stock Etage Platz Klasse Runde Tag Jahr "
        "Geburtstag Advent Quartal Semester Spiel Level Folge Staffel Teil Stelle Woche Monat"
    ).split()
)
_TIME = re.compile(
    r"(?<![\w:.,/])(?:(?P<cue>(?i:um|ab|bis|gegen|seit|von))(?P<space>\s+))?"
    r"(?P<h>[01]?\d|2[0-3]):(?P<m>[0-5]\d)(?P<uhr>\s*Uhr\b)?(?![\w:]|[.,]\d)"
)
_REST_OF_LINE = re.compile(r"[ \t]*(\S*)")
_DIGIT_THEN_SPACE = re.compile(r"\d[  ]$")
_SPACE_THEN_DIGIT = re.compile(r"[  ]\d")
_DIGIT_BEFORE_SIGN = re.compile(r"\d\s*$")
_RANGE_BEFORE = re.compile(r"\d\s*[-−–]\s*$")
_RANGE_AFTER = re.compile(r"\s*[-−–]\s*\d")
#: After one of these a number with a full stop is an ordinal whose ending is not known.
_ARTICLES = frozenset("der die das den dem des am im zum zur vom beim".split())
_NOT_A_DATE_AFTER = frozenset({"abschnitt", "kapitel", "version", "punkt", "nummer", "paragraph"})


def _next_word(text: str, position: int) -> str:
    """The next word on the same line; "" at the end of the line or the text."""
    found = _REST_OF_LINE.match(text, position)
    assert found is not None  # every part of the pattern may be empty
    return found.group(1)


def _quantity(digits: str) -> int | None:
    """The value of a number that is a quantity; None for what looks like an identifier."""
    if len(digits) > 1 and digits.startswith("0"):
        return None
    plain = digits.replace(".", "")
    return int(plain) if len(plain) <= _MAX_QUANTITY_DIGITS else None


def _standalone(m: re.Match[str]) -> bool:
    """Not one group of a longer number or one end of a range, and a minus sign that is not a
    dash between numbers."""
    text, start = m.string, m.start()
    if _DIGIT_THEN_SPACE.search(text[max(0, start - 2) : start]):
        return False
    if _RANGE_BEFORE.search(text[max(0, start - 6) : start]):
        return False
    return not (m.group("sign") and _DIGIT_BEFORE_SIGN.search(text[max(0, start - 4) : start]))


def _signed(m: re.Match[str], words: str) -> str:
    return f"minus {words}" if m.group("sign") else words


def _money(m: re.Match[str]) -> str:
    amount = _quantity(m["int"])
    if amount is None or not _standalone(m):
        return m.group(0)
    out = f"{german_cardinal(amount, ein=True)} {_CURRENCIES[m['cur']]}"
    if m["dec"]:
        cents = int(m["dec"].ljust(2, "0"))
        if cents:
            out += f" {german_cardinal(cents, ein=True)}"
    return _signed(m, out)


def _with_unit(m: re.Match[str]) -> str:
    number = _quantity(m["int"])
    if number is None or not _standalone(m):
        return m.group(0)
    singular, plural = _UNIT_WORDS_DE[m["unit"]]
    if m["dec"]:
        words = f"{german_cardinal(number)} Komma {_digits(m['dec'])} {plural}"
    else:
        words = f"{german_cardinal(number, ein=True)} {singular if number == 1 else plural}"
    return _signed(m, words)


def _decimal(m: re.Match[str]) -> str:
    number = _quantity(m["int"])
    if number is None or not _standalone(m):
        return m.group(0)
    return _signed(m, f"{german_cardinal(number)} Komma {_digits(m['dec'])}")


def _plain_number(m: re.Match[str]) -> str:
    text, end = m.string, m.end()
    number = _quantity(m["int"])
    if number is None or not _standalone(m):
        return m.group(0)
    if _SPACE_THEN_DIGIT.match(text, end) or _RANGE_AFTER.match(text, end):
        return m.group(0)
    if "." not in m["int"] and len(m["int"]) > _MAX_PLAIN_DIGITS:
        return m.group(0)  # a year, a postcode, an extension: the engine decides
    if text.startswith(".", end):
        if _next_word(text, end + 1):
            return m.group(0)  # an ordinal, a list marker or a sentence end - not clear which
        before = text[max(0, m.start() - 8) : m.start()].split()
        if before and before[-1].lower() in _ARTICLES:
            return m.group(0)  # "er ist der 3.": an ordinal, not "drei"
    return _signed(m, german_cardinal(number))


def _date(m: re.Match[str]) -> str:
    text, cue, year = m.string, m.group("cue"), m.group("y")
    day, month = int(m["d"]), int(m["m"])
    if not 1 <= day <= 31 or not 1 <= month <= 12:
        return m.group(0)
    before = text[max(0, m.start() - 20) : m.start()].split()
    if before and before[-1].lower() in _NOT_A_DATE_AFTER:
        return m.group(0)
    if (year is None or len(year) == 2) and cue is None:
        return m.group(0)  # "2.3." without "am" may be a section or a version
    stop = ""
    if year is None:
        following = _next_word(text, m.end())
        if not following or starts_sentence(following):
            stop = "."  # the second full stop also ends the sentence: it stays
        elif not (following[0].islower() or following[0].isdigit()):
            return m.group(0)  # "am 24.12. Heiligabend": the end of a sentence or not?
    dative = cue is not None and cue.lower() not in {"der", "heute", "morgen"}
    words = f"{german_ordinal(day, dative=dative)} {_MONTH_NAMES[month - 1].capitalize()}"
    if year:
        words += " " + _year(int(year) if len(year) == 4 else 2000 + int(year))
    prefix = m.group(0)[: m.start("d") - m.start()]
    return f"{prefix}{words}{stop}"


def _ordinal_month(m: re.Match[str]) -> str:
    day = int(m["d"])
    if not 1 <= day <= 31:
        return m.group(0)
    words = f"{german_ordinal(day, dative=m['cue'].lower() != 'der')} {m['month']}"
    if m["y"]:
        words += " " + _year(int(m["y"]))
    return f"{m['cue']}{m['space']}{words}"


def _opens_sentence(text: str, position: int) -> bool:
    head = text[max(0, position - 5) : position].rstrip(" \t")
    return head.endswith((".", "!", "?", "\n")) or not text[:position].strip()


def _ordinal(m: re.Match[str]) -> str:
    text, cue = m.string, m["cue"]
    if cue == "Der" and not _opens_sentence(text, m.start()):
        return m.group(0)
    following = _next_word(text, m.end())
    stop = ""
    if not following or starts_sentence(following):
        stop = "."
    elif not (following[0].islower() or following.strip(".,;:!?\"')") in _ORDINAL_NOUNS):
        return m.group(0)
    dative = cue.lower() not in {"das", "der"}
    return f"{cue}{m['space']}{german_ordinal(int(m['d']), dative=dative)}{stop}"


def _time(m: re.Match[str]) -> str:
    if m["cue"] is None and m["uhr"] is None:
        return m.group(0)  # "10:15" may be a ratio, a score or a verse
    hours, minutes = int(m["h"]), int(m["m"])
    words = f"{german_cardinal(hours, ein=True)} Uhr"
    if minutes:
        words += f" {german_cardinal(minutes)}"
    return f"{m['cue']}{m['space']}{words}" if m["cue"] else words


def _abbreviations(text: str, table: dict[str, str]) -> str:
    for short in sorted(table, key=len, reverse=True):
        # Not inside a longer word ("Lkw.", "Dr." in "Andr."): the abbreviation stands alone.
        pattern = r"(?<![\wÄÖÜäöü.])" + re.escape(short).replace(r"\ ", r"\s*") + r"(?![\wÄÖÜäöü])"

        def spoken(m: re.Match[str], short: str = short) -> str:
            words = table[short]
            following = _next_word(m.string, m.end())
            may_end = short.replace(" ", "").rstrip(".").lower() in MAY_END_ABBREVIATIONS
            if not following or (may_end and starts_sentence(following)):
                return words + "."  # it ends the sentence too: the stop (and the pause) stay
            return words

        text = re.sub(pattern, spoken, text)
    return text


def _german(text: str) -> str:
    text = _abbreviations(text, _ABBREVIATIONS_DE)
    text = _DATE.sub(_date, text)
    text = _ORDINAL_MONTH.sub(_ordinal_month, text)
    text = _ORDINAL_CUE.sub(_ordinal, text)
    text = _TIME.sub(_time, text)
    # What carries a unit goes before the bare decimal, or "3,5 km" would lose its "km".
    text = _MONEY.sub(_money, text)
    text = _WITH_UNIT.sub(_with_unit, text)
    text = _DECIMAL.sub(_decimal, text)
    text = _PLAIN_NUMBER.sub(_plain_number, text)
    return text.replace(" & ", " und ")


def _english(text: str) -> str:
    text = _abbreviations(text, _ABBREVIATIONS_EN)
    text = re.sub(r"(?<=\d)\s?°C(?!\w)", " degrees Celsius", text)
    text = re.sub(r"(?<=\d)\s?%(?!\w)", " percent", text)
    return text.replace(" & ", " and ")


# -- markup ------------------------------------------------------------------------------------

_SPOKEN_LINK = {"de": "ein Link", "en": "a link"}
CODE_NOTICE = {"de": "Den Code siehst du im Chat.", "en": "The code is in the chat."}
_TIMES = {"de": "mal", "en": "times"}

_FENCED = re.compile(r"```.*?(?:```|\Z)", re.DOTALL)
_MARKDOWN_LINK = re.compile(r"!?\[([^\[\]\n]*)\]\([^()\s]*(?:\([^()\s]*\))?\)")
_URL = re.compile(r"<?\b(?:https?://|www\.)[^\s<>()\[\]]+>?")
#: What a rule or the divider under a table head consists of.
_RULE_SIGNS = frozenset("-*_=|: \t")
_LINE_MARK = re.compile(
    r"^[ \t]{0,8}(?:#{1,6}[ \t]+|>+[ \t]?|[-*+•][ \t]+(?:\[[ xX]\][ \t]*)?)", re.MULTILINE
)
_TABLE_ROW = re.compile(r"^[ \t]*\|(.*)\|[ \t]*$", re.MULTILINE)
_STARS = re.compile(r"(\*{1,3}|~~)(?=\S)([^*~\n]*?[^\s*~])\1")
_UNDERSCORES = re.compile(r"(?<!\w)(_{1,3})(?=\S)([^_\n]*[^\s_])\1(?!\w)")
#: Spaces on both sides or on neither: "10 **15 Minuten**" is emphasis, not a sum.
_STAR_BETWEEN_NUMBERS = re.compile(r"(?<=\d)(?:\*|[ \t]+\*[ \t]+)(?=\d)")
_POWER_BETWEEN_NUMBERS = re.compile(r"(?<=\d)(?:\*\*|[ \t]+\*\*[ \t]+)(?=\d)")
_POWER = {"de": "hoch", "en": "to the power of"}
#: A comparison in front of a number is meant, not markup: also at the start of a line, where
#: ">" would otherwise read as a quote. "->" and "=>" are arrows.
_COMPARISON = re.compile(r"(?<![-=<>])(<=|>=|<|>|≤|≥)(?![=<>])[ \t]*(?=[-+−]?[€$£]?\d)")
_COMPARED = {
    "de": {"<": "kleiner als", ">": "größer als", "<=": "höchstens", ">=": "mindestens"},
    "en": {"<": "less than", ">": "more than", "<=": "at most", ">=": "at least"},
}
_SAME_SIGN = {"≤": "<=", "≥": ">="}
_LEFTOVER = re.compile(r"\*+|~~|`+|(?<!\w)_+|_+(?!\w)")
_ARROW = re.compile(r"(?:→|⇒|->|=>)")
_EMOJI = re.compile(
    "[\U0001f000-\U0001faff\U00002600-\U000027bf\U00002b00-\U00002bff\ufe0f\u200d\u20e3]+"
)
#: Anything the steps below would touch; text without it is handed through as it is.
_MARKUP = re.compile(
    r"[*_`~|\[<>•→⇒≤≥]|->|=>|://|www\.|^[ \t]*(?:#{1,6}|[-+])[ \t]|^[ \t]*-{3,}|" + _EMOJI.pattern,
    re.MULTILINE,
)


def _link(m: re.Match[str], words: str) -> str:
    """The address as words; the punctuation that ends the sentence around it stays."""
    address = m[0].rstrip(">")
    return words + address[len(address.rstrip(".,;:!?")) :]


def _is_rule(line: str) -> bool:
    bare = line.strip()
    if not bare or not _RULE_SIGNS.issuperset(bare):
        return False
    return bare.count("-") >= 2 if "|" in bare else len(bare.replace(" ", "")) >= 3


def strip_markup(text: str, language: str = "de") -> str:
    """`text` without what only makes sense on a screen: markup signs and emojis go, a link is
    called a link and a block of code is announced instead of read."""
    if not _MARKUP.search(text):
        return text
    lang = "en" if language.lower().startswith("en") else "de"
    text = _FENCED.sub(f" {CODE_NOTICE[lang]} ", text)
    text = _MARKDOWN_LINK.sub(r"\1", text)
    text = _URL.sub(lambda m: _link(m, _SPOKEN_LINK[lang]), text)
    # Before the steps that take these signs for quotes, emphasis or rules.
    text = _COMPARISON.sub(lambda m: f" {_COMPARED[lang][_SAME_SIGN.get(m[1], m[1])]} ", text)
    text = _POWER_BETWEEN_NUMBERS.sub(f" {_POWER[lang]} ", text)
    text = _STAR_BETWEEN_NUMBERS.sub(f" {_TIMES[lang]} ", text)
    text = "\n".join("" if _is_rule(line) else line for line in text.split("\n"))
    text = _TABLE_ROW.sub(lambda m: ", ".join(c.strip() for c in m[1].split("|")), text)
    text = _LINE_MARK.sub("", text)
    text = _STARS.sub(r"\2", text)
    text = _UNDERSCORES.sub(r"\2", text)
    text = _LEFTOVER.sub("", text)
    text = _ARROW.sub(", ", text)
    text = _EMOJI.sub("", text)
    text = text.replace("|", ", ").replace("<", "").replace(">", "").replace("_", " ")
    text = text.replace("[", "").replace("]", "")
    text = re.sub(r"[ \t]{2,}", " ", text).replace(" , ", ", ")
    lines = (line.strip() for line in text.split("\n"))
    return "\n".join(line for line in lines if line and not _is_rule(line))


class CodeSkipper:
    """Keeps code blocks out of speech while an answer arrives sentence by sentence: the fence
    opens in one sentence and closes in a later one."""

    def __init__(self, language: str = "de") -> None:
        self._notice = CODE_NOTICE["en" if language.lower().startswith("en") else "de"]
        self._inside = False

    def speakable(self, sentence: str) -> str:
        """What of `sentence` is to be said: nothing for code, one notice as a block opens."""
        said: list[str] = []
        for index, part in enumerate(sentence.split("```")):
            if index:
                self._inside = not self._inside
                if self._inside:
                    said.append(self._notice)
            if not self._inside and part.strip():
                said.append(part.strip())
        return " ".join(said)


def normalize_for_speech(text: str, language: str = "de") -> str:
    """`text` as the engine should be given it: without markup, and for German and English with
    numbers, dates and abbreviations written out."""
    lang = language.lower()[:2]
    text = strip_markup(text, lang)
    if lang == "de":
        return _german(text)
    if lang == "en":
        return _english(text)
    return text
