"""
ats_online/strategies/_base.py
What a provider strategy works with (docs/plans/ats-online.md §5.1). A
strategy builds the provider's request from a Payload (or, with
``build_steps``, its few calls to its own host: providers/_http.py Step) and
reads the response into RemoteIssues. Strategies never do I/O (no network,
no files): transport.py sends, and only after the user confirmed.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from ats.model import Location, Severity
from ats.truth import Truth

if TYPE_CHECKING:
    from ats_online.config import Provider

# Always redacted on the review page and never searched by the leak scan.
AUTH_HEADERS = frozenset({"authorization", "proxy-authorization", "x-api-key", "api-key",
                          "x-auth-token", "cookie"})
MULTIPART_FILE_NAME = "resume.pdf"  # never the application's file name


class StrategyError(ValueError):
    """A strategy could not build the request or read the response."""


@dataclass(frozen=True)
class Payload:
    pdf: bytes  # the outgoing PDF
    text: str  # its extracted text
    view: dict  # whitelisted, anonymized view model (no uids, ids or style)
    truth: Truth  # what an ATS should extract from the outgoing resume


@dataclass(frozen=True)
class PartInfo:
    name: str
    content_type: str
    size: int
    preview: str = ""  # a text part's content ("" for binary)


@dataclass(frozen=True)
class HttpRequest:
    """One request, exactly as it will be sent. Frozen: the review page shows
    this object, and Send sends this same object."""

    method: str
    url: str
    headers: tuple[tuple[str, str], ...]
    body: bytes
    parts: tuple[PartInfo, ...] = ()
    secret_headers: frozenset[str] = frozenset()  # lower-case names

    def secret_names(self) -> frozenset[str]:
        return self.secret_headers | AUTH_HEADERS

    def shown_headers(self) -> list[tuple[str, str]]:
        """Headers for display: secret values redacted."""
        secret = self.secret_names()
        return [(n, "•••••• (hidden)" if n.lower() in secret else v) for n, v in self.headers]

    @property
    def body_sha256(self) -> str:
        return hashlib.sha256(self.body).hexdigest()

    @property
    def short_hash(self) -> str:
        return self.body_sha256[:12]


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: tuple[tuple[str, str], ...]
    body: bytes


@dataclass(frozen=True)
class RemoteIssue:
    code: str
    severity: Severity
    title: str
    message: str
    hint: str
    location: Location | None = None
    tokens: tuple[str, ...] = ()  # outgoing words the issue is about (artifact filter)


class Strategy(Protocol):
    id: str
    title: str

    def sends(self, options: dict) -> frozenset[str]:
        """What the provider receives: a subset of {"pdf", "text", "view"}."""

    def validate_options(self, options: dict) -> list[str]:
        """Problems with ``options`` ([] when valid)."""

    def build_request(self, provider: Provider, payload: Payload) -> HttpRequest:
        """The call that carries the resume. A strategy with several calls
        also has ``build_steps(provider, payload) -> list[Step]``."""

    def parse_response(self, provider: Provider, payload: Payload,
                       response: HttpResponse) -> list[RemoteIssue]: ...
