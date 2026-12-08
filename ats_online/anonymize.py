"""
ats_online/anonymize.py
The anonymizer: a copy of a resume document's ``main`` with every piece of
personal information replaced, keeping the shape the PDF depends on
(docs/plans/ats-online.md §3). Qt-free, no I/O.

Word rule (names, places, employers, schools): each word is replaced by a
real-looking stand-in of the SAME LENGTH (standins.py): a first / last name,
a city, a country, a country code or a sample company word, the one closest
in width among a few candidates. "Remote" and generic organization words
("University", "Labs", "Corp") are kept. Dates and skills are sent as typed.

Character rule (anonymize_text, the other personal fields and anything a word
list cannot serve): each letter or digit is replaced on its own.
  - ASCII letters keep their case and width class: narrow in both cases
    (i j), narrow when lower case (f l r t), wide (m w), regular (the rest);
  - digits stay digits; the first digit of a number stays non-zero if it was;
  - other letters (é, ß, Ж, 中) are drawn from the letters of the same Unicode
    category and script that occur in the document (font coverage stays the
    same), topped up from a built-in alphabet of that script when the
    document has fewer than MIN_POOL of them (a short foreign name would
    otherwise only be shuffled);
  - everything else (spaces, punctuation, symbols) is kept.
The output depends on the input only through those classes, and through one
more property: equality. Within one check the same token (a run of letters
and digits, compared case-insensitively) always gets the same replacement, each
occurrence keeping its own case pattern ("Acme" / "ACME" -> "Qbrt" / "QBRT").
An anonymized token of 2+ characters never equals its original, any original
token of the document, another token's replacement or a common word, so the
reverse map (anonymized -> original) is unambiguous. A token that cannot be
changed raises AnonymizeError: nothing is sent unchanged by accident.

Randomness is secrets.SystemRandom, fresh for every check; tests pass a
seeded random.Random.
"""

from __future__ import annotations

import copy
import random
import re
import secrets
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date

from ats_online.standins import (
    ALIASES, COUNTRIES, MULTI_COUNTRIES, NAME_PARTICLES, ORG_KEEP, PHRASES, PLACE_GENERIC,
    PLACE_KEEP, POOLS,
)
from ats_online.vocab import COMMON_WORDS, NOT_PERSONAL, PLATFORM_HOSTS, TERMS

TOKEN = re.compile(r"[^\W_]+")

_ASCII_CLASSES: dict[str, str] = {
    "nn": "ij",  # narrow in both cases (i/I, j/J)
    "nr": "flrt",  # narrow lower case, regular upper case
    "ww": "mw",  # wide in both cases
}
_ASCII_CLASSES["rr"] = "".join(c for c in "abcdefghijklmnopqrstuvwxyz"
                               if not any(c in v for v in _ASCII_CLASSES.values()))
_CLASS_OF: dict[str, str] = {c: k for k, letters in _ASCII_CLASSES.items() for c in letters}
_ASCII_LOWER = "abcdefghijklmnopqrstuvwxyz"

MIN_POOL = 8  # fewer document letters of a script than this: add the built-in alphabet
STRICT_TRIES = 200
RELAXED_TRIES = 200
WIDTH_CHOICES = 3  # a stand-in is drawn from this many closest in width

# Real top-level domains by length: an email / URL keeps a plausible TLD.
TLDS_BY_LEN: dict[int, tuple[str, ...]] = {
    2: ("io", "co", "de", "fr", "nl", "se", "ch", "eu", "ca", "me", "uk", "es"),
    3: ("com", "net", "org", "dev", "app"),
    4: ("info", "tech", "site", "blog", "name"),
    5: ("cloud", "store", "space", "works"),
    6: ("online", "agency", "studio", "design"),
}

# Built-in letters per script (lower case where the script has case).
_HAN = ("的一是在不了有和人这中大为上个国我以要他时来用们生到作地于出就分对成会可"
        "主发年动同工也能下过子说产种面而方后多定行学法所民得经十三之进着等部度家")
_HANGUL = "가나다라마바사아자차카타파하고노도로모보소오조호구누두루무부수우주후"
SCRIPT_ALPHABETS: dict[str, str] = {
    "LATIN": _ASCII_LOWER,
    "CYRILLIC": "".join(chr(c) for c in range(0x430, 0x450)),
    "GREEK": "".join(chr(c) for c in range(0x3B1, 0x3CA) if c != 0x3C2),
    "CJK": _HAN,
    "HIRAGANA": "".join(chr(c) for c in range(0x3042, 0x3094)),
    "KATAKANA": "".join(chr(c) for c in range(0x30A2, 0x30F4)),
    "HANGUL": _HANGUL,
    "ARABIC": "".join(chr(c) for c in range(0x627, 0x64B)),
    "HEBREW": "".join(chr(c) for c in range(0x5D0, 0x5EB)),
}

# Never sent, never anonymized: they stay local (the outgoing view drops them).
LOCAL_KEYS = frozenset({"uid", "origin_id", "source_profile_id"})


class AnonymizeError(ValueError):
    """A value could not be anonymized: the check stops rather than send it."""


def fold(token: str) -> str:
    """The case-insensitive key of a token, one character per character."""
    return "".join(low if len(low := c.lower()) == 1 else c for c in token)


def _with_case(pattern: str, anonymized: str) -> str:
    """``anonymized`` (a folded key) with the case of ``pattern`` re-applied."""
    out = []
    for orig, char in zip(pattern, anonymized, strict=True):
        up = char.upper()
        out.append(up if orig.isupper() and len(up) == 1 else char)
    return "".join(out)


def _plain(text: str) -> str:
    """``text`` without accents ("são" -> "sao")."""
    return "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))


def _script(char: str) -> str:
    name = unicodedata.name(char, "")
    return name.split(" ", 1)[0] if name else ""


# ── the context: one per check ───────────────────────────────────────────


class AnonymizeContext:
    """Consistent, injective anonymizing for one check."""

    def __init__(self, rng: random.Random, originals: Iterable[str] = (),
                 pools: dict[tuple[str, str], list[str]] | None = None):
        self.rng = rng
        self.originals: set[str] = set()
        for token in originals:  # with accent-free and local-name variants
            key = fold(token)
            self.originals |= {key, _plain(key), ALIASES.get(key, key), ALIASES.get(_plain(key), key)}
        self.pools = pools or {}
        self.reverse: dict[str, str] = {}  # anonymized key -> original key (2+ chars)
        self.tld_reverse: dict[str, str] = {}
        self._tokens: dict[str, str] = {}
        self._used: set[str] = set()
        self._tlds: dict[str, str] = {}

    @classmethod
    def for_document(cls, strings: Iterable[str],
                     rng: random.Random | None = None) -> AnonymizeContext:
        """A context that knows every token and letter of the document."""
        strings = list(strings)
        tokens = {t for s in strings for t in TOKEN.findall(s)}
        found: dict[tuple[str, str], set[str]] = {}
        for text in strings:
            for char in text:
                if char.isalpha() and not char.isascii():
                    low = char.lower() if len(char.lower()) == 1 else char
                    found.setdefault((unicodedata.category(low), _script(low)), set()).add(low)
        return cls(rng or secrets.SystemRandom(), tokens, _pools(found))

    # ── tokens ────────────────────────────────────────────────────────

    def token(self, token: str, pool: str | None = None) -> str:
        """The replacement of one token (letters / digits), its case kept. With a
        ``pool`` (standins.POOLS) a stand-in word of the same length is tried
        first. A token keeps its first replacement whatever pool asks later."""
        if not token:
            return token
        key = fold(token)
        if key not in self._tokens:
            standin = self._standin(key, token, pool) if pool else None
            self._tokens[key] = self._register(key, standin) if standin else self._new(key)
        return _with_case(token, self._tokens[key])

    def text(self, text: str) -> str:
        """Every token of ``text`` anonymized; everything else kept."""
        return TOKEN.sub(lambda m: self.token(m.group()), text)

    def is_anonymized(self, token: str) -> bool:
        """``token`` is the replacement of some original token of this check."""
        return fold(token) in self.reverse

    def _new(self, key: str) -> str:
        if not any(_changeable(c) for c in key):
            return key  # nothing personal can hide in "²" or "½"
        for relaxed in (False, True):
            for _ in range(STRICT_TRIES if not relaxed else RELAXED_TRIES):
                candidate = "".join(self._char(key, i, relaxed) for i in range(len(key)))
                if self._acceptable(key, candidate):
                    return self._register(key, candidate)
        candidate = "".join(self.rng.choice(_ASCII_LOWER) if c.isalpha() else
                            self._char(key, i, True) for i, c in enumerate(key))
        if self._acceptable(key, candidate):
            return self._register(key, candidate)
        if all(unicodedata.decimal(c, None) is not None for c in key):
            # Every number of this length is in the document (1000 numbered
            # bullets): one that also occurs elsewhere is still not this one.
            # Not in the reverse map, so a provider's mention maps to itself.
            for _ in range(RELAXED_TRIES):
                candidate = "".join(self._char(key, i, True) for i in range(len(key)))
                if candidate != key and candidate not in self._used:
                    self._used.add(candidate)
                    return candidate
        raise AnonymizeError(f"could not anonymize a token of {len(key)} characters")

    def _standin(self, key: str, pattern: str, pool: str) -> str | None:
        """A same-length word of ``pool`` (or two joined), close in width to
        ``pattern``; None for a token that is not all Latin letters or when
        every candidate is taken."""
        if not all(c.isalpha() and _script(c) == "LATIN" for c in key):
            return None
        words = POOLS[pool]
        candidates = [w for w in words.get(len(key), ()) if self._free_standin(key, w)]
        if not candidates:
            candidates = [w for w in _compose(words, len(key)) if self._free_standin(key, w)]
        if not candidates:
            return None
        target = _width(pattern)
        candidates.sort(key=lambda w: abs(_width(_with_case(pattern, w)) - target))
        return self.rng.choice(candidates[:WIDTH_CHOICES])

    def phrase(self, tokens: list[str], pool: str) -> list[str] | None:
        """Stand-ins for a multi-word name ("New York" -> "San Jose") from
        standins.PHRASES, with the same word lengths and agreeing with the
        words already mapped; None when no phrase fits."""
        keys = [fold(t) for t in tokens]
        if not all(c.isalpha() and _script(c) == "LATIN" for k in keys for c in k):
            return None
        options = PHRASES.get(pool, {}).get(tuple(map(len, keys)), ())
        fits = [words for words in options if self._phrase_fits(keys, words)]
        if not fits:
            return None
        pattern = " ".join(tokens)
        target = _width(pattern)
        fits.sort(key=lambda ws: abs(_width(_with_case(pattern, " ".join(ws))) - target))
        chosen = self.rng.choice(fits[:WIDTH_CHOICES])
        for key, word in zip(keys, chosen, strict=True):
            if key not in self._tokens:
                self._tokens[key] = self._register(key, word)
        return [_with_case(t, self._tokens[k]) for t, k in zip(tokens, keys, strict=True)]

    def _phrase_fits(self, keys: list[str], words: tuple[str, ...]) -> bool:
        pairs: dict[str, str] = {}
        for key, word in zip(keys, words, strict=True):
            if pairs.setdefault(key, word) != word:
                return False
            if key in self._tokens:
                if self._tokens[key] != word:
                    return False
            elif not self._free_standin(key, word):
                return False
        return len(set(pairs.values())) == len(pairs)

    def _free_standin(self, key: str, word: str) -> bool:
        return self._acceptable(key, word) and word not in TERMS

    def _acceptable(self, key: str, candidate: str) -> bool:
        if len(key) < 2:
            return True
        return (candidate != key and candidate not in self._used
                and candidate not in self.originals and candidate not in COMMON_WORDS)

    def _register(self, key: str, candidate: str) -> str:
        if len(key) >= 2:
            self._used.add(candidate)
            self.reverse[candidate] = key
        return candidate

    def _char(self, key: str, i: int, relaxed: bool) -> str:
        char = key[i]
        if char.isascii() and char.isalpha():
            letters = _ASCII_LOWER if relaxed else _ASCII_CLASSES[_CLASS_OF[char]]
            return self.rng.choice(letters)
        digit = unicodedata.decimal(char, None)
        if digit is not None:
            zero = ord(char) - digit
            first = i == 0 or unicodedata.decimal(key[i - 1], None) is None
            low = 1 if first and digit != 0 else 0
            return chr(zero + self.rng.randint(low, 9))
        if char.isalpha():
            pool = self.pools.get((unicodedata.category(char), _script(char)))
            if not pool:
                pool = _builtin_pool(char)
            return self.rng.choice(pool)
        return char

    # ── top-level domains ─────────────────────────────────────────────

    def tld(self, tld: str) -> str:
        """A real TLD of the same length for ``tld``, the same one every time."""
        key = tld.lower()
        if key not in self._tlds:
            choices = TLDS_BY_LEN.get(len(key))
            self._tlds[key] = self.rng.choice(choices) if choices else fold(self.token(key))
            self.tld_reverse.setdefault(self._tlds[key], key)
        out = self._tlds[key]
        return out.upper() if tld.isupper() else out


_WIDTHS = {("nn", False): 0.25, ("nn", True): 0.3, ("nr", False): 0.35, ("nr", True): 0.65,
           ("ww", False): 0.85, ("ww", True): 0.95, ("rr", False): 0.55, ("rr", True): 0.68}


def _width(text: str) -> float:
    """Rough printed width of ``text`` in ems (ASCII width classes)."""
    return sum(_WIDTHS.get((_CLASS_OF.get(c.lower(), "rr"), c.isupper()), 0.6) for c in text)


MAX_COMPOSED = 400


def _compose(words: dict[int, tuple[str, ...]], length: int) -> list[str]:
    """Two words of a pool joined to ``length`` letters ("nonamo" + "zenta")."""
    out = []
    for first in range(2, length - 1):
        for a in words.get(first, ()):
            for b in words.get(length - first, ()):
                out.append(a + b)
                if len(out) >= MAX_COMPOSED:
                    return out
    return out


def _changeable(char: str) -> bool:
    return char.isalpha() or unicodedata.decimal(char, None) is not None


def _builtin_pool(char: str) -> list[str]:
    alphabet = SCRIPT_ALPHABETS.get(_script(char), _ASCII_LOWER)
    return list(alphabet)


def _pools(found: dict[tuple[str, str], set[str]]) -> dict[tuple[str, str], list[str]]:
    """Document letters per (category, script), topped up when there are few.
    Sorted, so a seeded run is reproducible."""
    pools = {}
    for (category, script), letters in found.items():
        pool = set(letters)
        if len(pool) < MIN_POOL:
            extra = SCRIPT_ALPHABETS.get(script, _ASCII_LOWER)
            pool |= {c for c in extra if unicodedata.category(c) == category
                     or script == "LATIN"}
        pools[(category, script)] = sorted(pool)
    return pools


def anonymize_text(text: str, ctx: AnonymizeContext) -> str:
    """``text`` with every letter and digit anonymized (§3.1)."""
    return ctx.text(text)


# ── emails, phones, URLs ─────────────────────────────────────────────────

_PHONE_CC = re.compile(r"^(\s*\+\s*)(\d{1,3})(?=\D|$)")
_SCHEME = re.compile(r"^([a-z][a-z0-9+.-]*://)", re.I)  # "host:port" is no scheme


def anonymize_email(email: str, ctx: AnonymizeContext) -> str:
    """Local part and domain labels anonymized, the TLD replaced by a real one."""
    local, at, domain = email.rpartition("@")
    if not at:
        return ctx.text(email)
    return f"{ctx.text(local)}@{anonymize_host(domain, ctx)}"


def anonymize_host(host: str, ctx: AnonymizeContext) -> str:
    """Every label anonymized except a leading www; the TLD replaced."""
    labels = host.split(".")
    if len(labels) < 2:
        return ctx.text(host)
    head = labels[:1] if labels[0].lower() == "www" else []
    middle = labels[len(head):-1]
    tld = labels[-1]
    tld_out = ctx.tld(tld) if tld.isalpha() else ctx.text(tld)
    return ".".join([*head, *(ctx.text(label) for label in middle), tld_out])


def anonymize_phone(phone: str, ctx: AnonymizeContext) -> str:
    """Separators, '+' and the country calling code kept; the rest anonymized."""
    match = _PHONE_CC.match(phone)
    if match:
        return match.group(0) + ctx.text(phone[match.end():])
    return ctx.text(phone)


def platform_prefix(host: str) -> str | None:
    """The fixed path prefix of a public platform host, or None."""
    host = host.lower()
    host = host[4:] if host.startswith("www.") else host
    return PLATFORM_HOSTS.get(host)


def split_url(url: str) -> tuple[str, str, str]:
    """(scheme incl. '://', host[:port], the rest incl. its leading /?#)."""
    match = _SCHEME.match(url)
    scheme = match.group(1) if match else ""
    rest = url[len(scheme):]
    cut = re.search(r"[/?#]", rest)
    host, tail = (rest[:cut.start()], rest[cut.start():]) if cut else (rest, "")
    return scheme, host, tail


def anonymize_url(url: str, ctx: AnonymizeContext) -> str:
    """Scheme, www. and public platform hosts with their fixed prefix kept
    (§3.5); other hosts, handles, paths and queries anonymized; TLD replaced."""
    stripped = url.strip()
    lead, trail = url[: len(url) - len(url.lstrip())], url[len(url.rstrip()):]
    if stripped.lower().startswith("mailto:"):
        return f"{lead}{stripped[:7]}{anonymize_email(stripped[7:], ctx)}{trail}"
    scheme, hostport, tail = split_url(stripped)
    if "@" in hostport:
        return f"{lead}{scheme}{ctx.text(hostport)}{ctx.text(tail)}{trail}"
    host, colon, port = hostport.partition(":")
    prefix = platform_prefix(host)
    if prefix is not None:
        keep = "/" + prefix if tail.lower().startswith("/" + prefix) else ""
        body = host + colon + ctx.text(port) + tail[:len(keep)] + ctx.text(tail[len(keep):])
    else:
        body = anonymize_host(host, ctx) + colon + ctx.text(port) + ctx.text(tail)
    return f"{lead}{scheme}{body}{trail}"


# ── the result ───────────────────────────────────────────────────────────

FieldPath = tuple  # keys / indices from main to a string value


@dataclass(frozen=True)
class Span:
    """A highlighted part of an outgoing field (positions in the outgoing text)."""

    path: FieldPath
    start: int
    end: int
    kind: str  # "anonymized" (a structured field), "known", "pattern", "suggestion"
    label: str = ""  # what was found ("email", "name", "phone", "year", ...)
    text: str = ""  # suggestions only: the token as typed


@dataclass(frozen=True)
class Known:
    """An original personal value: replaced wherever free text repeats it,
    and searched for by the leak scan."""

    label: str  # "name", "email", "employer", ...
    text: str
    kind: str = "text"  # how to anonymize it: text / email / phone / url / host


@dataclass(frozen=True)
class Anonymized:
    main: dict  # the anonymized copy (uids kept: they stay local)
    reverse: dict[str, str]  # anonymized token key -> original token key
    tld_reverse: dict[str, str]
    spans: tuple[Span, ...]
    suggestions: tuple[Span, ...]  # possible names left as typed
    known: tuple[Known, ...]  # the original personal values (never sent)
    ctx: AnonymizeContext = field(compare=False, repr=False)


# ── structured fields (§3.2) ─────────────────────────────────────────────

# kind -> field -> rule: the defaults. The user can change any of them in
# Settings → Online checker → Anonymizer (OnlineConfig.field_rules, merged by
# ``field_rules``). A field not listed here is anonymized ("text"): a field
# added later is never sent as typed by default; an unlisted *_date is kept.
FIELD_RULES: dict[str, dict[str, str]] = {
    "contact": {"name": "person", "location": "place", "email": "email", "phone": "phone",
                "label": "text", "url": "url"},
    "experience": {"organization_name": "org", "position_name": "keep",
                   "organization_description": "text", "organization_website": "url",
                   "location": "place", "start_date": "keep", "end_date": "keep",
                   "text": "free"},
    "education": {"school": "org", "location": "place", "school_url": "url",
                  "degree": "keep", "field": "keep", "gpa": "digits",
                  "start_date": "keep", "end_date": "keep"},
    "projects": {"name": "text", "link": "url", "start_date": "keep", "end_date": "keep",
                 "text": "free"},
    "summary": {"text": "free"},
    "keywords": {"name": "keep"},
    "languages": {"name": "free", "proficiency_level": "free"},
}
FREE, KEEP = "free", "keep"
# Every rule, as the settings offer it.
RULES: dict[str, str] = {
    KEEP: "Send as typed",
    "person": "Person name: stand-in names",
    "place": "Place: stand-in cities / countries",
    "org": "Organization: sample company names",
    "text": "Every letter and digit replaced",
    "email": "Email address (shape and a real TLD kept)",
    "phone": "Phone number (+, country code, separators kept)",
    "url": "Web address (scheme, www, platform hosts kept)",
    "digits": "Digits only",
    FREE: "Free text: personal values found inside",
}
Rules = dict[str, dict[str, str]]


def field_rules(changes: Rules | None = None) -> Rules:
    """FIELD_RULES with the user's ``changes`` applied; a change to a field or
    rule that doesn't exist is ignored."""
    merged = {kind: dict(fields) for kind, fields in FIELD_RULES.items()}
    for kind, fields in (changes or {}).items():
        if kind in merged and isinstance(fields, dict):
            for key, rule in fields.items():
                if key in merged[kind] and rule in RULES:
                    merged[kind][key] = rule
    return merged


def rule_changes(rules: Rules) -> Rules:
    """Only the entries of ``rules`` that differ from FIELD_RULES (what is saved)."""
    out: Rules = {}
    for kind, fields in field_rules(rules).items():
        for key, rule in fields.items():
            if rule != FIELD_RULES[kind][key]:
                out.setdefault(kind, {})[key] = rule
    return out


def rule_for(kind: str, key: str, rules: Rules | None = None) -> str:
    rule = (rules or FIELD_RULES).get(kind, {}).get(key)
    if rule is not None:
        return rule
    return KEEP if key.endswith("_date") else "text"


def string_leaves(main: dict) -> Iterator[tuple[FieldPath, str, str, str]]:
    """(path, section kind, field key, value) of every string a section holds
    (items / data), local keys excluded."""
    for index, section in enumerate(main.get("sections") or []):
        if not isinstance(section, dict):
            continue
        kind = str(section.get("kind") or "")
        for part in ("data", "items"):
            if part in section:
                yield from _leaves(section[part], ("sections", index, part), kind, part)


def _leaves(node: object, path: FieldPath, kind: str, key: str) -> Iterator[tuple[FieldPath, str, str, str]]:
    if isinstance(node, dict):
        for k, v in node.items():
            if k not in LOCAL_KEYS:
                yield from _leaves(v, (*path, k), kind, k)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _leaves(v, (*path, i), kind, key)
    elif isinstance(node, str):
        yield path, kind, key, node


def get_path(main: dict, path: FieldPath) -> object:
    node: object = main
    for step in path:
        node = node[step]  # type: ignore[index]
    return node


def set_path(main: dict, path: FieldPath, value: object) -> None:
    parent = get_path(main, path[:-1])
    parent[path[-1]] = value  # type: ignore[index]


def _by_word(value: str, ctx: AnonymizeContext,
             choose: Callable[[int, int, str], str | None]) -> str:
    """Each token of ``value`` replaced from the pool ``choose(index, count,
    token)`` names (None: letter by letter; _KEEP_WORD: kept as typed)."""
    matches = list(TOKEN.finditer(value))
    out, pos = [], 0
    for i, m in enumerate(matches):
        pool = choose(i, len(matches), m.group())
        out += [value[pos:m.start()],
                m.group() if pool == _KEEP_WORD else ctx.token(m.group(), pool)]
        pos = m.end()
    out.append(value[pos:])
    return "".join(out)


_KEEP_WORD = "keep"


_NAME_JOINERS = frozenset({"-", "'", "\u2019"})


def anonymize_person(value: str, ctx: AnonymizeContext) -> str:
    """A person's name, word by word: particles ("de la", "van", "bin") kept;
    hyphenated parts ("Jean-Pierre") count as one name; the first half of the
    names (at least one, and only those before a particle) from first names,
    the rest from last names. "Maria Fernanda Gómez Ruiz" -> 2 + 2,
    "Juan García Márquez" -> 1 + 2, "Ana de la Fuente" -> 1 + particles + 1."""
    matches = list(TOKEN.finditer(value))
    groups: list[list[re.Match]] = []
    for i, m in enumerate(matches):
        if groups and value[matches[i - 1].end():m.start()] in _NAME_JOINERS:
            groups[-1].append(m)
        else:
            groups.append([m])
    particle = [i > 0 and len(g) == 1 and fold(g[0].group()) in NAME_PARTICLES
                for i, g in enumerate(groups)]
    names = [i for i, p in enumerate(particle) if not p]
    before = sum(1 for i in names if not any(particle[:i]))
    firsts = set(names[:max(1, min(len(names) // 2, before))])
    pools = {}
    for i, group in enumerate(groups):
        for m in group:
            pools[m.start()] = None if particle[i] else "first" if i in firsts else "last"
    out, pos = [], 0
    for m in matches:
        pool = pools[m.start()]
        out += [value[pos:m.start()], m.group() if pool is None else ctx.token(m.group(), pool)]
        pos = m.end()
    out.append(value[pos:])
    return "".join(out)


_PLACE_PARTS = re.compile(r"([,;/|()]+)")


def anonymize_place(value: str, ctx: AnonymizeContext) -> str:
    """A location, part by part (split at , ; / | and brackets): a city, a
    country or a country code by its like ("Lisbon, PT" -> "Berlin, BR";
    "New York" -> "San Jose"; "United Kingdom" -> "Burkina Faso"); "Remote"
    and the like kept, "Greater" / "Area" kept when the part has another word,
    lower-case particles ("Rio de Janeiro") kept when no phrase fits."""
    if " ".join(fold(value).split()) in NOT_PERSONAL:
        return value
    pieces = _PLACE_PARTS.split(value)
    return "".join(_place_part(p, ctx) if i % 2 == 0 else p for i, p in enumerate(pieces))


def _is_code(token: str) -> bool:
    return token.isupper() and 2 <= len(token) <= 3


def _place_part(part: str, ctx: AnonymizeContext) -> str:
    matches = list(TOKEN.finditer(part))
    keys = [fold(m.group()) for m in matches]
    has_own = any(k not in PLACE_KEEP and k not in PLACE_GENERIC and len(k) >= 2 for k in keys)
    words = [m for m, k in zip(matches, keys, strict=True)
             if k not in PLACE_KEEP and not (has_own and k in PLACE_GENERIC)]
    name = " ".join(fold(m.group()) for m in words)
    single = [fold(m.group()) for m in words if not _is_code(m.group())]
    pool = "country" if name in MULTI_COUNTRIES or (
        single and all(k in COUNTRIES for k in single)) else "city"
    new: dict[int, str] = {}
    if len(words) >= 2 and not any(_is_code(m.group()) for m in words):
        found = ctx.phrase([m.group() for m in words], pool)
        if found:
            new = {m.start(): w for m, w in zip(words, found, strict=True)}
    for m in words:
        if m.start() in new or (m.group().islower() and fold(m.group()) in NAME_PARTICLES):
            continue  # "de" in "Rio de Janeiro" stays, unless a phrase replaced it
        own = "code" if _is_code(m.group()) else "country" if fold(m.group()) in COUNTRIES else pool
        new[m.start()] = ctx.token(m.group(), own)  # "Mexico" in "Mexico City": a country
    out, pos = [], 0
    for m in matches:
        out += [part[pos:m.start()], new.get(m.start(), m.group())]
        pos = m.end()
    out.append(part[pos:])
    return "".join(out)


def anonymize_org(value: str, ctx: AnonymizeContext) -> str:
    """An employer or school: its own words from sample company words, the
    generic ones ("University", "of", "Labs") kept unless the name has nothing
    else (a word of 2+ characters: "University 1" is replaced whole); short
    all-caps words (acronyms) letter by letter."""
    keep_generic = any(fold(t) not in ORG_KEEP and len(t) >= 2 for t in TOKEN.findall(value))

    def choose(_i: int, _n: int, token: str) -> str | None:
        if keep_generic and fold(token) in ORG_KEEP:
            return _KEEP_WORD
        return None if token.isupper() and len(token) <= 4 else "org"

    return _by_word(value, ctx, choose)


_ANONYMIZERS: dict[str, Callable[[str, AnonymizeContext], str]] = {
    "text": anonymize_text, "email": anonymize_email, "phone": anonymize_phone,
    "url": anonymize_url, "host": anonymize_host, "person": anonymize_person,
    "place": anonymize_place, "org": anonymize_org,
    "digits": lambda value, ctx: re.sub(r"\d+", lambda m: ctx.token(m.group()), value),
}


_STAGES = ("person", "place", "org")


def _stage(rule: str) -> int:
    if rule in _STAGES:
        return _STAGES.index(rule)
    return len(_STAGES) + (rule == FREE)


def anonymize_value(value: str, kind: str, ctx: AnonymizeContext) -> str:
    return _ANONYMIZERS.get(kind, anonymize_text)(value, ctx)


def anonymize(main: dict, rng: random.Random | None = None, today: date | None = None,
              keyword_library: Iterable[str] = (), rules: Rules | None = None) -> Anonymized:
    """An anonymized copy of ``main`` (§3). ``keyword_library``: the user's library
    keywords (never suggested as names). ``rules``: the user's changes to
    FIELD_RULES (Settings). ``today`` is accepted for callers that pin the
    clock; nothing depends on it."""
    from ats_online import pii

    rules = field_rules(rules)
    rng = rng or secrets.SystemRandom()
    out = copy.deepcopy(main)
    leaves = list(string_leaves(out))
    ctx = AnonymizeContext.for_document((value for *_rest, value in leaves), rng)
    known = pii.known_values(leaves, rules)
    scrubber = pii.Scrubber(known, ctx, pii.kept_words(leaves, keyword_library, rules))
    spans: list[Span] = []
    suggestions: list[Span] = []
    # Names, places, then organizations: a word gets its stand-in from the
    # first list that meets it ("Leuven" a city, also in "KU Leuven"); then
    # the other structured fields, then free text, which reuse them all.
    for stage in range(len(_STAGES) + 2):
        for path, kind, key, value in leaves:
            rule = rule_for(kind, key, rules)
            if rule == KEEP or not value or _stage(rule) != stage:
                continue
            if rule == FREE:
                new, found, suggested = scrubber.scrub(value, path, kind in pii.DETECT_IN)
                spans += found
                suggestions += suggested
            else:
                new = anonymize_value(value, rule, ctx)
                spans.append(Span(path, 0, len(new), "anonymized", key))
            set_path(out, path, new)
    # reverse / tld_reverse are the context's own maps: words anonymized by hand in
    # review (outgoing.py) map back too.
    return Anonymized(out, ctx.reverse, ctx.tld_reverse, tuple(spans),
                   tuple(suggestions), tuple(known), ctx)


def as_typed(main: dict, library_main: dict | None = None,
             rng: random.Random | None = None, rules: Rules | None = None) -> Anonymized:
    """``main`` (the synthetic sample) left as typed: nothing replaced, nothing
    to map back. ``known`` (what the leak scan looks for) are the personal
    values of ``library_main``, the user's own data, as ``anonymize`` would
    find them in it, except those the sample itself contains (made-up data
    and public: a user living in "Lisbon" is not flagged for the sample's
    "Lisbon, PT"). The context still serves "Anonymize selection", never
    producing one of those values."""
    from ats_online import pii

    out = copy.deepcopy(main)
    leaves = list(string_leaves(out))
    library = list(string_leaves(library_main)) if library_main else []
    ctx = AnonymizeContext.for_document((value for *_rest, value in leaves + library), rng)
    sample = " ".join(" ".join(fold(t) for t in TOKEN.findall(v)) for *_r, v in leaves)
    known = [k for k in (pii.known_values(library, field_rules(rules)) if library else [])
             if f" {' '.join(fold(t) for t in TOKEN.findall(k.text))} " not in f" {sample} "]
    return Anonymized(out, ctx.reverse, ctx.tld_reverse, (), (), tuple(known), ctx)
