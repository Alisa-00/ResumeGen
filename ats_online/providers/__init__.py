"""
ats_online/providers/
Request builders of the built-in providers (ats_online/accounts.py), one
module per provider: whatever the provider needs (multipart, JSON, several
calls to its own host). No I/O: ats_online/transport.py sends. Reading the
responses into findings is added once real responses of the synthetic sample
(tools/online_trial.py) have been looked at.

Each module exposes ``steps(account, pdf, base=None) -> Steps``: the calls of
one check, in order. ``base`` replaces the provider's https host (loopback
tests only).
"""

from __future__ import annotations

from ats_online.providers import affinda, edenai

PROVIDERS = {"affinda": affinda, "edenai": edenai}
