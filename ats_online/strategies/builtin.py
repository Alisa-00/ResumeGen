"""
ats_online/strategies/builtin.py
The built-in providers that "Check online…" can use: their account
(ats_online/accounts.py) becomes a Provider (ats_online/config.py:
builtin_providers) whose strategy is here. The review page shows every call
of a check; Send sends them (ats_online/run.py send_steps).

- Affinda: one call, the PDF to its Resume Parser
  (ats_online/providers/affinda.py).
- Eden AI: three calls to api.edenai.run (ats_online/providers/edenai.py):
  upload the PDF, parse it with the account's parser, delete the upload.

Both readings are compared with what was sent (ats_online/compare.py). No I/O.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ats_online import providers
from ats_online.accounts import ACCOUNTS
from ats_online.strategies._base import (
    HttpRequest, HttpResponse, Payload, RemoteIssue, StrategyError,
)

if TYPE_CHECKING:
    from ats.parsed import ParsedResume
    from ats_online.compare import Compared
    from ats_online.config import Provider
    from ats_online.providers._http import Step


class _Builtin:
    """What the built-in strategies share: the account, the comparison."""

    id = ""
    title = ""

    def sends(self, options: dict) -> frozenset[str]:
        return frozenset({"pdf"})

    def validate_options(self, options: dict) -> list[str]:
        return ACCOUNTS[self.id].problems({**options, "enabled": True, "api_key": "-"})

    @staticmethod
    def _account(provider: Provider) -> dict:
        return {**provider.options, "api_key": provider.api_key}

    def read(self, body: object) -> ParsedResume:
        raise NotImplementedError

    def compare(self, provider: Provider, payload: Payload,
                response: HttpResponse) -> Compared:
        from ats_online.compare import compare_read
        from ats_online.providers._http import read_json

        body = read_json(response, provider.name)
        try:
            parsed = self.read(body)
        except ValueError as e:
            raise StrategyError(str(e)) from None
        return compare_read(parsed, payload.truth, provider.name)

    def parse_response(self, provider: Provider, payload: Payload,
                       response: HttpResponse) -> list[RemoteIssue]:
        return list(self.compare(provider, payload, response).issues)


class AffindaStrategy(_Builtin):
    id = "affinda"
    title = "Affinda (built-in)"

    def build_request(self, provider: Provider, payload: Payload) -> HttpRequest:
        return providers.affinda.upload_request(self._account(provider), payload.pdf,
                                                url=provider.url)

    def read(self, body: object) -> ParsedResume:
        return providers.affinda.read(body)


class EdenAiStrategy(_Builtin):
    id = "edenai"
    title = "Eden AI (built-in)"

    @staticmethod
    def _base(provider: Provider) -> str:
        """The scheme + host the calls go to (Provider.url is the upload's URL)."""
        path = providers.edenai.UPLOAD_PATH
        if not provider.url.endswith(path):
            raise StrategyError(f"Eden AI: the upload URL must end with {path}.")
        return provider.url[:-len(path)]

    def build_steps(self, provider: Provider, payload: Payload) -> list[Step]:
        return providers.edenai.steps(self._account(provider), payload.pdf,
                                      self._base(provider))

    def build_request(self, provider: Provider, payload: Payload) -> HttpRequest:
        """The call that carries the resume (the upload)."""
        return self.build_steps(provider, payload)[0].request  # type: ignore[return-value]

    def read(self, body: object) -> ParsedResume:
        return providers.edenai.read(body)
