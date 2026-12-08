"""
ats_online/transport.py
The ONLY module of the online checks that touches the network
(docs/plans/ats-online.md §2, §8). It sends one already-built, already-
reviewed request (strategies/_base.py HttpRequest) and reads its response.

- A CallBudget allows exactly one call; a second raises (a programming error).
- No redirect is followed (a 3xx is an error naming the target), no cookies,
  no retries, a fresh opener (and connection) per call.
- https:// only, except http:// to localhost / 127.0.0.1 / ::1 (tests),
  checked again here. TLS verification is the default and never disabled.
- The response is read up to MAX_RESPONSE_BYTES; a longer one is an error.
  Non-2xx statuses are returned: the strategy decides what they mean.
- A generic "User-Agent: ResumeGen" and no other identifying header.
- If the environment sets a proxy (HTTPS_PROXY), urllib sends through it:
  still one request. The review page says so (config.proxy_note()). Loopback URLs
  never go through a proxy.
- "Connection: close" is set by urllib itself (one connection per call).
Imported only when the user presses Send (ui/ats/online_dialog.py), so
starting the app never loads a network module for this feature.
"""

from __future__ import annotations

import http.client
import ssl
import threading
import urllib.error
import urllib.request

from ats_online.config import LOOPBACK, url_host, url_problem
from ats_online.strategies._base import HttpRequest, HttpResponse

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
DEFAULT_TIMEOUT_S = 30.0
USER_AGENT = "ResumeGen"


class TransportError(Exception):
    """The request could not be sent or its response not read."""


class CallBudget:
    """Allows exactly ``calls`` network calls (one per provider per check)."""

    def __init__(self, calls: int = 1):
        self._left = calls
        self._lock = threading.Lock()

    @property
    def left(self) -> int:
        return self._left

    def spend(self) -> None:
        with self._lock:
            if self._left <= 0:
                raise RuntimeError("call budget exhausted: a provider gets one request per check")
            self._left -= 1


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None  # urllib then raises HTTPError with the 3xx status


def _read(stream) -> bytes:
    data = stream.read(MAX_RESPONSE_BYTES + 1)
    if len(data) > MAX_RESPONSE_BYTES:
        raise TransportError(f"The response is larger than {MAX_RESPONSE_BYTES // 1024} KiB.")
    return data


def send(request: HttpRequest, budget: CallBudget,
         timeout: float = DEFAULT_TIMEOUT_S) -> HttpResponse:
    """Send ``request`` (one call from ``budget``) and read the response."""
    if problem := url_problem(request.url):
        raise TransportError(problem)
    budget.spend()
    handlers: list = [_NoRedirect(),
                      urllib.request.HTTPSHandler(context=ssl.create_default_context())]
    if url_host(request.url).lower() in LOOPBACK:
        handlers.append(urllib.request.ProxyHandler({}))  # loopback never goes via a proxy
    opener = urllib.request.build_opener(*handlers)
    opener.addheaders = []  # no default "Python-urllib" User-Agent
    headers = dict(request.headers)
    if not any(k.lower() == "user-agent" for k in headers):
        headers["User-Agent"] = USER_AGENT
    req = urllib.request.Request(request.url, data=request.body if request.method != "GET"
                                 else None, headers=headers, method=request.method)
    try:
        with opener.open(req, timeout=timeout) as resp:
            return HttpResponse(resp.status, tuple(resp.headers.items()), _read(resp))
    except urllib.error.HTTPError as e:
        if 300 <= e.code < 400:
            target = e.headers.get("Location", "another address") if e.headers else "?"
            raise TransportError(f"The provider redirected to {target}; not followed.") from None
        try:
            body = _read(e)
        finally:
            e.close()
        return HttpResponse(e.code, tuple((e.headers or {}).items()), body)
    except TransportError:
        raise
    except (urllib.error.URLError, TimeoutError, ssl.SSLError, http.client.HTTPException,
            OSError, ValueError) as e:
        reason = getattr(e, "reason", None) or e
        raise TransportError(f"The request failed: {reason}") from None
