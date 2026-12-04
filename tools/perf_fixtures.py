"""
tools/perf_fixtures.py
Deterministic, fully synthetic resume databases for benchmarks and PDF tests.

No real user data: every string comes from a seeded RNG over a fixed word list.
Built through the public Database API so fixtures track schema changes.

    fx = build_fixture(Path(tmpdir) / "typical.db", "typical")
    pdf = generate_resume_pdf_for_app(fx.db_path, fx.profile_id, **fx.gen_kwargs)
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from pathlib import Path

from db.database import Database

SIZES: dict[str, dict[str, int]] = {
    # ~1 page
    "typical": dict(jobs=3, bullets=4, projects=2, keywords=12, education=1),
    # 2-3 pages
    "large": dict(jobs=8, bullets=8, projects=6, keywords=60, education=3),
}

SECTION_ORDER = [
    "contact", "summary", "experience", "education",
    "languages", "projects", "keywords",
]

_WORDS = (
    "designed built led migrated scaled reduced improved automated shipped "
    "platform service pipeline latency throughput reliability customers "
    "distributed caching database queries dashboards metrics observability "
    "onboarding mentoring roadmap stakeholders api integration billing search "
    "ranking experiments rollout incident on-call cost savings infrastructure "
    "kubernetes terraform python rust typescript postgres kafka redis "
    "naïve café résumé coöperation 40% 3× 120ms 99.95% uptime"
).split()
_ORGS = ["Northwind", "Contoso", "Fabrikam", "Initech", "Globex", "Umbrella",
         "Hooli", "Vandelay", "Stark Labs", "Wayne Systems"]
_TITLES = ["Senior Software Engineer", "Staff Engineer", "Backend Engineer",
           "Platform Engineer", "Tech Lead", "Software Engineer II"]
_CITIES = ["Berlin", "Lisbon", "Toronto", "Remote", "Austin", "Dublin"]


@dataclass
class Fixture:
    db_path: Path
    profile_id: int
    gen_kwargs: dict
    # Strings that must appear in the PDF text, in document order.
    expected_in_order: list[str] = field(default_factory=list)
    expected_links: list[str] = field(default_factory=list)


def _sentence(rng: random.Random, lo: int, hi: int) -> str:
    words = [rng.choice(_WORDS) for _ in range(rng.randint(lo, hi))]
    return " ".join(words).capitalize() + "."


def build_fixture(db_path: Path, size: str = "typical",
                  font_family: str = "Noto Sans") -> Fixture:
    if db_path.exists():
        raise FileExistsError(f"fixture DB already exists: {db_path}")
    spec = SIZES[size]
    rng = random.Random(f"resumegen-{size}")
    db = Database(db_path)
    db.connect()
    try:
        return _populate(db, db_path, spec, rng, font_family)
    finally:
        db.close()


def _populate(db: Database, db_path: Path, spec: dict, rng: random.Random,
              font_family: str) -> Fixture:
    expected: list[str] = []
    links: list[str] = []

    contact_id = db.upsert_contact("Alex Example", "alex@example.com",
                                   "+1 555 0100", "Lisbon, PT")
    for label, url in [("GitHub", "https://github.com/example"),
                       ("Portfolio", "https://example.com")]:
        db.add_contact_website(contact_id, label, url)
        links.append(url)
    links.append("mailto:alex@example.com")
    expected.append("ALEX EXAMPLE")

    kw_ids = [db.add_keyword(f"Skill{i:02d}") for i in range(spec["keywords"])]
    summary = _sentence(rng, 22, 30)
    profile_id = db.upsert_profile("Bench profile", summary)
    db.set_profile_keywords(profile_id, kw_ids)
    expected.append(summary[:40])

    exp_ids, bullets_map = [], {}
    for j in range(spec["jobs"]):
        org = _ORGS[j % len(_ORGS)]
        website = f"https://{org.lower().replace(' ', '')}.example.com" if j % 2 == 0 else ""
        exp_id = db.upsert_work_experience(
            org, _TITLES[j % len(_TITLES)], _sentence(rng, 5, 9), website,
            _CITIES[j % len(_CITIES)], j == 0,
            f"{2024 - 2 * j}-03-01", None if j == 0 else f"{2026 - 2 * j}-01-31",
        )
        if website:
            links.append(website)
        expected.append(_TITLES[j % len(_TITLES)])
        bp_ids = []
        for b in range(spec["bullets"]):
            text = _sentence(rng, 9, 15)
            bp_id = db.upsert_bullet_point(exp_id, text, sort_order=b)
            db.set_bullet_point_keywords(bp_id, rng.sample(kw_ids, 3))
            bp_ids.append(bp_id)
            expected.append(text[:40])
        exp_ids.append(exp_id)
        bullets_map[exp_id] = bp_ids

    edu_ids = []
    for e in range(spec["education"]):
        edu_ids.append(db.upsert_education(
            ["MSc", "BSc", "Certificate"][e % 3], f"University {e + 1}",
            f"https://uni{e + 1}.example.edu", "Porto", "Computer Science", "",
            False, f"{2012 - 4 * e}-09-01", f"{2014 - 4 * e}-06-30",
        ))
        expected.append(f"University {e + 1}")

    languages = [("English", "Native"), ("Portuguese", "C1"), ("German", "B2")]
    for i, (name, level) in enumerate(languages):
        db.upsert_language(name, level, sort_order=i)
    expected.append("English - Native")

    prj_ids = []
    for p in range(spec["projects"]):
        link = f"https://github.com/example/project-{p}"
        prj_id = db.upsert_project(f"Project {p}", link, f"{2020 + p}-01-01",
                                   None, True, _sentence(rng, 12, 18))
        db.set_project_keywords(prj_id, rng.sample(kw_ids, 2))
        prj_ids.append(prj_id)
        links.append(link)
        expected.append(f"Project {p}")
    expected.append("Skill00")

    tmpl_id = db.upsert_template("Bench", font_family, 11.0, 8, 8, 8, 8, 2, 5)
    db.save_settings(json.dumps(SECTION_ORDER),
                     json.dumps({k: 1 for k in SECTION_ORDER}), tmpl_id,
                     date_format="MMM YYYY")

    lang_rows = db.get_languages()
    gen_kwargs = dict(
        explicit_keyword_ids=kw_ids,
        section_order=SECTION_ORDER,
        sections_enabled={k: True for k in SECTION_ORDER},
        bullet_overrides={},
        included_bullets_map=bullets_map,
        included_experience_ids=exp_ids,
        included_education_ids=edu_ids,
        included_project_ids=prj_ids,
        included_languages=[{"id": l["id"]} for l in lang_rows],
        summary_text_override=summary,
    )
    return Fixture(db_path, profile_id, gen_kwargs, expected, links)
