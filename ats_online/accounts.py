"""
ats_online/accounts.py
The built-in online ATS providers and the account settings each one needs
(Settings → Online checker). Values live in ~/.resumegen_ats_online.json
(ats_online/config.py: mode 0600, never synced, never sent anywhere but to
the provider's own host). Qt-free, no I/O.

Each provider's requests are built, and its responses read, in
ats_online/providers/<id>.py. An enabled, complete account is offered by
"Check online…" in the resume and template editors (ats_online/config.py:
builtin_providers); tools/online_trial.py uses the same accounts.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

SECRET, TEXT, CHOICE = "secret", "text", "choice"


@dataclass(frozen=True)
class AccountField:
    key: str
    label: str
    kind: str  # SECRET (password field, never shown in full), TEXT or CHOICE
    choices: tuple[tuple[str, str], ...] = ()  # (value, label); CHOICE only
    default: str = ""
    required: bool = True
    pattern: str = ""  # TEXT: full-match regex
    editable: bool = False  # CHOICE: other values allowed (still matching ``pattern``)
    help: str = ""


@dataclass(frozen=True)
class AccountSpec:
    id: str
    name: str
    fields: tuple[AccountField, ...]
    signup_url: str
    notes: str  # shown under the provider's settings

    def field(self, key: str) -> AccountField | None:
        return next((f for f in self.fields if f.key == key), None)

    def defaults(self) -> dict:
        return {"enabled": False, **{f.key: f.default for f in self.fields}}

    def problems(self, values: dict) -> list[str]:
        """What is wrong with ``values`` (only checked for an enabled account)."""
        if not values.get("enabled"):
            return []
        values = {**self.defaults(), **values}  # a missing key takes its default
        out = []
        for f in self.fields:
            value = values.get(f.key, "")
            if not isinstance(value, str):
                out.append(f"{f.label}: not text.")
                continue
            if "\n" in value or "\r" in value:
                out.append(f"{f.label}: has a line break.")
            elif not value.strip():
                if f.required:
                    out.append(f"{f.label} is required.")
            elif f.kind == CHOICE and not f.editable and value not in dict(f.choices):
                out.append(f"{f.label}: '{value}' is not one of the choices.")
            elif f.pattern and not re.fullmatch(f.pattern, value):
                out.append(f"{f.label}: '{value}' is not valid.")
        return out

    def ready(self, values: dict) -> bool:
        return bool(values.get("enabled")) and not self.problems(values)


AFFINDA_REGIONS = (
    ("api.affinda.com", "AU / Global  (you log in at app.affinda.com)"),
    ("api.us1.affinda.com", "US  (app.us1.affinda.com)"),
    ("api.eu1.affinda.com", "EU  (app.eu1.affinda.com)"),
)
EDENAI_MODELS = (
    ("affinda", "Affinda"),
    ("extracta", "Extracta"),
    ("klippa", "Klippa"),
    ("openai", "OpenAI"),
)

AFFINDA = AccountSpec(
    id="affinda", name="Affinda",
    fields=(
        AccountField("region", "Region", CHOICE, AFFINDA_REGIONS, default="api.affinda.com",
                     help="The instance your account is on (the app address you log in "
                          "at): an API key only works there. All three answer; EU tried with a resume."),
        AccountField("api_key", "API key", SECRET,
                     help="Your Affinda Resume Parser API key."),
    ),
    signup_url="https://app.affinda.com/auth/register",
    notes="Resume Parser: one call per check, only the anonymized PDF; nothing to set "
          "up in the Affinda app.",
)

EDENAI = AccountSpec(
    id="edenai", name="Eden AI",
    fields=(
        AccountField("api_key", "API key", SECRET,
                     help="app.edenai.run → API Keys. A Sandbox key is free and returns "
                          "mock data in the real format."),
        AccountField("model", "Parser", CHOICE, EDENAI_MODELS, default="affinda",
                     editable=True, pattern=r"[a-z0-9_-]{1,40}(/[A-Za-z0-9._-]{1,60})?",
                     help="The parser Eden AI runs: ocr/resume_parser/<parser>. "
                          "Tried with the sample: affinda, extracta, klippa, openai."),
    ),
    signup_url="https://app.edenai.run/",
    notes="Three calls to api.edenai.run per check: upload the anonymized PDF (kept 1 "
          "day at most), parse it, delete it (also when the parse failed). A real key is billed per parse (Affinda via Eden AI ≈ "
          "$0.07 per file).",
)

ACCOUNTS: dict[str, AccountSpec] = {s.id: s for s in (AFFINDA, EDENAI)}


def clean(spec: AccountSpec, raw: object) -> dict:
    """``raw`` (from the file) reduced to the spec's keys with the right types;
    missing or wrong values become the defaults."""
    values = spec.defaults()
    if not isinstance(raw, dict):
        return values
    if isinstance(raw.get("enabled"), bool):
        values["enabled"] = raw["enabled"]
    for f in spec.fields:
        if isinstance(raw.get(f.key), str):
            values[f.key] = raw[f.key]
    return values


def masked(key: str) -> str:
    """An API key for display: never more than its last 4 characters."""
    if not key:
        return "no API key"
    return "API key ••••" + key[-4:] if len(key) >= 12 else "API key ••••"
