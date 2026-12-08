"""
ats_online/leak.py
The leak scan: everything outgoing searched for the original personal values
(docs/plans/ats-online.md §4.3). Qt-free, no I/O: the caller passes the
PDF's extracted text (pdf/extract.py, on a worker).

Needles: every original value the anonymizer replaced (3+ characters), each
token of the person's name, the email's local part and domain, each URL host
and handle, the phone number's digits after the country code (separators
allowed between them), and the words the user anonymized by hand.

Haystacks: each request's URL, headers (secret ones excluded) and body (the
PDF inside it is scanned structurally instead); the PDF's extracted text; the
PDF's raw bytes, with every FlateDecode stream inflated (font programs and
images excepted) and its strings decoded, read as Latin-1, UTF-8 and UTF-16BE.
A stream that cannot be read is itself a hit: unknown is never "clean".
Text is compared in normalized form (ats/facts.py:normalize) at word
boundaries.
"""

from __future__ import annotations

import functools
import re
import zlib
from collections.abc import Iterable
from dataclasses import dataclass

from ats.facts import normalize
from ats_online.anonymize import Anonymized, fold
from ats_online.vocab import NOT_PERSONAL
from pdf.read import text_string

MIN_NEEDLE = 3
EXCERPT = 30
_PHONE_CC = re.compile(r"^\s*\+\s*\d{1,3}(?=\D)")
_SKIP_NAMES = {b"Length1", b"Length2", b"Length3", b"CIDFontType0C", b"Type1C", b"OpenType",
               b"Image"}  # font programs and images
_LITERAL = re.compile(rb"\((?:[^()\\]|\\.|\((?:[^()\\]|\\.)*\))*\)", re.S)
_HEX = re.compile(rb"<([0-9A-Fa-f\s]{4,})>")
_ESCAPES = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f"}


@dataclass(frozen=True)
class Needle:
    label: str  # "name", "email", "anonymized by hand", ...
    text: str
    kind: str = "text"  # "text" or "phone"


@dataclass(frozen=True)
class Hit:
    label: str  # the needle's label, or "unchecked data"
    where: str  # "PDF text", "PDF data", "request to <provider>: body", ...
    excerpt: str
    needle: str = ""  # the original value found ("" for unchecked data)


# ── needles ──────────────────────────────────────────────────────────────


def needles(anonymized: Anonymized, manual: Iterable[str] = ()) -> list[Needle]:
    out: dict[str, Needle] = {}

    def add(label: str, text: str, kind: str = "text") -> None:
        text = text.strip()
        key = " ".join(fold(text).split())
        if len(text) >= MIN_NEEDLE and key not in NOT_PERSONAL and key not in out:
            out[key] = Needle(label, text, kind)

    for known in anonymized.known:
        if known.kind == "phone":
            digits = re.sub(r"\D", "", _PHONE_CC.sub("", known.text))
            if len(digits) >= 6:
                out.setdefault("phone:" + digits, Needle(known.label, digits, "phone"))
        else:
            add(known.label, known.text)
    for word in manual:
        add("anonymized by hand", word)
    return list(out.values())


@functools.lru_cache(maxsize=4096)
def _pattern(needle: Needle) -> re.Pattern:
    if needle.kind == "phone":
        body = r"[\s().\-–]*".join(needle.text)
    else:
        body = r"\s+".join(re.escape(w) for w in normalize(needle.text).split())
    return re.compile(r"(?<![^\W_])" + body + r"(?![^\W_])")


# ── haystacks ────────────────────────────────────────────────────────────


def scan_text(found: list[Needle], text: str, where: str) -> list[Hit]:
    """Needles in one text (normalized, at word boundaries)."""
    hay = normalize(text)
    hits = []
    for needle in found:
        match = _pattern(needle).search(hay)
        if match:
            start, end = max(0, match.start() - EXCERPT), match.end() + EXCERPT
            hits.append(Hit(needle.label, where, hay[start:end], needle.text))
    return hits


def _views(data: bytes) -> list[str]:
    return [data.decode("latin-1"), data.decode("utf-8", "ignore"),
            data.decode("utf-16-be", "ignore"), data[1:].decode("utf-16-be", "ignore")]


def scan_bytes(found: list[Needle], data: bytes, where: str) -> list[Hit]:
    """Needles in raw bytes, read as Latin-1, UTF-8 and UTF-16BE."""
    hits: dict[str, Hit] = {}
    for view in _views(data):
        for hit in scan_text(found, view, where):
            hits.setdefault(hit.needle, hit)
    return list(hits.values())


def _unescape(literal: bytes) -> bytes:
    body = literal[1:-1]
    body = re.sub(rb"\\([0-7]{1,3})", lambda m: bytes([int(m.group(1), 8) & 0xFF]), body)
    body = re.sub(rb"\\\r?\n", b"", body)
    return re.sub(rb"\\(.)", lambda m: _ESCAPES.get(m.group(1), m.group(1)), body, flags=re.S)


def _strings(data: bytes) -> str:
    """The PDF strings (literal and hex) in ``data``, decoded as text strings."""
    out = [text_string(_unescape(m.group())) for m in _LITERAL.finditer(data)]
    for m in _HEX.finditer(data):
        raw = re.sub(rb"\s", b"", m.group(1))
        try:
            out.append(text_string(bytes.fromhex((raw + b"0" * (len(raw) % 2)).decode())))
        except ValueError:
            continue
    return "\n".join(out)


def _filters(head: bytes) -> list[bytes] | None:
    """The stream's filter names ([] for none), or None when unreadable."""
    m = re.search(rb"/Filter\s*(\[[^\]]*\]|/[A-Za-z0-9]+)", head)
    return re.findall(rb"/([A-Za-z0-9]+)", m.group(1)) if m else []


def pdf_chunks(pdf: bytes) -> tuple[list[bytes], list[str]]:
    """(byte chunks to scan, problems): the bytes outside streams, and every
    stream inflated, except font programs (referenced by /FontFile*) and
    images: their compressed bytes would only give random hits, and an ATS
    reads no text from them."""
    fonts = {int(n) for n in re.findall(rb"/FontFile[23]?\s+(\d+)\s+\d+\s+R", pdf)}
    chunks, problems, pos = [], [], 0
    for m in re.finditer(rb"stream\r?\n", pdf):
        if m.start() < pos:
            continue
        end = pdf.find(b"endstream", m.end())
        end = len(pdf) if end < 0 else end
        head_at = pdf.rfind(b" obj", pos, m.start())
        head = pdf[max(head_at, pos):m.start()]
        number = re.search(rb"(\d+)\s+\d+$", pdf[max(pos, head_at - 24):max(head_at, pos)])
        chunks.append(pdf[pos:m.start()])
        pos = end + len(b"endstream")
        length = re.search(rb"/Length\s+(\d+)(?!\s+\d+\s+R)", head)
        data = pdf[m.end():end]
        if length and int(length.group(1)) <= len(data):
            data = data[:int(length.group(1))]
        else:  # an indirect /Length: drop only the end-of-line before "endstream"
            data = data[:-2] if data.endswith(b"\r\n") else data[:-1] if data[-1:] in b"\r\n" \
                else data
        names = set(re.findall(rb"/([A-Za-z0-9]+)", head))
        if (number and int(number.group(1)) in fonts) or names & _SKIP_NAMES:
            continue
        filters = _filters(head)
        if not filters:
            chunks.append(data)
        elif filters == [b"FlateDecode"]:
            try:
                chunks.append(zlib.decompress(data))
            except zlib.error:
                problems.append("a compressed PDF stream could not be read")
        else:
            problems.append("a PDF stream with an unknown encoding could not be read")
    chunks.append(pdf[pos:])
    return chunks, problems


def scan_pdf(found: list[Needle], pdf: bytes) -> list[Hit]:
    """Needles in the PDF's raw data (strings, metadata, inflated streams)."""
    chunks, problems = pdf_chunks(pdf)
    hits = [Hit("unchecked data", "PDF data", p) for p in problems]
    seen: set[str] = set()
    for chunk in chunks:
        for hit in (*scan_bytes(found, chunk, "PDF data"),
                    *scan_text(found, _strings(chunk), "PDF data")):
            if hit.needle not in seen:
                seen.add(hit.needle)
                hits.append(hit)
    return hits


def _unquote(text: str) -> str:
    """Percent-decoding (UTF-8), without urllib (no network module here)."""
    def run(m: re.Match) -> str:
        return bytes.fromhex(m.group().replace("%", "")).decode("utf-8", "replace")

    return re.sub(r"(?:%[0-9A-Fa-f]{2})+", run, text.replace("+", " "))


def scan_request(found: list[Needle], request, provider_name: str,
                 pdf: bytes | None = None) -> list[Hit]:
    """Needles in one request (strategies/_base.py HttpRequest): its URL,
    non-secret headers and body. The PDF inside the body is cut out (it is
    scanned by scan_pdf): its compressed bytes would only give random hits."""
    where = f"request to {provider_name}"
    hits = scan_text(found, f"{request.url}\n{_unquote(request.url)}", f"{where}: URL")
    for name, value in request.headers:
        if name.lower() not in request.secret_names():
            hits += scan_text(found, f"{name}: {value}", f"{where}: headers")
    body = request.body
    if pdf:
        body = body.replace(pdf, b"\n")
    return hits + scan_bytes(found, body, f"{where}: body")


def scan(found: list[Needle], *, pdf: bytes, text: str,
         requests: Iterable[tuple[str, object]] = ()) -> list[Hit]:
    """Every hit in the outgoing PDF, its extracted text and the requests
    ((provider name, HttpRequest) pairs)."""
    hits = scan_text(found, text, "PDF text") + scan_pdf(found, pdf)
    for name, request in requests:
        hits += scan_request(found, request, name, pdf)
    return hits
