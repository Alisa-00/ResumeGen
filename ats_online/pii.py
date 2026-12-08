"""
ats_online/pii.py
Personal data inside free text: summary, bullets, project text, languages
(the fields whose rule is FREE; docs/plans/ats-online.md §3.4). Qt-free, no I/O.

1. Known values (replaced): every original structured value the anonymizer
   replaces (anonymize.py FIELD_RULES), plus an employer's / school's core name
   without a legal suffix or a leading "The", each token of the person's
   name, the email's local part and domain, each URL's host or handle.
   Matched case-insensitively at word boundaries, longest first, replaced
   the same way as in their field (the same stand-in words).
   In every free-text field.
2. Patterns (replaced), in the summary only (DETECT_IN): emails, URLs, bare
   domains (word.tld with a common TLD, not a known term such as ASP.NET),
   phone numbers (7-15 digits with the usual separators, not a range of
   years), @handles. Dates are kept.
3. Suggestions (NOT replaced), in the summary only: capitalized words that do
   not start a sentence and are neither the user's keywords, nor words of kept fields
   (job titles, degrees, languages), nor common terms (vocab.py). They may be
   names of people, clients or places; the review step offers to anonymize them.
Elsewhere (bullets, project text, languages) nothing is picked by pattern or
guess (the user's decision, 2026-12-08): the review page's "Anonymize
selection" is the way to anonymize anything else.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable

from ats_online.anonymize import (
    FREE, KEEP, TOKEN, AnonymizeContext, FieldPath, Known, Rules, Span, anonymize_email,
    anonymize_phone, anonymize_url, anonymize_value, fold, platform_prefix, rule_for, split_url,
)
from ats_online.standins import NAME_PARTICLES
from ats_online.vocab import NOT_PERSONAL, TERMS

# Common top-level domains for bare "word.tld" mentions. File extensions that
# are also country codes (md, py, sh, rs, ts...) are left out on purpose.
TLDS = ("com", "net", "org", "io", "dev", "co", "ai", "app", "me", "info", "edu", "gov",
        "uk", "de", "fr", "pt", "es", "it", "nl", "eu", "us", "ca", "au", "ch", "se",
        "no", "dk", "fi", "pl", "cz", "at", "be", "ie", "jp", "cn", "in", "br", "mx",
        "tech", "xyz", "site", "online", "blog", "cloud", "studio", "design", "page")
PUBLIC_MAIL = frozenset({"gmail.com", "googlemail.com", "outlook.com", "hotmail.com",
                         "live.com", "yahoo.com", "icloud.com", "me.com", "proton.me",
                         "protonmail.com", "gmx.net", "gmx.de", "aol.com", "mail.com",
                         "yandex.com", "zoho.com", "fastmail.com"})
LEGAL_SUFFIX = re.compile(
    r"[\s,]+(inc|incorporated|llc|l\.l\.c|ltd|limited|gmbh|ag|s\.?a|s\.?l|b\.?v|n\.?v|plc|"
    r"corp|corporation|co|company|pty\.?\s*ltd|lda|srl|oy|ab|as|kg|sarl|spa|s\.?p\.?a)\.?$",
    re.I)
LEADING_THE = re.compile(r"^the\s+", re.I)

_W = r"(?<![^\W_])"  # no letter / digit before
_E = r"(?![^\W_])"  # no letter / digit after
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
URL = re.compile(r"(?:https?://|www\.)[^\s<>\"'()\[\]]+", re.I)
DOMAIN = re.compile(r"(?<![\w@./-])[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.(?:"
                    + "|".join(TLDS) + r")(?:/[^\s<>\"'()\[\]]*)?(?![\w-])", re.I)
PHONE = re.compile(r"(?<![\w+])\+?\(?\d[\d\s().\-–]{5,}\d(?!\w)")
HANDLE = re.compile(r"(?<![\w@.])@[A-Za-z0-9_](?:[A-Za-z0-9_.]*[A-Za-z0-9_])?")
# The section kinds whose free text is searched for patterns and suggestions.
DETECT_IN = frozenset({"summary"})
_TRAILING = ".,;:!?"
_SENTENCE_END = ".!?:;•·-–—*\n"


# ── known values ─────────────────────────────────────────────────────────

_LABELS = {"name": "name", "organization_name": "employer", "school": "school",
           "location": "location", "organization_description": "employer description",
           "email": "email", "phone": "phone", "url": "website", "organization_website":
           "employer website", "school_url": "school website", "link": "project link"}


def core_name(name: str) -> str:
    """An organization's name without a leading "The" or a legal suffix."""
    return LEADING_THE.sub("", LEGAL_SUFFIX.sub("", name.strip())).strip()


def known_values(leaves: Iterable[tuple[FieldPath, str, str, str]],
                 rules: Rules | None = None) -> list[Known]:
    """The original personal values among ``leaves`` (anonymize.string_leaves):
    those of the fields ``rules`` (anonymize.field_rules) replace."""
    found: dict[str, Known] = {}

    def add(label: str, text: str, kind: str = "text") -> None:
        text = text.strip()
        key = " ".join(fold(text).split())
        if len(text) >= 2 and key not in NOT_PERSONAL and key not in found:
            found[key] = Known(label, text, kind)

    for _path, kind, key, value in leaves:
        rule = rule_for(kind, key, rules)
        if rule in (KEEP, FREE, "digits") or not value.strip() or key == "label":
            continue
        label = "project" if (kind, key) == ("projects", "name") else \
            _LABELS.get(key, key.replace("_", " "))
        if rule == "email":
            add(label, value, "email")
            local, _at, domain = value.strip().rpartition("@")
            add("email name", local)
            if domain.lower() not in PUBLIC_MAIL:
                add("email domain", domain, "host")
        elif rule == "url":
            add(label, value, "url")
            _scheme, host, tail = split_url(value.strip())
            host = host.partition(":")[0]
            prefix = platform_prefix(host)
            if prefix is None:
                add(f"{label} host", host[4:] if host.lower().startswith("www.") else host,
                    "host")
            else:
                handle = tail.lstrip("/")[len(prefix):].split("/")[0].split("?")[0]
                add(f"{label} handle", handle)
        else:
            add(label, value, rule)
            if kind == "contact" and key == "name":  # "de", "van": not personal alone
                for token in TOKEN.findall(value):
                    if fold(token) not in NAME_PARTICLES:
                        add("name", token)
            if key in ("organization_name", "school", "name") and kind != "contact":
                add(label, core_name(value), rule)
            if key == "location":  # "Lisbon, PT": the city alone is personal too
                for part in value.split(","):
                    if len(part.strip()) >= 3:
                        add(label, part, rule)
    return sorted(found.values(), key=lambda k: -len(k.text))


def kept_words(leaves: Iterable[tuple[FieldPath, str, str, str]],
               keyword_library: Iterable[str] = (), rules: Rules | None = None
               ) -> frozenset[str]:
    """Folded words that are never suggested as names: the user's keywords
    (resume and library), and the words of fields sent as typed."""
    words: set[str] = set()
    for _path, kind, key, value in leaves:
        if rule_for(kind, key, rules) == KEEP or kind in ("keywords", "languages"):
            words |= {fold(t) for t in TOKEN.findall(value)}
    for keyword in keyword_library:
        if isinstance(keyword, str):
            words |= {fold(t) for t in TOKEN.findall(keyword)}
    return frozenset(words)


# ── the scrubber ─────────────────────────────────────────────────────────


class Scrubber:
    """Finds and replaces personal data in free text, for one check."""

    def __init__(self, known: list[Known], ctx: AnonymizeContext,
                 kept: frozenset[str] = frozenset()):
        self.ctx = ctx
        self.kept = kept
        self._known = {" ".join(fold(k.text).split()): k for k in known}
        alternatives = [r"\s+".join(map(re.escape, k.text.split())) for k in known]
        self._known_re = (re.compile(_W + "(?:" + "|".join(alternatives) + ")" + _E, re.I)
                          if alternatives else None)

    def scrub(self, text: str, path: FieldPath, detect: bool = True
              ) -> tuple[str, list[Span], list[Span]]:
        """(new text, replaced spans, suggestions), positions in the new text.
        ``detect``: also patterns and suggestions (else known values only)."""
        chosen = _non_overlapping(self._candidates(text, detect))
        out, spans, pos, shift = [], [], 0, 0
        for start, end, _prio, kind, label, replace in chosen:
            new = replace(text[start:end])
            out.append(text[pos:start])
            spans.append(Span(path, start + shift, start + shift + len(new), kind, label))
            out.append(new)
            shift += len(new) - (end - start)
            pos = end
        out.append(text[pos:])
        result = "".join(out)
        return result, spans, self._suggestions(result, path, spans) if detect else []

    def _candidates(self, text: str, detect: bool = True) -> list[tuple]:
        cands: list[tuple] = []

        def add(pattern: re.Pattern | None, prio: int, kind: str, label: str,
                replace: Callable[[str], str], accept: Callable[[str], bool] = lambda s: True,
                strip: bool = False) -> None:
            if pattern is None:
                return
            for m in pattern.finditer(text):
                start, end = m.start(), m.end()
                if strip:
                    while end > start and text[end - 1] in _TRAILING:
                        end -= 1
                if end > start and accept(text[start:end]):
                    cands.append((start, end, prio, kind, label, replace))

        ctx = self.ctx
        if self._known_re is not None:
            for m in self._known_re.finditer(text):
                known = self._known.get(" ".join(fold(m.group()).split()))
                if known is not None:
                    cands.append((m.start(), m.end(), 0, "known", known.label,
                                  lambda s, k=known: anonymize_value(s, k.kind, ctx)))
        if not detect:
            return cands
        add(EMAIL, 1, "pattern", "email", lambda s: anonymize_email(s, ctx))
        add(URL, 2, "pattern", "url", lambda s: anonymize_url(s, ctx), strip=True)
        add(DOMAIN, 3, "pattern", "domain", lambda s: anonymize_url(s, ctx),
            accept=self._is_domain, strip=True)
        add(PHONE, 5, "pattern", "phone", lambda s: anonymize_phone(s, ctx), accept=_is_phone)
        add(HANDLE, 6, "pattern", "handle", lambda s: "@" + ctx.text(s[1:]))
        return cands

    def _is_domain(self, text: str) -> bool:
        host = text.split("/")[0].lower()
        return host not in TERMS and fold(host) not in self.kept

    # ── suggestions ───────────────────────────────────────────────────

    def _suggestions(self, text: str, path: FieldPath, spans: list[Span]) -> list[Span]:
        out = []
        for m in TOKEN.finditer(text):
            token = m.group()
            if len(token) < 2 or not token[0].isupper() or any(c.isdigit() for c in token):
                continue
            if any(s.start < m.end() and m.start() < s.end for s in spans):
                continue
            key = fold(token)
            if key in TERMS or key in self.kept:
                continue
            before = text[:m.start()].rstrip(" \t\"'“‘([")
            if not before or before[-1] in _SENTENCE_END:
                continue
            out.append(Span(path, m.start(), m.end(), "suggestion", "possible name", token))
        return out


def _is_phone(text: str) -> bool:
    groups = re.findall(r"\d+", text)
    digits = "".join(groups)
    if not 7 <= len(digits) <= 15:
        return False
    years = [g for g in groups if len(g) == 4 and g[:2] in ("19", "20")]
    # Dates and ranges ("2019 - 2021", "2022-03-01", "03/2021 – 05/2022"):
    # years plus day / month numbers only.
    return not (years and all(g in years or len(g) <= 2 for g in groups))


def _non_overlapping(cands: list[tuple]) -> list[tuple]:
    """Earliest first; at the same start the longer one, then the higher priority."""
    chosen, end = [], -1
    for cand in sorted(cands, key=lambda c: (c[0], -(c[1] - c[0]), c[2])):
        if cand[0] >= end:
            chosen.append(cand)
            end = cand[1]
    return chosen
