"""
ats_online/config.py
Per-machine settings of the online ATS checks: ~/.resumegen_ats_online.json
(docs/plans/ats-online.md §6). Never in app_settings, which is inside the
synced database. Off by default.

- Loading never creates the file; it is written only when the user saves
  the settings (atomically, mode 0600 before the replace: it holds API keys).
- A missing or damaged file gives the defaults; unknown keys are dropped
  (a "providers" list from older versions too: there are no user-defined
  providers), values of the wrong type fall back to the default, an account
  with a problem is turned off and listed in ``OnlineConfig.problems``.
- A URL the transport calls must be https://; plain http:// only for
  localhost, 127.0.0.1 and ::1 (tests). No credentials in the URL.
- API keys are never logged and never shown in full.
- ``accounts``: the built-in providers' account settings (ats_online/
  accounts.py), one dict per provider id; unknown ids and keys are dropped.
- ``field_rules``: the user's changes to how each resume field is anonymized
  (anonymize.FIELD_RULES, Settings → Online checker → Anonymizer); only
  entries that differ from the defaults are kept, unknown ones dropped.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from ats_online.accounts import ACCOUNTS, clean
from ats_online.anonymize import field_rules, rule_changes

CONFIG_PATH = Path.home() / ".resumegen_ats_online.json"
LOOPBACK = frozenset({"localhost", "127.0.0.1", "[::1]"})
_URL = re.compile(r"^(?P<scheme>[A-Za-z]+)://(?P<host>\[::1\]|[A-Za-z0-9.-]+)"
                  r"(?::(?P<port>\d{1,5}))?(?P<rest>[/?#][^\s]*)?$")
PROXY_VARS = ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy", "HTTP_PROXY",
              "http_proxy")


def proxy_note() -> str:
    """A sentence for the review page when a proxy variable is set, else ""."""
    found = [v for v in PROXY_VARS if os.environ.get(v)]
    if not found:
        return ""
    return (f"A proxy is configured ({found[0]}): the requests go through it "
            "(still one request per provider).")


def url_problem(url: object) -> str | None:
    """Why ``url`` may not be used for a provider, or None."""
    if not isinstance(url, str) or not url.strip():
        return "The URL is empty."
    match = _URL.match(url.strip())
    if not match:
        return "The URL must look like https://host/path (no user name or password in it)."
    scheme, host = match.group("scheme").lower(), match.group("host").lower()
    if match.group("port") and not 0 < int(match.group("port")) < 65536:
        return "The port is not valid."
    if scheme == "https":
        return None
    if scheme == "http" and host in LOOPBACK:
        return None
    return "The URL must use https:// (plain http:// only for localhost)."


def url_host(url: str) -> str:
    match = _URL.match(url.strip())
    return match.group("host") if match else ""


@dataclass
class Provider:
    """A built-in provider ready for "Check online…": its account turned into
    what a strategy needs (OnlineConfig.builtin_providers)."""

    id: str
    name: str
    url: str
    strategy: str
    enabled: bool = True
    api_key: str = ""
    options: dict = field(default_factory=dict)

    @property
    def host(self) -> str:
        return url_host(self.url)


@dataclass
class OnlineConfig:
    enabled: bool = False
    last_selection: list[str] = field(default_factory=list)
    accounts: dict[str, dict] = field(default_factory=dict)  # built-in, by provider id
    field_rules: dict[str, dict[str, str]] = field(default_factory=dict)  # changes only
    # "Run all online checks": every ready provider, also ones set up later.
    select_all: bool = False
    problems: list[str] = field(default_factory=list, compare=False)  # from load

    def account(self, provider_id: str) -> dict:
        """The account values of a built-in provider (defaults if none saved)."""
        spec = ACCOUNTS[provider_id]
        return clean(spec, self.accounts.get(provider_id))

    def rules(self) -> dict[str, dict[str, str]]:
        """Every field's anonymizer rule: the defaults with the user's changes."""
        return field_rules(self.field_rules)

    def ready_accounts(self) -> list[str]:
        """Ids of the built-in providers that are enabled and fully set up."""
        return [pid for pid, spec in ACCOUNTS.items() if spec.ready(self.account(pid))]

    def builtin_providers(self) -> list[Provider]:
        """The ready built-in accounts that "Check online…" can use, as
        Providers (Affinda: one call; Eden AI: upload, parse, delete)."""
        from ats_online.providers import affinda, edenai

        out = []
        ready = self.ready_accounts()
        for pid in ready:
            account = self.account(pid)
            options = {k: v for k, v in account.items() if k not in ("enabled", "api_key")}
            if pid == "affinda":
                out.append(Provider("affinda", ACCOUNTS["affinda"].name,
                                    affinda.endpoint(account), "affinda", True,
                                    account["api_key"], options))
            elif pid == "edenai":
                model = dict(ACCOUNTS["edenai"].field("model").choices).get(
                    account["model"], account["model"])
                out.append(Provider("edenai", f"{ACCOUNTS['edenai'].name} ({model})",
                                    edenai.HOST + edenai.UPLOAD_PATH, "edenai", True,
                                    account["api_key"], options))
        return out

    def enabled_providers(self) -> list[Provider]:
        """The providers "Check online…" offers: the ready built-in accounts."""
        return self.builtin_providers()

    def is_active(self) -> bool:
        """Checks are on and at least one provider can be selected."""
        return self.enabled and bool(self.enabled_providers())

    def provider(self, provider_id: str) -> Provider | None:
        return next((p for p in self.enabled_providers() if p.id == provider_id), None)

    # ── file ──────────────────────────────────────────────────────────

    @classmethod
    def load(cls, path: Path | None = None) -> OnlineConfig:
        """The settings, or the defaults. Never writes."""
        path = path or CONFIG_PATH
        data: object = {}
        try:
            if path.exists():
                data = json.loads(path.read_text(encoding="utf-8") or "{}")
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        cfg = cls()
        if isinstance(data.get("enabled"), bool):
            cfg.enabled = data["enabled"]
        raw_accounts = data.get("accounts") if isinstance(data.get("accounts"), dict) else {}
        for pid, spec in ACCOUNTS.items():
            if pid in raw_accounts:
                cfg.accounts[pid] = clean(spec, raw_accounts[pid])
                if problems := spec.problems(cfg.accounts[pid]):
                    cfg.accounts[pid]["enabled"] = False
                    cfg.problems.append(f"{spec.name} turned off: {problems[0]}")
        if isinstance(data.get("field_rules"), dict):
            cfg.field_rules = rule_changes(data["field_rules"])
        cfg.select_all = data.get("select_all") is True
        selection = data.get("last_selection")
        if isinstance(selection, list):
            cfg.last_selection = [s for s in selection if isinstance(s, str) and s in ACCOUNTS]
        return cfg

    def save(self, path: Path | None = None) -> None:
        """Write the settings (raises ValueError if an account is invalid)."""
        accounts = {}
        for pid, values in self.accounts.items():
            spec = ACCOUNTS.get(pid)
            if spec is None:
                continue
            values = clean(spec, values)
            if problems := spec.problems(values):
                raise ValueError(f"{spec.name}: {problems[0]}")
            accounts[pid] = values
        path = path or CONFIG_PATH
        data = {"enabled": self.enabled, "accounts": accounts,
                "field_rules": rule_changes(self.field_rules),
                "last_selection": [s for s in self.last_selection if s in ACCOUNTS],
                "select_all": self.select_all}
        tmp = path.with_suffix(path.suffix + ".tmp")
        # API keys: created owner-only, so the file is never readable by others.
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, indent=2))
        try:
            os.chmod(tmp, 0o600)  # an existing .tmp keeps its old mode otherwise
        except OSError:
            pass
        tmp.replace(path)
