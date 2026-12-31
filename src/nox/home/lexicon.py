"""The German and English words the deterministic intent layer understands.

Kept apart from the matcher (`nox.home.intent`) for one reason: this is the file a person edits
when Nox does not understand the way they speak, and it should be readable without understanding
the matching algorithm. Every entry is a lowercase, diacritic-folded token or token sequence -
`normalize` in `nox.home.intent` produces exactly that shape from raw text, so a word written here
the way it is spoken will match.

Nothing here selects a *target*; target matching works on the user's own Home Assistant names.
These tables only answer "which verb was that" and "which kind of device was meant".
"""

from __future__ import annotations

from typing import Final

__all__ = [
    "ALL_QUANTIFIERS",
    "CLOSE_WORDS_STRONG",
    "COMMAND_VERBS",
    "BRIGHTNESS_DOWN",
    "BRIGHTNESS_UP",
    "CLIMATE_WORDS",
    "COLOR_TEMP_COOLER",
    "COLOR_TEMP_WARMER",
    "COVER_CLOSE",
    "COVER_OPEN",
    "COVER_WORDS",
    "DIM_WORDS",
    "DOMAIN_HINTS",
    "EXCEPT_WORDS",
    "FILLER_WORDS",
    "MEDIA_NEXT",
    "MEDIA_PAUSE",
    "MEDIA_PLAY",
    "MEDIA_PREVIOUS",
    "NUMBER_UNITS",
    "OPEN_WORDS_STRONG",
    "QUANTITY_WORDS",
    "REQUEST_PAIRS",
    "REFUSAL_WORDS",
    "SCENE_WORDS",
    "SCRIPT_WORDS",
    "TAG_WORDS",
    "TURN_OFF",
    "TURN_ON",
    "VOLUME_DOWN",
    "VOLUME_UP",
    "WHOLE_HOME_WORDS",
    "WISH_PAIRS",
]

#: Device words -> Home Assistant domain. A sentence without one of these can still match when it
#: names an entity directly; it cannot match an area, because "mach das wohnzimmer aus" does not
#: say what to switch off and Nox does not guess.
DOMAIN_HINTS: Final[dict[str, str]] = {
    # light
    "licht": "light",
    "lichter": "light",
    "lampe": "light",
    "lampen": "light",
    "leuchte": "light",
    "leuchten": "light",
    "beleuchtung": "light",
    "deckenlicht": "light",
    "light": "light",
    "lights": "light",
    "lamp": "light",
    "lamps": "light",
    # switch
    "steckdose": "switch",
    "steckdosen": "switch",
    "schalter": "switch",
    "stecker": "switch",
    "switch": "switch",
    "switches": "switch",
    "socket": "switch",
    "plug": "switch",
    "outlet": "switch",
    # media_player
    "musik": "media_player",
    "radio": "media_player",
    "fernseher": "media_player",
    "fernsehen": "media_player",
    "lautsprecher": "media_player",
    "player": "media_player",
    "tv": "media_player",
    "music": "media_player",
    "speaker": "media_player",
    "speakers": "media_player",
    # climate
    "heizung": "climate",
    "heizkorper": "climate",  # "Heizkörper", diacritic-folded
    "thermostat": "climate",
    "klima": "climate",
    "heating": "climate",
    "heater": "climate",
    "radiator": "climate",
    "thermostats": "climate",
    # cover
    "rolladen": "cover",
    "rollladen": "cover",
    "rollo": "cover",
    "rollos": "cover",
    "jalousie": "cover",
    "jalousien": "cover",
    "vorhang": "cover",
    "vorhange": "cover",  # "Vorhänge"
    "blind": "cover",
    "blinds": "cover",
    "shutter": "cover",
    "shutters": "cover",
    "curtain": "cover",
    "curtains": "cover",
}

#: Words that mean "everything of that kind", with no area.
ALL_QUANTIFIERS: Final[frozenset[str]] = frozenset(
    {"alle", "alles", "uberall", "samtliche", "all", "everywhere", "every"}
)

TURN_ON: Final[frozenset[str]] = frozenset(
    {"an", "ein", "anmachen", "anschalten", "einschalten", "aktivier", "aktiviere", "on"}
)
TURN_OFF: Final[frozenset[str]] = frozenset(
    {"aus", "ab", "ausmachen", "ausschalten", "abschalten", "deaktivier", "deaktiviere", "off"}
)

DIM_WORDS: Final[frozenset[str]] = frozenset(
    {"dimm", "dimme", "dimmen", "helligkeit", "dim", "brightness"}
)
BRIGHTNESS_UP: Final[frozenset[str]] = frozenset({"heller", "brighter"})
BRIGHTNESS_DOWN: Final[frozenset[str]] = frozenset({"dunkler", "darker", "dimmer"})

COLOR_TEMP_WARMER: Final[frozenset[str]] = frozenset({"warmer", "warmweiss", "warm"})
COLOR_TEMP_COOLER: Final[frozenset[str]] = frozenset({"kalter", "kaltweiss", "kuhler", "cooler"})

SCENE_WORDS: Final[frozenset[str]] = frozenset({"szene", "szenen", "scene", "stimmung"})

MEDIA_PLAY: Final[frozenset[str]] = frozenset(
    {"play", "weiter", "abspielen", "fortsetzen", "resume"}
)
MEDIA_PAUSE: Final[frozenset[str]] = frozenset({"pause", "pausiere", "pausier", "anhalten"})
MEDIA_NEXT: Final[frozenset[str]] = frozenset(
    {"nachster", "nachste", "weiterspringen", "next", "skip"}
)
MEDIA_PREVIOUS: Final[frozenset[str]] = frozenset({"vorheriger", "vorherige", "zuruck", "previous"})
VOLUME_UP: Final[frozenset[str]] = frozenset({"lauter", "louder"})
VOLUME_DOWN: Final[frozenset[str]] = frozenset({"leiser", "quieter"})

CLIMATE_WORDS: Final[frozenset[str]] = frozenset({"grad", "degrees", "celsius", "temperatur"})

COVER_WORDS: Final[frozenset[str]] = frozenset(
    {
        "rolladen",
        "rollladen",
        "rollo",
        "rollos",
        "jalousie",
        "jalousien",
        "vorhang",
        "vorhange",
        "blind",
        "blinds",
        "shutter",
        "shutters",
        "curtain",
        "curtains",
    }
)
COVER_OPEN: Final[frozenset[str]] = frozenset(
    {"hoch", "auf", "offne", "offnen", "open", "up", "raise"}
)
COVER_CLOSE: Final[frozenset[str]] = frozenset(
    {"runter", "zu", "schliess", "schliesse", "schliessen", "close", "down", "lower"}
)

SCRIPT_WORDS: Final[frozenset[str]] = frozenset(
    {"skript", "script", "automation", "automatisierung", "routine"}
)

#: Everything a command may contain besides verbs, device words and names. The list is closed on
#: purpose: a sentence with any other word in it is not executed. That is what keeps negations
#: ("nicht", "never"), questions ("ist", "warum", "ob"), conditions ("wenn", "if"), delays
#: ("Minuten", "gleich"), doubt ("vielleicht"), leaving things as they are ("lass") and unknown
#: rooms from switching something, so none of those belongs in here.
#: "noch" counts only next to one of `COMMAND_VERBS`: "Licht in der Küche noch an" is how
#: speech-to-text writes a question.
FILLER_WORDS: Final[frozenset[str]] = frozenset(
    """
    mach mache machen schalt schalte schalten stell stelle stellen dreh drehe drehen fahr fahre
    fahren setz setze starte starten start spiel spiele aktivieren turn switch set put
    der die das den dem des ein eine einen einem einer the a es it
    im in am an auf zu bei beim vom von zum zur mit fur to at of on for und and
    bitte please mal doch eben kurz schnell jetzt sofort nun dann auch wieder ganz
    komplett etwas bisschen ein bit little again now just also so einmal
    hey hallo nox ok okay ja danke thanks me mich mir
    ahm ah ehm hm hmm um uh
    mein meine meinem meinen meiner unser unsere unserem unseren unserer my our
    knips knipse make shut
    kannst konntest wurdest konnt wurdet
    prozent percent grad degrees celsius temperature volume lautstarke ton titel lied song track
    wiedergabe farbe color
    """.split()
)

#: "ein bisschen", "etwas", "a little": how far is for the model to judge. A blind is not moved all
#: the way and a lamp not switched fully on or off by such a sentence; a step ("etwas heller"), a
#: position in percent and a plain switch stay commands.
QUANTITY_WORDS: Final[frozenset[str]] = frozenset({"etwas", "bisschen", "bit", "little"})

#: Imperatives and infinitives: a sentence with one of these asks for something to be done.
COMMAND_VERBS: Final[frozenset[str]] = frozenset(
    """
    mach mache schalt schalte stell stelle dreh drehe fahr fahre knips knipse
    anmachen ausmachen anschalten ausschalten einschalten abschalten
    turn switch shut make dim dimm dimme
    """.split()
)

#: "..., okay?" after a command verb is still a command.
TAG_WORDS: Final[frozenset[str]] = frozenset({"okay", "ok", "ja", "bitte"})

#: "ich möchte das Licht aus", "I want the light off": a wish is a command.
WISH_PAIRS: Final[frozenset[tuple[str, str]]] = frozenset(
    {("ich", "mochte"), ("ich", "will"), ("i", "want")}
)

#: Words that only belong to a command next to a particular other word: "machst du", "can you" are
#: requests, "kann ich" and "will the lights ..." are not. A request stays one with a "?".
REQUEST_PAIRS: Final[frozenset[tuple[str, str]]] = frozenset(
    {
        ("kannst", "du"),
        ("konntest", "du"),
        ("wurdest", "du"),
        ("machst", "du"),
        ("magst", "du"),
        ("schaltest", "du"),
        ("stellst", "du"),
        ("drehst", "du"),
        ("fahrst", "du"),
        ("konnt", "ihr"),
        ("wurdet", "ihr"),
        ("can", "you"),
        ("could", "you"),
        ("will", "you"),
        ("would", "you"),
    }
)

#: "im ganzen Haus": only meaningful next to one of `ALL_QUANTIFIERS`.
WHOLE_HOME_WORDS: Final[frozenset[str]] = frozenset(
    {"haus", "wohnung", "ganzen", "ganze", "house", "home", "flat", "apartment", "whole", "entire"}
)

EXCEPT_WORDS: Final[frozenset[str]] = frozenset({"ausser", "except", "ohne"})

#: A number is part of a command only with one of these units behind it.
NUMBER_UNITS: Final[frozenset[str]] = frozenset(
    {"prozent", "percent", "grad", "degrees", "celsius"}
)

#: Cover words that cannot be read as anything else; both kinds in one sentence are two commands.
OPEN_WORDS_STRONG: Final[frozenset[str]] = frozenset(
    {"hoch", "offne", "offnen", "open", "up", "raise"}
)
CLOSE_WORDS_STRONG: Final[frozenset[str]] = frozenset(
    {"runter", "schliess", "schliesse", "schliessen", "close", "down", "lower"}
)

#: Words that are only ever about securing a building. A sentence containing one of these is
#: refused outright and logged, even when no matching entity exists - the answer must be the same
#: whether or not the user happens to own a smart lock.
#: German separable verbs put the particle at the end ("schließ die Haustür *auf*"), so the verb
#: alone is not enough to recognise one; the nouns below are what every such sentence has in
#: common. A room light genuinely called "Türlicht" is the price, and refusing one light is a much
#: cheaper mistake than opening one door.
REFUSAL_WORDS: Final[frozenset[str]] = frozenset(
    {
        "schloss",
        "turschloss",
        "haustur",
        "wohnungstur",
        "eingangstur",
        "hintertur",
        "terrassentur",
        "tor",
        "door",
        "doors",
        "gate",
        "abschliessen",
        "aufschliessen",
        "zusperren",
        "aufsperren",
        "entriegeln",
        "verriegeln",
        "alarmanlage",
        "alarm",
        "garage",
        "garagentor",
        "hoftor",
        "ventil",
        "lock",
        "unlock",
        "deadbolt",
        "valve",
    }
)
