"""Small HTTP helpers shared by the provider modules (no I/O)."""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from ats_online.strategies._base import (
    MULTIPART_FILE_NAME, HttpRequest, HttpResponse, PartInfo, StrategyError,
)

JSON_HEADERS = (("Accept", "application/json"),)


def multipart(fields: dict[str, str], pdf: bytes, file_field: str = "file"
              ) -> tuple[bytes, tuple[PartInfo, ...], str]:
    """A multipart/form-data body: text ``fields``, then the PDF as resume.pdf."""
    boundary = "resumegen-" + secrets.token_hex(16)
    chunks: list[bytes] = []
    parts: list[PartInfo] = []
    for name, value in fields.items():
        data = value.encode("utf-8")
        chunks += [f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
                   .encode(), data, b"\r\n"]
        parts.append(PartInfo(name, "text/plain", len(data), value))
    chunks += [f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; '
               f'filename="{MULTIPART_FILE_NAME}"\r\nContent-Type: application/pdf\r\n\r\n'
               .encode(), pdf, b"\r\n", f"--{boundary}--\r\n".encode()]
    parts.append(PartInfo(file_field, "application/pdf", len(pdf)))
    return b"".join(chunks), tuple(parts), f"multipart/form-data; boundary={boundary}"


def bearer(key: str) -> tuple[str, str]:
    if not key or any(c in key for c in "\r\n"):
        raise StrategyError("The API key is missing or has a line break.")
    return ("Authorization", f"Bearer {key}")


def post_json(url: str, key: str, data: dict) -> HttpRequest:
    body = json.dumps(data).encode("utf-8")
    return HttpRequest("POST", url, (*JSON_HEADERS, bearer(key),
                                     ("Content-Type", "application/json")), body,
                       (PartInfo("json", "application/json", len(body), body.decode()),))


def read_json(response: HttpResponse, what: str) -> object:
    if not 200 <= response.status < 300:
        raise StrategyError(f"{what}: HTTP {response.status}: "
                            f"{response.body[:300].decode('utf-8', 'replace')}")
    try:
        return json.loads(response.body.decode("utf-8"))
    except ValueError as e:
        raise StrategyError(f"{what}: the response is not JSON ({e}).") from None


@dataclass(frozen=True)
class Step:
    """One call of a check. ``request`` is fixed, or built from the previous
    responses (e.g. Eden AI's parse call needs the uploaded file's id)."""

    label: str
    request: HttpRequest | Callable[[list[HttpResponse]], HttpRequest]
    cleanup: bool = False  # runs even when a previous step failed (deletes uploads)
    sends_resume: bool = False  # the PDF goes out in this call
    # A request built from previous responses, shown on the review page as
    # this (a placeholder for the value it will take from them).
    preview: HttpRequest | None = None

    def shown(self) -> HttpRequest:
        """The request as the review page shows it (and the leak scan searches)."""
        if isinstance(self.request, HttpRequest):
            return self.request
        if self.preview is None:
            raise StrategyError(f"'{self.label}' has no preview to review.")
        return self.preview


Steps = Iterator[Step] | list[Step]
