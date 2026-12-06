"""
pdf/read.py
A small, read-only PDF reader for the ATS checker: a second, independent
extractor next to QtPdf (pdf/extract.py).

It reads what Typst's PDFs contain: the classic xref table (with a scan as
fallback), FlateDecode streams, the page tree, Type0 / TrueType / Type1 fonts
with their widths and ToUnicode CMaps, content-stream text with its position,
size, angle, fill colour, render mode and marked content (artifacts, MCIDs),
form and image XObjects, link annotations, /Info, /Lang and the structure tree.
It is not a general PDF library: whatever it can't read goes to
``PdfDoc.unsupported`` and the rules that would need it skip.

Pure Python (re, zlib), no Qt, no I/O: read_pdf(bytes) -> PdfDoc. It runs on a
check worker in the settled tier (ats/__init__.py), so it holds the GIL; keep
it linear and bounded (MAX_PAGES, MAX_CONTENT_BYTES, MAX_FORM_DEPTH).
"""

from __future__ import annotations

import codecs
import math
import re
import zlib
from dataclasses import dataclass, field

from ats.cancel import checkpoint

MAX_PAGES = 50
MAX_CONTENT_BYTES = 2 * 1024 * 1024  # inflated content per page
MAX_FORM_DEPTH = 8
CHECKPOINT_OPS = 255  # cancellation is checked every 256 content operators
MAX_STRUCT_NODES = 20_000


class PdfReadError(ValueError):
    """Not a PDF at all (or nothing of it could be read)."""


# ── results ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Run:
    """One text-showing operation (Tj / TJ / ' / ")."""

    page: int  # 0-based
    text: str  # through ToUnicode; unmapped glyphs are left out
    unmapped: int  # glyphs with no Unicode mapping
    x: float  # baseline start, points, origin at the page's top-left
    y: float
    width: float  # advance width, points
    size: float  # effective font size, points
    angle: float  # degrees counter-clockwise from horizontal
    font: str  # the font's BaseFont (or resource name)
    color: tuple[float, float, float] | None  # fill RGB 0..1; None: pattern / unknown
    render_mode: int  # Tr (3 = invisible)
    artifact: bool  # inside /Artifact marked content
    artifact_type: str | None  # its /Type (Layout, Pagination, ...)
    mcid: int | None
    order: int  # position in content-stream order (per document)

    @property
    def box(self) -> tuple[float, float, float, float]:
        """(left, top, right, bottom) of the run, approximately (no angle)."""
        return (self.x, self.y - 0.8 * self.size, self.x + self.width, self.y + 0.2 * self.size)


@dataclass(frozen=True)
class Link:
    page: int
    uri: str
    rect: tuple[float, float, float, float]  # left, top, right, bottom (top-left origin)


@dataclass(frozen=True)
class ImageBox:
    page: int
    rect: tuple[float, float, float, float]


@dataclass(frozen=True)
class Fill:
    """A filled path's bounding box (backgrounds, boxes, rules)."""

    page: int
    rect: tuple[float, float, float, float]  # left, top, right, bottom
    color: tuple[float, float, float] | None
    order: int  # drawn before the runs with a higher order
    artifact: bool
    # Shaped like a letter (see _glyph_like): ink a raster may not count as
    # explained, since text converted to outlines is drawn this way.
    glyph_like: bool = False


@dataclass(frozen=True)
class PageInfo:
    index: int
    width: float
    height: float
    runs: tuple[Run, ...]
    links: tuple[Link, ...]
    images: tuple[ImageBox, ...]
    fills: tuple[Fill, ...] = ()
    strokes: tuple[tuple[float, float, float, float], ...] = ()  # stroked paths' boxes

    def background(self, x: float, y: float, order: int) -> tuple[float, float, float] | None:
        """The colour under point (x, y) when the run ``order`` was drawn:
        the last fill containing it, else the white page (None: unknown)."""
        color: tuple[float, float, float] | None = (1.0, 1.0, 1.0)
        for fill in self.fills:
            left, top, right, bottom = fill.rect
            if fill.order < order and left <= x <= right and top <= y <= bottom:
                color = fill.color
        return color


@dataclass(frozen=True)
class FontInfo:
    name: str  # BaseFont
    subtype: str
    embedded: bool
    has_tounicode: bool


@dataclass(frozen=True)
class StructNode:
    type: str  # role-mapped structure type (H1, P, Link, ...)
    raw_type: str  # as written (/S)
    depth: int
    text: str  # text of its own and its descendants' MCIDs


@dataclass(frozen=True)
class PdfDoc:
    pages: tuple[PageInfo, ...]
    fonts: tuple[FontInfo, ...]
    info: dict[str, str]
    lang: str | None
    tagged: bool
    structure: tuple[StructNode, ...]
    unsupported: tuple[str, ...]

    @property
    def runs(self) -> tuple[Run, ...]:
        return tuple(r for p in self.pages for r in p.runs)

    def supports(self, *what: str) -> bool:
        """None of ``what`` ("content", "fonts", "structure", ...) was unreadable."""
        return not any(u.split(":", 1)[0] in what for u in self.unsupported)


# ── objects ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Ref:
    num: int
    gen: int


class Name(str):
    """A PDF name (without the slash)."""


@dataclass
class Stream:
    dict: dict
    raw: bytes


_WS = b" \t\r\n\f\x00"
_DELIM = b"()<>[]{}/%"
_TOKEN = re.compile(rb"[^\s()<>\[\]{}/%\x00]+")
_NUMBER = re.compile(rb"^[+-]?(?:\d+\.?\d*|\.\d+)$")
_ESCAPES = {ord("n"): b"\n", ord("r"): b"\r", ord("t"): b"\t", ord("b"): b"\b",
            ord("f"): b"\f", ord("("): b"(", ord(")"): b")", ord("\\"): b"\\"}


class _Lexer:
    """Tokens of PDF object syntax (also used for content streams)."""

    def __init__(self, data: bytes, pos: int = 0):
        self.data = data
        self.pos = pos

    def skip_ws(self) -> None:
        data, n = self.data, len(self.data)
        while self.pos < n:
            c = data[self.pos]
            if c in _WS:
                self.pos += 1
            elif c == 0x25:  # % comment
                end = data.find(b"\n", self.pos)
                end2 = data.find(b"\r", self.pos)
                ends = [e for e in (end, end2) if e >= 0]
                self.pos = min(ends) if ends else n
            else:
                return

    def next(self) -> object:
        """The next token: a parsed value, or ("op", bytes) for a keyword /
        operator, or None at the end."""
        data, match = self.data, _CTOK.match
        while True:
            m = match(data, self.pos)
            if m is None:
                return None
            self.pos = m.end()
            kind = m.lastgroup
            if kind == "ws":
                continue
            if kind == "num":
                raw = m.group("num")
                return float(raw) if b"." in raw else int(raw)
            if kind == "name":
                return Name(_unhash(m.group("name")).decode("latin-1"))
            if kind == "lit":
                self.pos = m.start()
                return self._literal()
            if kind == "hex":
                hexa = re.sub(rb"\s", b"", m.group("hex")[1:-1])
                try:
                    return bytes.fromhex((hexa + b"0" * (len(hexa) % 2)).decode("latin-1"))
                except ValueError:
                    return b""
            return ("op", m.group(0))

    def _literal(self) -> bytes:
        m = _LIT.match(self.data, self.pos)
        if m is not None:  # no nested parentheses: unescape in one pass
            self.pos = m.end()
            body = m.group(1)
            if b"\\" not in body:
                return body
            if _PY_ESCAPES_ONLY.search(body) is None:  # octal / \n / \\ only
                try:
                    return codecs.escape_decode(body)[0]
                except ValueError:
                    pass
            return _LIT_ESC.sub(_unescape, body)
        return self._literal_nested()

    def _literal_nested(self) -> bytes:
        data, i, depth = self.data, self.pos + 1, 1
        out = bytearray()
        n = len(data)
        while i < n:
            c = data[i]
            if c == 0x5C:  # backslash
                i += 1
                if i >= n:
                    break
                e = data[i]
                if e in _ESCAPES:
                    out += _ESCAPES[e]
                    i += 1
                elif 0x30 <= e <= 0x37:
                    j = i
                    while j < n and j - i < 3 and 0x30 <= data[j] <= 0x37:
                        j += 1
                    out.append(int(data[i:j], 8) & 0xFF)
                    i = j
                elif e in b"\r\n":  # line continuation
                    i += 2 if data[i:i + 2] == b"\r\n" else 1
                else:
                    out.append(e)
                    i += 1
                continue
            if c == 0x28:
                depth += 1
            elif c == 0x29:
                depth -= 1
                if depth == 0:
                    self.pos = i + 1
                    return bytes(out)
            out.append(c)
            i += 1
        self.pos = n
        return bytes(out)


_LIT = re.compile(rb"\(((?:[^\\()]|\\.)*)\)", re.S)
_PY_ESCAPES_ONLY = re.compile(rb"\\(?:[0-7]{4}|[4-7][0-7]{2}|[^0-7nrtbf\\])")
_LIT_ESC = re.compile(rb"\\([0-7]{1,3}|\r\n|[\s\S])")


def _unescape(m: re.Match) -> bytes:
    esc = m.group(1)
    if esc[:1].isdigit():
        return bytes([int(esc, 8) & 0xFF])
    if esc in (b"\r\n", b"\n", b"\r"):
        return b""  # line continuation
    return _ESCAPES.get(esc[0], esc)


def _unhash(raw: bytes) -> bytes:
    if b"#" not in raw:
        return raw
    return re.sub(rb"#([0-9A-Fa-f]{2})", lambda m: bytes([int(m.group(1), 16)]), raw)


class _ObjParser:
    """PDF objects (dicts, arrays, refs) from a lexer."""

    def __init__(self, lexer: _Lexer):
        self.lex = lexer

    def parse(self, token: object = None) -> object:
        tok = self.lex.next() if token is None else token
        if isinstance(tok, tuple):
            op = tok[1]
            if op == b"<<":
                return self._dict()
            if op == b"[":
                return self._array()
            if op == b"true":
                return True
            if op == b"false":
                return False
            if op == b"null":
                return None
            return tok
        if isinstance(tok, int):  # maybe "N G R"
            save = self.lex.pos
            gen = self.lex.next()
            if isinstance(gen, int):
                r = self.lex.next()
                if r == ("op", b"R"):
                    return Ref(tok, gen)
            self.lex.pos = save
        return tok

    def _dict(self) -> dict:
        out: dict = {}
        while True:
            key = self.lex.next()
            if key is None or key == ("op", b">>"):
                return out
            if not isinstance(key, Name):
                continue
            out[str(key)] = self.parse()

    def _array(self) -> list:
        out: list = []
        while True:
            tok = self.lex.next()
            if tok is None or tok == ("op", b"]"):
                return out
            out.append(self.parse(tok))


class _File:
    """Indirect objects of one PDF file."""

    def __init__(self, data: bytes):
        if not data.startswith(b"%PDF-") and data.find(b"%PDF-", 0, 1024) < 0:
            raise PdfReadError("not a PDF file")
        self.data = data
        self.offsets: dict[int, int] = {}
        self.cache: dict[int, object] = {}
        self.trailer: dict = {}
        self.unsupported: list[str] = []
        try:
            ok = self._read_xref()
        except (ValueError, IndexError, RecursionError):
            ok = False
        if not ok:
            self.offsets.clear()
            self.trailer.clear()
            self._scan()

    # xref
    def _read_xref(self) -> bool:
        data = self.data
        at = data.rfind(b"startxref")
        if at < 0:
            return False
        m = re.match(rb"startxref\s+(\d+)", data[at:at + 40])
        if not m:
            return False
        pos, seen = int(m.group(1)), set()
        while pos and pos not in seen and 0 <= pos < len(data):
            seen.add(pos)
            if not data.startswith(b"xref", pos):
                return False  # an xref stream (or damage): scan instead
            lex = _Lexer(data, pos + 4)
            while True:
                lex.skip_ws()
                if data.startswith(b"trailer", lex.pos):
                    lex.pos += 7
                    break
                start, count = lex.next(), lex.next()
                if not isinstance(start, int) or not isinstance(count, int):
                    return False
                lex.skip_ws()
                for i in range(count):
                    entry = data[lex.pos:lex.pos + 20]
                    lex.pos += 20
                    parts = entry.split()
                    if len(parts) >= 3 and parts[2][:1] == b"n":
                        self.offsets.setdefault(start + i, int(parts[0]))
            trailer = _ObjParser(lex).parse()
            if not isinstance(trailer, dict):
                return False
            for key, value in trailer.items():
                self.trailer.setdefault(key, value)
            prev = trailer.get("Prev")
            pos = prev if isinstance(prev, int) else 0
        return bool(self.offsets) and "Root" in self.trailer

    def _scan(self) -> None:
        self.unsupported.append("xref: damaged or compressed xref; objects found by scanning")
        for m in re.finditer(rb"(?<![\d])(\d+)\s+(\d+)\s+obj\b", self.data):
            self.offsets[int(m.group(1))] = m.start()
        for m in re.finditer(rb"trailer\s*<<", self.data):
            trailer = _ObjParser(_Lexer(self.data, m.end() - 2)).parse()
            if isinstance(trailer, dict):
                self.trailer.update(trailer)
        if "Root" not in self.trailer:
            for num in self.offsets:
                obj = self.get(num)
                if isinstance(obj, dict) and obj.get("Type") == "Catalog":
                    self.trailer["Root"] = Ref(num, 0)
                    break
        if "Root" not in self.trailer:
            raise PdfReadError("no document catalog")

    # objects
    def get(self, num: int) -> object:
        if num in self.cache:
            return self.cache[num]
        self.cache[num] = None  # cycles resolve to null
        pos = self.offsets.get(num)
        obj = None
        if pos is not None:
            try:
                obj = self._load(pos)
            except (PdfReadError, ValueError, IndexError, RecursionError):
                obj = None
        self.cache[num] = obj
        return obj

    def _load(self, pos: int) -> object:
        lex = _Lexer(self.data, pos)
        lex.next(), lex.next()  # num gen
        if lex.next() != ("op", b"obj"):
            return None
        parser = _ObjParser(lex)
        obj = parser.parse()
        if isinstance(obj, dict):
            lex.skip_ws()
            if self.data.startswith(b"stream", lex.pos):
                start = lex.pos + 6
                if self.data[start:start + 2] == b"\r\n":
                    start += 2
                elif self.data[start:start + 1] in (b"\n", b"\r"):
                    start += 1
                length = self.resolve(obj.get("Length"))
                if isinstance(length, int) and length >= 0:
                    raw = self.data[start:start + length]
                else:
                    end = self.data.find(b"endstream", start)
                    raw = self.data[start:end].rstrip(b"\r\n") if end >= 0 else b""
                return Stream(obj, raw)
        return obj

    def resolve(self, obj: object) -> object:
        depth = 0
        while isinstance(obj, Ref) and depth < 32:
            obj = self.get(obj.num)
            depth += 1
        return obj

    def rdict(self, obj: object) -> dict:
        obj = self.resolve(obj)
        if isinstance(obj, Stream):
            return obj.dict
        return obj if isinstance(obj, dict) else {}

    def rlist(self, obj: object) -> list:
        obj = self.resolve(obj)
        return obj if isinstance(obj, list) else []

    def decode(self, stream: object, what: str) -> bytes | None:
        """A stream's data, or None (recorded as unsupported)."""
        stream = self.resolve(stream)
        if not isinstance(stream, Stream):
            return None
        filters = self.resolve(stream.dict.get("Filter"))
        filters = [filters] if isinstance(filters, str) else (filters or [])
        data = stream.raw
        for f in filters:
            f = self.resolve(f)
            if f in ("FlateDecode", "Fl"):
                parms = self.rdict(stream.dict.get("DecodeParms"))
                if (parms.get("Predictor") or 1) > 1:
                    self.unsupported.append(f"{what}: predictor")
                    return None
                try:
                    data = zlib.decompressobj().decompress(data, MAX_CONTENT_BYTES)
                except zlib.error:
                    self.unsupported.append(f"{what}: damaged stream")
                    return None
            else:
                self.unsupported.append(f"{what}: filter {f}")
                return None
        return data


# ── text strings, matrices ───────────────────────────────────────────────


def text_string(value: object) -> str:
    """A PDF text string (UTF-16BE with BOM, UTF-8 with BOM, else PDFDocEncoding)."""
    if isinstance(value, str):
        return str(value)
    if not isinstance(value, bytes):
        return ""
    if value.startswith(b"\xfe\xff"):
        return value[2:].decode("utf-16-be", "replace")
    if value.startswith(b"\xef\xbb\xbf"):
        return value[3:].decode("utf-8", "replace")
    return value.decode("latin-1")


Matrix = tuple[float, float, float, float, float, float]
IDENTITY: Matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def mul(m: Matrix, n: Matrix) -> Matrix:
    """m × n (PDF row-vector convention: apply m, then n)."""
    a, b, c, d, e, f = m
    a2, b2, c2, d2, e2, f2 = n
    return (a * a2 + b * c2, a * b2 + b * d2, c * a2 + d * c2, c * b2 + d * d2,
            e * a2 + f * c2 + e2, e * b2 + f * d2 + f2)


def apply(m: Matrix, x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return a * x + c * y + e, b * x + d * y + f


def _matrix(values: object) -> Matrix | None:
    if isinstance(values, list) and len(values) == 6 and \
            all(isinstance(v, int | float) for v in values):
        return tuple(float(v) for v in values)  # type: ignore[return-value]
    return None


# ── fonts ────────────────────────────────────────────────────────────────


@dataclass
class _Font:
    name: str
    subtype: str
    two_byte: bool
    widths: dict[int, float]
    default_width: float
    to_unicode: dict[int, str] | None
    embedded: bool
    type3_matrix: Matrix | None = None

    def decode(self, data: bytes) -> list[tuple[int, str | None]]:
        """(code, text or None) per glyph."""
        if self.two_byte:
            codes = [(data[i] << 8) | data[i + 1] for i in range(0, len(data) - 1, 2)]
        else:
            codes = list(data)
        out = []
        for code in codes:
            if self.to_unicode is not None and code in self.to_unicode:
                out.append((code, self.to_unicode[code]))
            elif self.to_unicode is None and not self.two_byte and self.subtype != "Type3":
                out.append((code, bytes([code]).decode("cp1252", "replace")))
            else:
                out.append((code, None))
        return out


def _parse_cmap(data: bytes) -> dict[int, str]:
    """bfchar / bfrange entries of a ToUnicode CMap."""
    out: dict[int, str] = {}

    def utf16(raw: bytes) -> str:
        return raw.decode("utf-16-be", "replace") if len(raw) % 2 == 0 else raw.decode("latin-1")

    for block in re.finditer(rb"beginbfchar(.*?)endbfchar", data, re.S):
        items = re.findall(rb"<([0-9A-Fa-f\s]*)>", block.group(1))
        for src, dst in zip(items[0::2], items[1::2], strict=False):
            try:
                out[int(src.replace(b" ", b"") or b"0", 16)] = utf16(
                    bytes.fromhex(re.sub(rb"\s", b"", dst).decode()))
            except ValueError:
                continue
    for block in re.finditer(rb"beginbfrange(.*?)endbfrange", data, re.S):
        lex = _Lexer(block.group(1))
        parser = _ObjParser(lex)
        while True:
            lo = parser.parse()
            if lo is None:
                break
            hi, dst = parser.parse(), parser.parse()
            if not isinstance(lo, bytes) or not isinstance(hi, bytes):
                continue
            a, b = int.from_bytes(lo, "big"), int.from_bytes(hi, "big")
            if b - a > 65535:
                continue
            if isinstance(dst, list):
                for i, item in enumerate(dst[: b - a + 1]):
                    if isinstance(item, bytes):
                        out[a + i] = utf16(item)
            elif isinstance(dst, bytes) and dst:
                base = int.from_bytes(dst, "big")
                for i in range(b - a + 1):
                    value = base + i
                    out[a + i] = utf16(value.to_bytes(len(dst), "big"))
    return out


def _cid_widths(f: _File, w: list) -> dict[int, float]:
    out: dict[int, float] = {}
    i = 0
    while i < len(w):
        first = f.resolve(w[i])
        nxt = f.resolve(w[i + 1]) if i + 1 < len(w) else None
        if isinstance(nxt, list):
            for j, width in enumerate(nxt):
                width = f.resolve(width)
                if isinstance(width, int | float):
                    out[int(first) + j] = float(width)
            i += 2
        elif i + 2 < len(w):
            last, width = f.resolve(w[i + 1]), f.resolve(w[i + 2])
            if isinstance(first, int) and isinstance(last, int) and \
                    isinstance(width, int | float) and last - first < 65536:
                for code in range(first, last + 1):
                    out[code] = float(width)
            i += 3
        else:
            break
    return out


def _embedded(f: _File, descriptor: dict) -> bool:
    return any(k in descriptor for k in ("FontFile", "FontFile2", "FontFile3"))


def _load_font(f: _File, obj: object, key: str) -> _Font:
    d = f.rdict(obj)
    subtype = str(f.resolve(d.get("Subtype")) or "")
    name = str(f.resolve(d.get("BaseFont")) or key)
    cmap = None
    if "ToUnicode" in d:
        data = f.decode(d["ToUnicode"], "fonts")
        cmap = _parse_cmap(data) if data is not None else None
    if subtype == "Type0":
        desc = f.rdict((f.rlist(d.get("DescendantFonts")) or [None])[0])
        encoding = f.resolve(d.get("Encoding"))
        if encoding not in ("Identity-H", "Identity-V"):
            f.unsupported.append(f"fonts: encoding {encoding}")
        widths = _cid_widths(f, f.rlist(desc.get("W")))
        dw = f.resolve(desc.get("DW"))
        return _Font(name, subtype, True, widths, float(dw) if isinstance(dw, int | float)
                     else 1000.0, cmap, _embedded(f, f.rdict(desc.get("FontDescriptor"))))
    first = f.resolve(d.get("FirstChar"))
    first = first if isinstance(first, int) else 0
    widths = {first + i: float(w) for i, w in enumerate(f.rlist(d.get("Widths")))
              if isinstance(w, int | float)}
    descriptor = f.rdict(d.get("FontDescriptor"))
    t3 = _matrix(f.resolve(d.get("FontMatrix"))) if subtype == "Type3" else None
    return _Font(name, subtype, False, widths, 0.0, cmap,
                 subtype == "Type3" or _embedded(f, descriptor), t3)


# ── content streams ──────────────────────────────────────────────────────


_CTOK = re.compile(rb"""
    (?P<ws>[ \t\r\n\f\x00]+|%[^\r\n]*)
  | (?P<num>[+-]?(?:\d+\.?\d*|\.\d+))(?![^\s()<>\[\]{}/%\x00])
  | /(?P<name>[^\s()<>\[\]{}/%\x00]*)
  | (?P<lit>\()
  | (?P<dopen><<) | (?P<dclose>>>)
  | (?P<hex><[0-9A-Fa-f\s]*>)
  | (?P<aopen>\[) | (?P<aclose>\])
  | (?P<op>[^\s()<>\[\]{}/%\x00]+)
  | (?P<other>.)
""", re.X | re.S)
_PATH_OPS = frozenset({b"m", b"l", b"c", b"v", b"y", b"re", b"h"})
GLYPH_MIN_CURVES = 8  # a circle / ellipse / rounded box has 4
_FILL_OPS = frozenset({b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*"})
_STROKE_OPS = frozenset({b"S", b"s", b"B", b"B*", b"b", b"b*"})
_PAINT_OPS = _FILL_OPS | _STROKE_OPS | {b"n"}
_EI = re.compile(rb"\sEI(?=\s|$)")
_LITERALS = {b"true": True, b"false": False, b"null": None}


def _glyph_like(subpaths: int, curves: int) -> bool:
    """A filled path shaped like letters: curved with a hole or a second
    part ("o", "e", a whole outlined word), or curved more than a
    circle or a rounded box ("s", "c"). Boxes, rules, polygons and circles
    are not."""
    return (curves > 0 and subpaths >= 2) or curves >= GLYPH_MIN_CURVES


def _content_tokens(data: bytes):
    """(operands, operator) pairs of a content stream. One regex pass; arrays
    and dictionaries (TJ, BDC properties) are built with a small stack."""
    lexer = _Lexer(data)
    operands: list = []
    stack: list[tuple[str, list]] = []  # open arrays / dicts
    pos, n = 0, len(data)
    match = _CTOK.match
    while pos < n:
        m = match(data, pos)
        if m is None:
            break
        pos = m.end()
        kind = m.lastgroup
        if kind == "ws":
            continue
        if kind == "num":
            raw = m.group("num")
            value: object = float(raw) if b"." in raw else int(raw)
        elif kind == "name":
            value = Name(_unhash(m.group("name")).decode("latin-1"))
        elif kind == "lit":
            lexer.pos = m.start()
            value = lexer._literal()
            pos = lexer.pos
        elif kind == "hex":
            hexa = re.sub(rb"\s", b"", m.group("hex")[1:-1])
            try:
                value = bytes.fromhex((hexa + b"0" * (len(hexa) % 2)).decode("latin-1"))
            except ValueError:
                value = b""
        elif kind in ("aopen", "dopen"):
            stack.append((kind, []))
            continue
        elif kind in ("aclose", "dclose"):
            if not stack:
                continue
            opened, items = stack.pop()
            if opened == "aopen":
                value = items
            else:
                value = {str(k): v for k, v in zip(items[0::2], items[1::2], strict=False)
                         if isinstance(k, Name)}
        elif kind == "op":
            raw = m.group("op")
            if raw in _LITERALS:
                value = _LITERALS[raw]
            elif stack:
                continue  # a stray keyword inside an array / dict
            elif raw == b"BI":  # inline image: skip to EI
                end = _EI.search(data, pos)
                pos = end.end() if end else n
                operands = []
                yield [], b"BI"
                continue
            else:
                yield operands, raw
                operands = []
                continue
        else:
            continue
        if stack:
            stack[-1][1].append(value)
        else:
            operands.append(value)


@dataclass
class _GState:
    ctm: Matrix = IDENTITY
    fill: tuple[float, float, float] | None = (0.0, 0.0, 0.0)
    fill_space: str = "DeviceGray"
    tc: float = 0.0
    tw: float = 0.0
    tz: float = 100.0
    tl: float = 0.0
    ts: float = 0.0
    tr: int = 0
    font: _Font | None = None
    size: float = 0.0


def _cmyk(c: float, m: float, y: float, k: float) -> tuple[float, float, float]:
    return ((1 - c) * (1 - k), (1 - m) * (1 - k), (1 - y) * (1 - k))


def _nums(values: list) -> list[float]:
    return [float(v) for v in values if isinstance(v, int | float)]


@dataclass
class _Page:
    index: int
    height: float
    runs: list[Run] = field(default_factory=list)
    images: list[ImageBox] = field(default_factory=list)
    fills: list[Fill] = field(default_factory=list)
    strokes: list[tuple[float, float, float, float]] = field(default_factory=list)


class _Interpreter:
    """Runs content streams and collects text runs."""

    def __init__(self, f: _File, fonts: dict[int, _Font], counter: list[int]):
        self.f = f
        self.fonts = fonts  # by object id of the font dict
        self.counter = counter  # shared run order across pages

    def run(self, page: _Page, data: bytes, resources: dict, ctm: Matrix,
            depth: int = 0) -> None:
        f = self.f
        gs = _GState(ctm=ctm)
        stack: list[_GState] = []
        marked: list[tuple[str, int | None, str | None]] = []  # (tag, mcid, artifact type)
        tm = tlm = IDENTITY
        path: list[tuple[float, float]] = []  # device points of the current path
        shape = [0, 0]  # the current path's subpaths, curve segments
        font_res = f.rdict(resources.get("Font"))
        cs_res = f.rdict(resources.get("ColorSpace"))
        xobjects = f.rdict(resources.get("XObject"))
        for count, (ops, op) in enumerate(_content_tokens(data)):
            if count & CHECKPOINT_OPS == 0:
                checkpoint()  # a cancelled deep-tier check stops here (ats/cancel.py)
            if op == b"q":
                stack.append(_GState(**gs.__dict__))
            elif op == b"Q":
                if stack:
                    gs = stack.pop()
            elif op == b"cm":
                m = _matrix(ops[-6:])
                if m:
                    gs.ctm = mul(m, gs.ctm)
            elif op == b"BT":
                tm = tlm = IDENTITY
            elif op == b"Tf" and len(ops) >= 2:
                gs.font = self._font(font_res, ops[0])
                gs.size = float(ops[1]) if isinstance(ops[1], int | float) else 0.0
            elif op == b"Tm":
                m = _matrix(ops[-6:])
                if m:
                    tm = tlm = m
            elif op in (b"Td", b"TD") and len(ops) >= 2:
                tx, ty = _nums(ops[-2:]) or [0.0, 0.0]
                if op == b"TD":
                    gs.tl = -ty
                tm = tlm = mul((1, 0, 0, 1, tx, ty), tlm)
            elif op == b"T*":
                tm = tlm = mul((1, 0, 0, 1, 0, -gs.tl), tlm)
            elif op in (b"Tc", b"Tw", b"Tz", b"TL", b"Ts", b"Tr") and ops:
                value = _nums(ops[-1:])
                if value:
                    attr = {b"Tc": "tc", b"Tw": "tw", b"Tz": "tz", b"TL": "tl",
                            b"Ts": "ts", b"Tr": "tr"}[op]
                    setattr(gs, attr, int(value[0]) if attr == "tr" else value[0])
            elif op in (b"Tj", b"TJ", b"'", b'"'):
                if op in (b"'", b'"'):
                    if op == b'"' and len(ops) >= 3:
                        gs.tw, gs.tc = _nums(ops[:2]) or [gs.tw, gs.tc]
                    tm = tlm = mul((1, 0, 0, 1, 0, -gs.tl), tlm)
                tm = self._show(page, gs, tm, ops[-1] if ops else b"", marked)
            elif op in (b"g", b"rg", b"k"):
                n = _nums(ops)
                gs.fill_space = {b"g": "DeviceGray", b"rg": "DeviceRGB", b"k": "DeviceCMYK"}[op]
                gs.fill = self._color(gs.fill_space, n)
            elif op == b"cs" and ops:
                gs.fill_space = self._space(cs_res, ops[-1])
                gs.fill = self._color(gs.fill_space, [0.0, 0.0, 0.0, 1.0]
                                      if gs.fill_space == "DeviceCMYK" else [0.0, 0.0, 0.0])
            elif op in (b"sc", b"scn"):
                gs.fill = self._color(gs.fill_space, _nums(ops)) \
                    if not (ops and isinstance(ops[-1], Name)) else None
            elif op in (b"BDC", b"BMC"):
                tag = str(ops[0]) if ops and isinstance(ops[0], Name) else ""
                props = ops[1] if len(ops) > 1 else None
                if isinstance(props, Name):
                    props = f.rdict(f.rdict(resources.get("Properties")).get(str(props)))
                props = props if isinstance(props, dict) else {}
                mcid = props.get("MCID")
                art_type = str(props.get("Type")) if tag == "Artifact" and \
                    props.get("Type") is not None else None
                marked.append((tag, mcid if isinstance(mcid, int) else None, art_type))
            elif op == b"EMC":
                if marked:
                    marked.pop()
            elif op in _PATH_OPS:
                path = self._path(path, op, ops, gs.ctm)
                shape[0] += op in (b"m", b"re")
                shape[1] += op in (b"c", b"v", b"y")
            elif op in _PAINT_OPS:
                if op in _FILL_OPS and path:
                    self._fill(page, path, gs, marked, _glyph_like(*shape))
                shape = [0, 0]
                if op in _STROKE_OPS and path:
                    xs, ys = [p[0] for p in path], [page.height - p[1] for p in path]
                    page.strokes.append((min(xs) - 1, min(ys) - 1, max(xs) + 1, max(ys) + 1))
                path = []
            elif op == b"Do" and ops:
                self._do(page, xobjects, ops[-1], gs, depth)

    @staticmethod
    def _path(path: list[tuple[float, float]], op: bytes, ops: list,
              ctm: Matrix) -> list[tuple[float, float]]:
        n = _nums(ops)
        if op == b"re" and len(n) >= 4:
            x, y, w, h = n[-4:]
            return path + [apply(ctm, px, py) for px, py in
                           ((x, y), (x + w, y), (x, y + h), (x + w, y + h))]
        if op == b"h":
            return path
        points = list(zip(n[0::2], n[1::2], strict=False))
        return path + [apply(ctm, px, py) for px, py in points]

    def _fill(self, page: _Page, path: list[tuple[float, float]], gs: _GState,
              marked: list[tuple[str, int | None, str | None]], glyph_like: bool) -> None:
        xs, ys = [p[0] for p in path], [page.height - p[1] for p in path]
        self.counter[0] += 1
        page.fills.append(Fill(page.index, (min(xs), min(ys), max(xs), max(ys)), gs.fill,
                               self.counter[0], any(t == "Artifact" for t, _m, _a in marked),
                               glyph_like))

    def _font(self, font_res: dict, name: object) -> _Font | None:
        ref = font_res.get(str(name)) if isinstance(name, Name) else None
        key = (ref.num if isinstance(ref, Ref) else id(ref))
        if key not in self.fonts:
            self.fonts[key] = _load_font(self.f, ref, str(name))
        return self.fonts[key]

    def _space(self, cs_res: dict, name: object) -> str:
        name = str(name)
        if name in ("DeviceGray", "DeviceRGB", "DeviceCMYK", "Pattern"):
            return name
        spec = self.f.resolve(cs_res.get(name))
        if isinstance(spec, list) and spec:
            family = str(self.f.resolve(spec[0]))
            if family == "ICCBased" and len(spec) > 1:
                n = self.f.rdict(spec[1]).get("N")
                return {1: "DeviceGray", 3: "DeviceRGB", 4: "DeviceCMYK"}.get(n, "Unknown")
            if family in ("CalRGB",):
                return "DeviceRGB"
            if family in ("CalGray",):
                return "DeviceGray"
            if family == "Pattern":
                return "Pattern"
        if isinstance(spec, Name):
            return self._space({}, spec)
        return "Unknown"

    @staticmethod
    def _color(space: str, n: list[float]) -> tuple[float, float, float] | None:
        if space == "DeviceGray" and len(n) >= 1:
            return (n[0], n[0], n[0])
        if space == "DeviceRGB" and len(n) >= 3:
            return (n[0], n[1], n[2])
        if space == "DeviceCMYK" and len(n) >= 4:
            return _cmyk(*n[:4])
        return None

    def _show(self, page: _Page, gs: _GState, tm: Matrix, arg: object,
              marked: list[tuple[str, int | None, str | None]]) -> Matrix:
        font = gs.font
        if font is None:
            return tm
        items = arg if isinstance(arg, list) else [arg]
        start = mul(mul((1, 0, 0, 1, 0, gs.ts), tm), gs.ctm)
        scale_h = gs.tz / 100.0
        text: list[str] = []
        unmapped = 0
        tx_total = 0.0
        for item in items:
            if isinstance(item, int | float):
                tx_total -= item / 1000.0 * gs.size * scale_h
                continue
            if not isinstance(item, bytes):
                continue
            for code, char in font.decode(item):
                if char is None:
                    unmapped += 1
                else:
                    text.append(char)
                w = font.widths.get(code, font.default_width) / 1000.0
                if font.type3_matrix:
                    w = font.widths.get(code, 0.0) * font.type3_matrix[0]
                spacing = gs.tc + (gs.tw if (not font.two_byte and code == 32) else 0.0)
                tx_total += (w * gs.size + spacing) * scale_h
        a, b, c, d, _e, _f = start
        x, y = apply(start, 0.0, 0.0)
        size = gs.size * math.hypot(c, d)
        width = tx_total * math.hypot(a, b)
        angle = math.degrees(math.atan2(b, a))
        artifact = any(tag == "Artifact" for tag, _m, _t in marked)
        art_type = next((t for tag, _m, t in reversed(marked) if tag == "Artifact"), None)
        mcid = next((m for _t, m, _a in reversed(marked) if m is not None), None)
        self.counter[0] += 1
        page.runs.append(Run(
            page=page.index, text="".join(text), unmapped=unmapped,
            x=x, y=page.height - y, width=width, size=abs(size), angle=angle,
            font=font.name, color=gs.fill, render_mode=gs.tr,
            artifact=artifact, artifact_type=art_type, mcid=mcid,
            order=self.counter[0],
        ))
        return mul((1, 0, 0, 1, tx_total, 0), tm)

    def _do(self, page: _Page, xobjects: dict, name: object, gs: _GState, depth: int) -> None:
        obj = self.f.resolve(xobjects.get(str(name)))
        if not isinstance(obj, Stream):
            return
        subtype = obj.dict.get("Subtype")
        if subtype == "Image":
            pts = [apply(gs.ctm, x, y) for x, y in ((0, 0), (1, 0), (0, 1), (1, 1))]
            xs, ys = [p[0] for p in pts], [page.height - p[1] for p in pts]
            page.images.append(ImageBox(page.index, (min(xs), min(ys), max(xs), max(ys))))
        elif subtype == "Form":
            if depth >= MAX_FORM_DEPTH:
                self.f.unsupported.append("content: form nesting too deep")
                return
            data = self.f.decode(obj, "content")
            if data is None:
                return
            matrix = _matrix(self.f.resolve(obj.dict.get("Matrix"))) or IDENTITY
            res = self.f.rdict(obj.dict.get("Resources")) or {}
            self.run(page, data, res, mul(matrix, gs.ctm), depth + 1)


# ── document ─────────────────────────────────────────────────────────────


def _pages(f: _File) -> list[tuple[dict, dict, list]]:
    """(page dict, inherited attrs, ...) of the page tree, in order."""
    root = f.rdict(f.trailer.get("Root"))
    out: list[tuple[dict, dict, list]] = []
    seen: set[int] = set()

    def walk(node_ref: object, inherited: dict) -> None:
        if len(out) >= MAX_PAGES:
            return
        if isinstance(node_ref, Ref):
            if node_ref.num in seen:
                return
            seen.add(node_ref.num)
        node = f.rdict(node_ref)
        attrs = dict(inherited)
        for key in ("Resources", "MediaBox", "CropBox", "Rotate"):
            if key in node:
                attrs[key] = node[key]
        if node.get("Type") == "Pages" or "Kids" in node:
            for kid in f.rlist(node.get("Kids")):
                walk(kid, attrs)
        else:
            out.append((node, attrs, []))

    walk(root.get("Pages"), {})
    if len(out) >= MAX_PAGES:
        f.unsupported.append(f"pages: more than {MAX_PAGES}")
    return out


def _page_content(f: _File, page: dict) -> bytes | None:
    contents = f.resolve(page.get("Contents"))
    parts = contents if isinstance(contents, list) else [contents]
    chunks = []
    for part in parts:
        data = f.decode(part, "content")
        if data is None:
            return None
        chunks.append(data)
    data = b"\n".join(chunks)
    if len(data) >= MAX_CONTENT_BYTES:
        f.unsupported.append("content: page too large")
        return None
    return data


def _links(f: _File, page: dict, index: int, height: float) -> list[Link]:
    out = []
    for annot in f.rlist(page.get("Annots")):
        d = f.rdict(annot)
        if d.get("Subtype") != "Link":
            continue
        action = f.rdict(d.get("A"))
        uri = f.resolve(action.get("URI"))
        rect = _nums(f.rlist(d.get("Rect")))
        if uri is None or len(rect) != 4:
            continue
        x0, y0, x1, y1 = rect
        out.append(Link(index, text_string(uri),
                        (min(x0, x1), height - max(y0, y1), max(x0, x1), height - min(y0, y1))))
    return out


def _structure(f: _File, root: dict, mcid_text: dict[tuple[int, int], str],
               page_index: dict[int, int]) -> tuple[StructNode, ...]:
    tree = f.rdict(root.get("StructTreeRoot"))
    if not tree:
        return ()
    role_map = {k: str(f.resolve(v)) for k, v in f.rdict(tree.get("RoleMap")).items()}
    nodes: list[StructNode] = []
    seen: set[int] = set()

    def text_of(kids: object, page: int | None) -> str:
        parts = []
        for kid in (kids if isinstance(kids, list) else [kids]):
            kid_obj = f.resolve(kid)
            if isinstance(kid_obj, int) and page is not None:
                parts.append(mcid_text.get((page, kid_obj), ""))
            elif isinstance(kid_obj, dict):
                if kid_obj.get("Type") == "MCR":
                    pg = kid_obj.get("Pg")
                    p = page_index.get(pg.num) if isinstance(pg, Ref) else page
                    mcid = kid_obj.get("MCID")
                    if p is not None and isinstance(mcid, int):
                        parts.append(mcid_text.get((p, mcid), ""))
                elif "S" in kid_obj:
                    pg = kid_obj.get("Pg")
                    p = page_index.get(pg.num) if isinstance(pg, Ref) else page
                    parts.append(text_of(kid_obj.get("K"), p))
        return "".join(parts)

    def walk(ref: object, depth: int, page: int | None) -> None:
        if len(nodes) >= MAX_STRUCT_NODES or depth > 64:
            return
        if isinstance(ref, Ref):
            if ref.num in seen:
                return
            seen.add(ref.num)
        node = f.resolve(ref)
        if not isinstance(node, dict) or "S" not in node:
            return
        pg = node.get("Pg")
        page = page_index.get(pg.num) if isinstance(pg, Ref) else page
        raw = str(f.resolve(node.get("S")))
        kind = raw
        for _ in range(8):  # role map chains
            if kind not in role_map:
                break
            kind = role_map[kind]
        nodes.append(StructNode(kind, raw, depth, text_of(node.get("K"), page)))
        kids = f.resolve(node.get("K"))
        for kid in (kids if isinstance(kids, list) else [kids]):
            if isinstance(f.resolve(kid), dict) and "S" in f.rdict(kid):
                walk(kid, depth + 1, page)

    kids = f.resolve(tree.get("K"))
    for kid in (kids if isinstance(kids, list) else [kids]):
        walk(kid, 0, None)
    return tuple(nodes)


def read_pdf(pdf: bytes) -> PdfDoc:
    """Read ``pdf``. Raises PdfReadError only when it is not a readable PDF;
    anything partly unreadable is listed in ``unsupported``."""
    try:
        return _read(pdf)
    except PdfReadError:
        raise
    except (ValueError, IndexError, KeyError, TypeError, AttributeError, RecursionError,
            OverflowError, zlib.error) as e:  # damage the reader didn't expect
        raise PdfReadError(f"damaged PDF: {type(e).__name__}: {e}") from e


def _read(pdf: bytes) -> PdfDoc:
    f = _File(pdf)
    root = f.rdict(f.trailer.get("Root"))
    if not root:
        raise PdfReadError("no document catalog")
    fonts: dict[int, _Font] = {}
    counter = [0]
    interp = _Interpreter(f, fonts, counter)
    pages: list[PageInfo] = []
    mcid_text: dict[tuple[int, int], str] = {}
    for index, (page, attrs, _) in enumerate(_pages(f)):
        box = _nums(f.rlist(attrs.get("MediaBox"))) or [0, 0, 612, 792]
        x0, y0, x1, y1 = (box + [0, 0, 612, 792])[:4]
        width, height = abs(x1 - x0), abs(y1 - y0)
        state = _Page(index, height + min(y0, y1))
        data = _page_content(f, page)
        if data is not None:
            try:
                interp.run(state, data, f.rdict(attrs.get("Resources")),
                           (1, 0, 0, 1, -min(x0, x1), 0))
            except (RecursionError, ValueError, IndexError, TypeError) as e:
                f.unsupported.append(f"content: {type(e).__name__}")
        for run in state.runs:
            if run.mcid is not None:
                key = (index, run.mcid)
                mcid_text[key] = mcid_text.get(key, "") + run.text
        pages.append(PageInfo(index, width, height, tuple(state.runs),
                              tuple(_links(f, page, index, height)), tuple(state.images),
                              tuple(state.fills), tuple(state.strokes)))
    page_index = _page_numbers(f)
    info = {k: text_string(f.resolve(v)) for k, v in f.rdict(f.trailer.get("Info")).items()
            if isinstance(f.resolve(v), bytes | str)}
    lang = f.resolve(root.get("Lang"))
    structure = _structure(f, root, mcid_text, page_index)
    mark_info = f.rdict(root.get("MarkInfo"))
    return PdfDoc(
        pages=tuple(pages),
        fonts=tuple(FontInfo(ft.name, ft.subtype, ft.embedded, ft.to_unicode is not None)
                    for ft in fonts.values()),
        info=info,
        lang=text_string(lang) if lang is not None else None,
        tagged=bool(mark_info.get("Marked")) or bool(structure),
        structure=structure,
        unsupported=tuple(dict.fromkeys(f.unsupported)),
    )


def _page_numbers(f: _File) -> dict[int, int]:
    """Object number of each page -> its index."""
    root = f.rdict(f.trailer.get("Root"))
    out: dict[int, int] = {}
    seen: set[int] = set()

    def walk(ref: object) -> None:
        if len(out) >= MAX_PAGES or not isinstance(ref, Ref) or ref.num in seen:
            return
        seen.add(ref.num)
        node = f.rdict(ref)
        if "Kids" in node:
            for kid in f.rlist(node.get("Kids")):
                walk(kid)
        else:
            out[ref.num] = len(out)

    walk(root.get("Pages"))
    return out
