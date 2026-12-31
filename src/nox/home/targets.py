"""Finding the thing the user meant: rooms and devices, by their own Home Assistant names.

This is the half of the deterministic intent layer that answers "which thing", while
`nox.home.intent` answers "which verb". Keeping them apart matters because they fail differently:
a verb this package does not know is a missing word in `nox.home.lexicon`, and a name it does not
find is a threshold or a spelling.

Matching is narrow on purpose. Case and diacritics are folded, the utterance is compared to each
candidate name with `difflib` over sliding windows, and a candidate must reach
:data:`MATCH_THRESHOLD` before it counts - which catches "wohnzimer" and "kueche" without ever
turning "Büro" into "Bad". Everything here is pure: no I/O, no clock, no state.

A sentence is only acted on when every word of it is accounted for, either by a name found here or
by the closed vocabulary in `nox.home.lexicon`. "Alle Lichter im Arbeitszimmer aus" in a home
without such a room leaves one word over, so nothing is switched rather than everything.

And it only moves what is clearly harmless (:func:`_quick`): a way into a house can have any name,
so a socket, a cover or a scene that does not show what it is, and that the user did not release,
is left to the normal way, which asks.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Any, Final

from nox.core.config.features import UNREADABLE_ENTITIES
from nox.home import lexicon
from nox.home.boundary import (
    CONTROLLABLE_DOMAINS,
    SUN_PROTECTION_TAILS,
    domain_of,
    forbidden_reason,
    names_a_gate_light,
    names_an_entrance,
    without_shuttered_doors,
)

__all__ = [
    "MATCH_THRESHOLD",
    "IntentSnapshot",
    "KnownEntity",
    "best_entity",
    "domain_hint",
    "first_of",
    "fold",
    "normalize",
    "resolve_targets",
    "scene_or_script",
    "split_compounds",
]

#: A candidate name must reach this similarity before it is accepted as the target. Chosen so that
#: one wrong letter in a room name still matches and a different room never does.
MATCH_THRESHOLD: Final[float] = 0.82

#: Candidate names longer than this many words are compared window-by-window; the window search
#: is bounded so a pathological friendly name cannot make matching slow.
MAX_CANDIDATE_WORDS: Final[int] = 6

#: Domains a short command may move as they are: nothing here is a way in. Scripts and automations
#: are always confirmed by the permission engine.
_QUICK_DOMAINS: Final[frozenset[str]] = frozenset(
    {"light", "media_player", "climate", "script", "automation"}
)

#: A switch has to say that it is a socket; "switch" or nothing says nothing about what it moves.
_QUICK_SWITCH_CLASSES: Final[frozenset[str]] = frozenset({"outlet"})

#: A cover has to say that it is sun or sight protection. Gates get these classes too, so its own
#: name has to say so as well (:data:`_BLIND_TAILS`).
_QUICK_COVER_CLASSES: Final[frozenset[str]] = frozenset(
    {"awning", "blind", "curtain", "shade", "shutter"}
)

#: "Store" is a blind only as a word of its own: "Einfahrtstore" ends the same way.
_BLIND_WORDS: Final[frozenset[str]] = frozenset({"store", "stores"})

#: The last part of a word that names a blind: "Küchenrollo", "Rollläden", "Markise".
_BLIND_TAILS: Final[tuple[str, ...]] = (
    *lexicon.COVER_WORDS,
    *SUN_PROTECTION_TAILS,
    *("gardine gardinen markise markisen plissee plissees shade shades awning awnings".split()),
)

#: Share of a candidate word's character bigrams that must appear in the sentence before the
#: candidate is compared properly. Low enough that "kueche" still reaches "Küche", high enough that
#: most of a large home's entities are skipped without a `difflib` comparison.
PREFILTER_OVERLAP: Final[float] = 0.5

_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"[a-z0-9]+")

#: Umlauts fold to their spoken two-letter form, everything else to its base letter. `str.translate`
#: first so "ü" becomes "ue" rather than "u" - a Home Assistant name written "Buero" then matches
#: one spoken "Büro".
_FOLD_MAP: Final[dict[int, str]] = {
    ord("ä"): "a",
    ord("ö"): "o",
    ord("ü"): "u",
    ord("ß"): "ss",
}


def normalize(text: str) -> tuple[str, ...]:
    """Lowercase, diacritic-folded word tokens: the shape every `lexicon` table is written in."""
    return tuple(_TOKEN_RE.findall(fold(text)))


def fold(text: str) -> str:
    """Lowercase `text` and strip diacritics, so "Büro" and "Buro" are the same string."""
    lowered = text.lower().translate(_FOLD_MAP)
    decomposed = unicodedata.normalize("NFKD", lowered)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


# ---- what the matcher is given -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KnownEntity:
    """One Home Assistant entity as the matcher needs it: id, name, area and current state."""

    entity_id: str
    name: str
    area: str = ""
    state: str = ""
    attributes: Mapping[str, Any] = field(default_factory=dict)

    @property
    def domain(self) -> str:
        return domain_of(self.entity_id)


@dataclass(frozen=True, slots=True)
class IntentSnapshot:
    """The entities and areas a match is resolved against.

    Built from a `home.list` result; forbidden entities never reach it, because `home.list` filters
    them out one layer down. :func:`resolve_intent` filters again anyway - a boundary that is only
    enforced in one place is enforced nowhere.
    """

    entities: tuple[KnownEntity, ...] = ()
    areas: tuple[str, ...] = ()
    #: Entity ids the user released for short commands (`home.quick_targets`).
    released: frozenset[str] = frozenset()
    #: Entity ids only switched when named alone (`home.never_bulk`).
    never_bulk: frozenset[str] = frozenset()
    #: Entity ids no short command moves (`home.relays`).
    relays: frozenset[str] = frozenset()

    @property
    def marks_unreadable(self) -> bool:
        """Whether nobody can tell what the user marked: no lights, nothing for many."""
        return UNREADABLE_ENTITIES in self.never_bulk | self.relays

    @classmethod
    def from_payload(
        cls, payload: Mapping[str, Any], *, released: Iterable[str] = ()
    ) -> IntentSnapshot:
        """Build a snapshot from a `home.list` response payload."""
        entities = tuple(
            KnownEntity(
                entity_id=str(row.get("entity_id", "")),
                name=str(row.get("name", "")),
                area=str(row.get("area", "")),
                state=str(row.get("state", "")),
                attributes=dict(row.get("attributes") or {}),
            )
            for row in payload.get("entities", ())
            if isinstance(row, Mapping) and row.get("entity_id")
        )
        areas = tuple(str(a) for a in payload.get("areas", ()) if str(a))
        return cls(
            entities=entities,
            areas=areas or _areas_of(entities),
            released=frozenset(released),
            never_bulk=frozenset(map(str, payload.get("never_bulk", ()))),
            relays=frozenset(map(str, payload.get("relays", ()))),
        )


def _areas_of(entities: Iterable[KnownEntity]) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    for entity in entities:
        if entity.area:
            seen.setdefault(entity.area, None)
    return tuple(seen)


# ---- what the matcher returns -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class IntentMatch:
    """A resolved command: which tool to call, with which arguments, and how sure the match is.

    `summary` is plain German, because it is what the dashboard echoes and what a voice reply would
    read out; `tool` and `arguments` are the machine-readable truth and never localized.
    """

    tool: str
    arguments: dict[str, Any]
    entity_ids: tuple[str, ...]
    confidence: float
    summary: str


@dataclass(frozen=True, slots=True)
class IntentRefusal:
    """The sentence was about something Nox never controls; `reason` is logged by the caller."""

    reason: str
    matched_word: str


Intent = IntentMatch | IntentRefusal | None


# ---- target matching ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Candidate:
    display: str
    tokens: tuple[str, ...]
    is_area: bool
    entity: KnownEntity | None


@dataclass(frozen=True, slots=True)
class _Sentence:
    """The utterance in the three shapes matching needs, computed once per call."""

    tokens: tuple[str, ...]
    words: frozenset[str]
    bigrams: frozenset[str]

    @classmethod
    def of(cls, tokens: Sequence[str]) -> _Sentence:
        return cls(
            tokens=tuple(tokens),
            words=frozenset(tokens),
            bigrams=_utterance_bigrams(tokens),
        )


def _windows(
    matcher: SequenceMatcher[str], utterance: Sequence[str], candidate: tuple[str, ...]
) -> list[tuple[float, int, int]]:
    """Every stretch of the utterance that reads like the candidate name: (ratio, start, end).

    A window rather than the whole sentence: "mach das licht im wohnzimmer aus" against
    "wohnzimmer" scores 0.4 as a whole and 1.0 on the right window, and the second number is the
    one that means something.

    Two things keep this cheap enough to run against every device in a house. The matcher is
    reused and only its *first* sequence changes per window, so `difflib`'s index of the second
    one is built once per candidate instead of once per comparison; and each window is dropped by
    `real_quick_ratio`/`quick_ratio` - both upper bounds on the real ratio - before the real
    comparison runs. Only windows reaching :data:`MATCH_THRESHOLD` are returned.
    """
    width = min(len(candidate), MAX_CANDIDATE_WORDS)
    matcher.set_seq2(" ".join(candidate[:MAX_CANDIDATE_WORDS]))
    found: list[tuple[float, int, int]] = []
    for size in {max(1, width - 1), width, width + 1}:
        for start in range(0, max(1, len(utterance) - size + 1)):
            window = " ".join(utterance[start : start + size])
            if not window:
                continue
            matcher.set_seq1(window)
            if matcher.real_quick_ratio() < MATCH_THRESHOLD:
                continue
            if matcher.quick_ratio() < MATCH_THRESHOLD:
                continue
            score = matcher.ratio()
            if score >= MATCH_THRESHOLD:
                found.append((score, start, min(start + size, len(utterance))))
    return found


@lru_cache(maxsize=4096)
def _bigrams(word: str) -> frozenset[str]:
    """Character bigrams of one word; a one-letter word is its own single "bigram"."""
    if len(word) < 2:
        return frozenset({word})
    return frozenset(word[index : index + 2] for index in range(len(word) - 1))


def _utterance_bigrams(tokens: Sequence[str]) -> frozenset[str]:
    return frozenset().union(*(_bigrams(token) for token in tokens)) if tokens else frozenset()


def _shares_a_word(sentence: _Sentence, candidate: tuple[str, ...]) -> bool:
    """Cheap pre-filter: a candidate no word of which resembles the sentence cannot win.

    Without it every entity in the house is compared against every window of every sentence, which
    is the difference between a sub-millisecond match and a visibly slow one in a large home. The
    test is character bigrams rather than a prefix, because "kueche" and "Küche" share no prefix
    past two letters and are obviously the same room.
    """
    for word in candidate:
        if word in sentence.words:
            return True
        grams = _bigrams(word)
        if len(grams & sentence.bigrams) / len(grams) >= PREFILTER_OVERLAP:
            return True
    return False


def _candidates(snapshot: IntentSnapshot) -> list[_Candidate]:
    items = [
        _Candidate(display=area, tokens=normalize(area), is_area=True, entity=None)
        for area in snapshot.areas
        if area
    ]
    for entity in snapshot.entities:
        if not entity.name:
            continue
        items.append(
            _Candidate(
                display=entity.name,
                tokens=normalize(entity.name),
                is_area=False,
                entity=entity,
            )
        )
    return [item for item in items if item.tokens]


@dataclass(frozen=True, slots=True)
class _Hit:
    """One candidate name found at `tokens[start:end]`."""

    score: float
    start: int
    end: int
    candidate: _Candidate


@dataclass(frozen=True, slots=True)
class _Mentions:
    """What a fully understood sentence points at."""

    rooms: tuple[str, ...]
    named: tuple[KnownEntity, ...]
    excluded_rooms: tuple[str, ...]
    excluded: tuple[KnownEntity, ...]
    everything: bool
    joined: bool
    score: float


def split_compounds(tokens: Sequence[str], snapshot: IntentSnapshot) -> tuple[str, ...]:
    """ "Flurlicht" -> "flur", "licht", when "Flur" is a room and nothing is called "Flurlicht"."""
    names = {word for entity in snapshot.entities for word in normalize(entity.name)}
    rooms = {words[0] for words in map(normalize, snapshot.areas) if len(words) == 1}
    split: list[str] = []
    for token in tokens:
        parts = [token]
        if token not in names | rooms and token not in lexicon.DOMAIN_HINTS:
            for device in lexicon.DOMAIN_HINTS:
                prefix = token.removesuffix(device)
                # "Küchenlampe", "Wohnungslicht": the joining letter is not part of the room.
                stems = (prefix, prefix.removesuffix("n"), prefix.removesuffix("s"))
                room = next((stem for stem in stems if stem in rooms), None)
                if prefix != token and room is not None:
                    parts = [room, device]
                    break
        split.extend(parts)
    return tuple(split)


def _joins_two_things(
    tokens: Sequence[str], groups: Sequence[Sequence[_Hit]], named: Iterable[KnownEntity]
) -> bool:
    """Whether an "und" separates a named device from a room, "alle" or a plain device word."""
    ids = {entity.entity_id for entity in named}
    devices = [
        group[0]
        for group in groups
        if any(h.candidate.entity and h.candidate.entity.entity_id in ids for h in group)
    ]
    in_names = {i for group in groups for i in range(group[0].start, group[0].end)}
    others = [
        index
        for index, token in enumerate(tokens)
        if token in lexicon.ALL_QUANTIFIERS
        or (token in lexicon.DOMAIN_HINTS and index not in in_names)
    ]
    others += [group[0].start for group in groups if any(h.candidate.is_area for h in group)]
    return any(
        tokens[between] in ("und", "and")
        for device in devices
        for other in others
        for between in range(min(device.start, other), max(device.start, other))
    )


def _hits(tokens: Sequence[str], candidates: Iterable[_Candidate]) -> list[_Hit]:
    sentence = _Sentence.of(tokens)
    matcher: SequenceMatcher[str] = SequenceMatcher(autojunk=False)
    return [
        _Hit(score, start, end, candidate)
        for candidate in candidates
        if _shares_a_word(sentence, candidate.tokens)
        for score, start, end in _windows(matcher, tokens, candidate.tokens)
    ]


def _take(hits: Iterable[_Hit], used: set[int]) -> list[list[_Hit]]:
    """Claim words for names, best and longest first; equal names on the same words stay a group."""
    spans: dict[tuple[int, int], list[_Hit]] = {}
    for hit in hits:
        spans.setdefault((hit.start, hit.end), []).append(hit)
    ranked = sorted(
        spans.items(),
        key=lambda item: (-max(h.score for h in item[1]), item[0][0] - item[0][1], item[0][0]),
    )
    taken: list[list[_Hit]] = []
    for (start, end), group in ranked:
        words = set(range(start, end))
        if words & used:
            continue
        used |= words
        best = max(hit.score for hit in group)
        taken.append([hit for hit in group if hit.score == best])
    return taken


def _place_follows(tokens: Sequence[str], hits: Sequence[_Hit], position: int) -> bool:
    """Whether "in <room>" starts at `position`."""
    if position >= len(tokens) or tokens[position] not in ("in", "im", "bei", "beim", "auf"):
        return False
    start = position + 1
    if start < len(tokens) and tokens[start] in ("der", "dem", "den", "the"):
        start += 1
    return any(hit.start == start and hit.candidate.is_area for hit in hits)


def _exclusions(tokens: Sequence[str], hits: Sequence[_Hit], used: set[int]) -> list[_Hit] | None:
    """The names behind "außer"/"except", or `None` when what follows is not a known name."""
    skippable = frozenset("in im der die das den dem the bei beim vom von".split()) | frozenset(
        lexicon.DOMAIN_HINTS
    )
    found: list[_Hit] = []
    for marker, token in enumerate(tokens):
        if token not in lexicon.EXCEPT_WORDS:
            continue
        used.add(marker)
        position = marker + 1
        while True:
            here = [
                h for h in hits if h.start == position and not used & set(range(h.start, h.end))
            ]
            if not here:
                if position < len(tokens) and tokens[position] in skippable:
                    used.add(position)
                    position += 1
                    continue
                return None
            best = max(here, key=lambda h: (h.score, h.end - h.start))
            same = [h for h in here if (h.end, h.score) == (best.end, best.score)]
            areas = [h for h in same if h.candidate.is_area]
            found.extend(areas or same)
            used |= set(range(position, best.end))
            position = best.end
            if not areas and _place_follows(tokens, hits, position):
                return None  # "außer der Stehlampe im Flur": only that lamp, or only that room?
            if position < len(tokens) and tokens[position] in ("und", "and"):
                if any(h.start > position for h in hits):
                    used.add(position)
                    position += 1
                    continue
            break
    return found


def _is_known_word(
    tokens: Sequence[str], index: int, domains: frozenset[str], everything: bool
) -> bool:
    """Whether one word outside every name belongs to a command for one of `domains`."""
    word = tokens[index]
    before = tokens[index - 1] if index else ""
    after = tokens[index + 1] if index + 1 < len(tokens) else ""
    if word.isdigit():
        if after in lexicon.NUMBER_UNITS:
            return True
        if "climate" not in domains:
            return False
        # "auf 21", "auf 21,5 grad"
        return before in ("auf", "to", "at") or after.isdigit()
    hinted = lexicon.DOMAIN_HINTS.get(word)
    if hinted is not None and (hinted in domains or domains & {"scene", "script", "automation"}):
        return True
    if word == "s":  # "mach's"
        return before in ("mach", "schalt", "stell", "dreh")
    pairs = lexicon.REQUEST_PAIRS | lexicon.WISH_PAIRS
    if (word, after) in pairs or (before, word) in pairs:
        return True
    if word == "noch":
        return first_of(tokens, lexicon.COMMAND_VERBS) is not None
    if everything and word in lexicon.WHOLE_HOME_WORDS:
        return True
    return any(
        word in table
        for table in (
            lexicon.FILLER_WORDS,
            lexicon.ALL_QUANTIFIERS,
            lexicon.TURN_ON,
            lexicon.TURN_OFF,
            lexicon.DIM_WORDS,
            lexicon.BRIGHTNESS_UP,
            lexicon.BRIGHTNESS_DOWN,
            lexicon.COLOR_TEMP_WARMER,
            lexicon.COLOR_TEMP_COOLER,
            lexicon.MEDIA_PLAY,
            lexicon.MEDIA_PAUSE,
            lexicon.MEDIA_NEXT,
            lexicon.MEDIA_PREVIOUS,
            lexicon.VOLUME_UP,
            lexicon.VOLUME_DOWN,
            lexicon.CLIMATE_WORDS,
            lexicon.COVER_OPEN,
            lexicon.COVER_CLOSE,
            lexicon.SCENE_WORDS,
            lexicon.SCRIPT_WORDS,
        )
    )


def _read(
    tokens: Sequence[str], snapshot: IntentSnapshot, domains: frozenset[str]
) -> _Mentions | None:
    """Every name the sentence mentions, or `None` when any word of it stays unexplained."""
    hits = _hits(tokens, _candidates(snapshot))
    used: set[int] = set()
    excluded = _exclusions(tokens, hits, used)
    if excluded is None:
        return None
    wanted = [
        hit
        for hit in hits
        if hit.candidate.entity is None or hit.candidate.entity.domain in domains
    ]
    groups = _take(wanted, used)
    everything = first_of(tokens, lexicon.ALL_QUANTIFIERS) is not None
    if any(
        index not in used and not _is_known_word(tokens, index, domains, everything)
        for index in range(len(tokens))
    ):
        return None

    rooms: dict[str, None] = {}
    for group in groups:
        for hit in group:
            if hit.candidate.is_area:
                rooms.setdefault(hit.candidate.display, None)
    named: list[KnownEntity] = []
    scores: list[float] = []
    for group in groups:
        scores.append(group[0].score)
        if any(hit.candidate.is_area for hit in group):
            continue
        entities = [hit.candidate.entity for hit in group if hit.candidate.entity is not None]
        words = tokens[group[0].start : group[0].end]
        # "die Lampe im Bad" means the kind of device even if something is simply called "Lampe".
        if (rooms or everything) and all(word in lexicon.DOMAIN_HINTS for word in words):
            entities = [entity for entity in entities if entity.area in rooms]
        elif rooms:
            entities = [entity for entity in entities if entity.area in rooms]
            if not entities:
                return None  # the named device is not in the named room
        if len(entities) > 1 and not everything:
            return None  # two devices answer to this name
        named.extend(entities)
    return _Mentions(
        rooms=tuple(rooms),
        named=tuple(named),
        excluded_rooms=tuple(h.candidate.display for h in excluded if h.candidate.is_area),
        excluded=tuple(h.candidate.entity for h in excluded if h.candidate.entity is not None),
        everything=everything,
        joined=_joins_two_things(tokens, groups, named),
        score=min(scores, default=1.0),
    )


def _usable(entities: Iterable[KnownEntity]) -> tuple[str, ...]:
    """Entity ids past the boundary check - the second enforcement, on purpose."""
    return tuple(
        entity.entity_id
        for entity in entities
        if forbidden_reason(entity.entity_id, entity.attributes) is None
        and entity.domain in CONTROLLABLE_DOMAINS
    )


def domain_hint(tokens: Sequence[str]) -> str | None:
    """The Home Assistant domain a device word in the sentence names, or `None`."""
    for index, token in enumerate(tokens):
        domain = lexicon.DOMAIN_HINTS.get(token)
        if domain is not None and not _switch_is_the_verb(tokens, index):
            return domain
    return None


def first_of(tokens: Sequence[str], words: frozenset[str]) -> str | None:
    """The first token that is in `words`, or `None`."""
    for token in tokens:
        if token in words:
            return token
    return None


def _device_class(entity: KnownEntity) -> str:
    return str(entity.attributes.get("device_class") or "").strip().lower()


def _is_blind(entity: KnownEntity) -> bool:
    """A cover whose device class and own name both say it is sun or sight protection."""
    return (
        entity.domain == "cover"
        and _device_class(entity) in _QUICK_COVER_CLASSES
        and any(
            word in _BLIND_WORDS or word.endswith(_BLIND_TAILS) for word in normalize(entity.name)
        )
    )


def _opens_a_way_in(entity: KnownEntity) -> bool:
    """Something that by its name, room or id may be at a door, a gate or in a garage."""
    object_id = entity.entity_id.partition(".")[2]
    if entity.domain == "light":
        return names_a_gate_light(entity.name, object_id)
    if entity.domain not in ("cover", "switch"):
        return False
    texts: tuple[str, ...] = (entity.name, entity.area, object_id)
    if _is_blind(entity):
        texts = tuple(map(without_shuttered_doors, texts))
    return names_an_entrance(*texts)


def _quick(entity: KnownEntity, snapshot: IntentSnapshot) -> bool:
    """Whether a short command may move this without a question. In doubt: no."""
    released = snapshot.released
    if entity.entity_id in snapshot.relays or (
        entity.domain == "light" and snapshot.marks_unreadable
    ):
        return False
    if entity.entity_id in released or entity.domain in _QUICK_DOMAINS:
        return True
    if entity.domain == "switch":
        return _device_class(entity) in _QUICK_SWITCH_CLASSES
    return _is_blind(entity)


def resolve_targets(
    tokens: Sequence[str], snapshot: IntentSnapshot, domain: str
) -> tuple[tuple[str, ...], str, float] | None:
    """Entity ids, a label for the summary and the confidence - or `None` when in doubt.

    No ids at all (an empty tuple) means "alle" matched nothing but entrances. A named device or
    room with anything that is not :func:`_quick` is `None`; "alle" leaves those out and says so.

    A named device wins over a named room, a named room over "alle": "alle" only ever means the
    whole home when the sentence names no place. "Das Licht" alone means something only where all
    of them are in one place.
    """
    mentions = _read(tokens, snapshot, frozenset({domain}))
    if mentions is None or mentions.joined:
        return None
    of_domain = [entity for entity in snapshot.entities if entity.domain == domain]
    if mentions.named:
        chosen, label = list(mentions.named), ", ".join(e.name for e in mentions.named)
    elif mentions.rooms:
        chosen = [entity for entity in of_domain if entity.area in mentions.rooms]
        label = ", ".join(mentions.rooms)
    elif mentions.everything:
        chosen, label = of_domain, "überall"
    elif any(lexicon.DOMAIN_HINTS.get(token) == domain for token in tokens) and not (
        mentions.excluded or mentions.excluded_rooms
    ):
        usable = set(_usable(of_domain))
        chosen = [entity for entity in of_domain if entity.entity_id in usable]
        areas = {entity.area for entity in chosen}
        if not chosen or (len(chosen) > 1 and (len(areas) > 1 or "" in areas)):
            return None  # several places: which one?
        label = chosen[0].area or chosen[0].name
    else:
        return None
    left_out = {entity.entity_id for entity in mentions.excluded}
    chosen = [
        entity
        for entity in chosen
        if entity.entity_id not in left_out and entity.area not in mentions.excluded_rooms
    ]
    # More than the one thing called by its own name is a command for many.
    for_many = not mentions.named or len(chosen) > 1
    if snapshot.marks_unreadable and (for_many or domain == "light"):
        return None
    protected: set[str] = set()
    if for_many:
        protected = {e.entity_id for e in chosen if e.entity_id in snapshot.never_bulk}
    if protected:
        chosen = [entity for entity in chosen if entity.entity_id not in protected]
        if not chosen:
            return None
        label = f"{label} (ohne {len(protected)} geschützte)"
    # The sentence need not say "Garage" for the thing it means to be in one, so every chosen
    # cover and socket is judged by its own words, and then by what it says it is.
    entrances = [entity for entity in chosen if _opens_a_way_in(entity)]
    asking = [
        entity for entity in chosen if entity not in entrances and not _quick(entity, snapshot)
    ]
    if entrances or asking:
        if not mentions.everything:
            return None
        chosen = [entity for entity in chosen if entity not in entrances + asking]
        if not chosen:
            return None if asking else ((), label, mentions.score)
        label = f"{label} (ohne {len(entrances + asking)}, die nicht per Kurzbefehl gehen)"
    ids = _usable(chosen)
    if not ids:
        return None
    exceptions = [*mentions.excluded_rooms, *(entity.name for entity in mentions.excluded)]
    if exceptions:
        label = f"{label} außer {', '.join(exceptions)}"
    return ids, label, mentions.score


def scene_or_script(
    tokens: Sequence[str], snapshot: IntentSnapshot, domain: str
) -> tuple[KnownEntity, float] | None:
    """One named `scene`, `script` or `automation` entity - never a whole area."""
    return best_entity(tokens, snapshot, frozenset({domain}))


def best_entity(
    tokens: Sequence[str], snapshot: IntentSnapshot, domains: frozenset[str]
) -> tuple[KnownEntity, float] | None:
    """The one entity in `domains` the sentence names, or `None` when there is not exactly one.

    This is what makes "schalte die Stehlampe an" work: the sentence names no kind of device, only
    a thing, and the thing's own domain decides which tool runs.
    """
    mentions = _read(tokens, snapshot, domains)
    if mentions is None or mentions.joined or len(mentions.named) != 1 or mentions.excluded:
        return None
    entity = mentions.named[0]
    if mentions.excluded_rooms or _opens_a_way_in(entity) or not _quick(entity, snapshot):
        return None
    if forbidden_reason(entity.entity_id, entity.attributes) is not None:
        return None
    return entity, mentions.score


def _switch_is_the_verb(tokens: Sequence[str], index: int) -> bool:
    """ "switch off the light": another device word says what is meant."""
    others = (lexicon.DOMAIN_HINTS.get(t) for i, t in enumerate(tokens) if i != index)
    return tokens[index] == "switch" and any(other not in (None, "switch") for other in others)
