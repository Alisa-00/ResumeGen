"""
ats_online/strategies/
Provider strategies, registered by id (like ats/rules/__init__.py): one per
built-in provider, written for that provider's API (builtin.py). Only
in-repo modules: no code is loaded from outside the repository, and there
are no user-defined providers. To add one, read docs/plans/ats-online.md
§5.5 first.
"""

from __future__ import annotations

from ats_online.strategies._base import (
    HttpRequest, HttpResponse, PartInfo, Payload, RemoteIssue, Strategy, StrategyError,
)
from ats_online.strategies.builtin import AffindaStrategy, EdenAiStrategy  # noqa: E402

STRATEGIES: dict[str, Strategy] = {s.id: s for s in (AffindaStrategy(), EdenAiStrategy())}

__all__ = ["STRATEGIES", "HttpRequest", "HttpResponse", "PartInfo", "Payload", "RemoteIssue",
           "Strategy", "StrategyError"]
