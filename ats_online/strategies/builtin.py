"""
ats_online/strategies/builtin.py
The built-in providers that "Check online…" can use: their account
(ats_online/accounts.py) becomes a Provider (ats_online/config.py:
builtin_providers) whose strategy is here. One call per check (the review
page shows that one request, Send sends it).

- Affinda: the PDF to its Resume Parser
  (ats_online/providers/affinda.py), its reading compared with what was sent
  (ats_online/compare.py).

Eden AI needs three calls (upload, parse, delete) and is not here yet. No I/O.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ats_online import providers
from ats_online.accounts import ACCOUNTS
from ats_online.strategies._base import HttpRequest, HttpResponse, Payload, RemoteIssue, StrategyError

if TYPE_CHECKING:
    from ats_online.compare import Compared
    from ats_online.config import Provider


class AffindaStrategy:
    id = "affinda"
    title = "Affinda (built-in)"

    def sends(self, options: dict) -> frozenset[str]:
        return frozenset({"pdf"})

    def validate_options(self, options: dict) -> list[str]:
        return ACCOUNTS["affinda"].problems({**options, "enabled": True, "api_key": "-"})

    @staticmethod
    def _account(provider: Provider) -> dict:
        return {**provider.options, "api_key": provider.api_key}

    def build_request(self, provider: Provider, payload: Payload) -> HttpRequest:
        return providers.affinda.upload_request(self._account(provider), payload.pdf,
                                                url=provider.url)

    def compare(self, provider: Provider, payload: Payload,
                response: HttpResponse) -> Compared:
        from ats_online.compare import compare_read
        from ats_online.providers._http import read_json

        body = read_json(response, provider.name)
        try:
            parsed = providers.affinda.read(body)
        except ValueError as e:
            raise StrategyError(str(e)) from None
        return compare_read(parsed, payload.truth, provider.name)

    def parse_response(self, provider: Provider, payload: Payload,
                       response: HttpResponse) -> list[RemoteIssue]:
        return list(self.compare(provider, payload, response).issues)
