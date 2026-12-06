"""
resume/sample.py
A synthetic resume ``main`` for previewing templates (Qt-free, no I/O).

Every section kind is enabled and every field the view model reads is filled,
so a template shows (and the ATS checker tests) every block. Only "Alex
Example" / example.com data: never the user's library.
"""

from __future__ import annotations

import copy

from resume.sections import SECTION_ORDER_DEFAULT, new_uid

SAMPLE_STYLE: dict = {
    "font_family": "Arial",
    "font_size": 11.0,
    "margin_top": 8.0,
    "margin_bottom": 8.0,
    "margin_left": 8.0,
    "margin_right": 8.0,
    "layout": {},
    "files": None,
    "date_format": "MMM YYYY",
}

_JOBS = [
    {
        "organization_name": "Example Corp",
        "position_name": "Senior Software Engineer",
        "organization_description": "Developer tools for small teams",
        "organization_website": "https://corp.example.com",
        "location": "Lisbon, PT",
        "is_ongoing": True,
        "start_date": "2022-03-01",
        "end_date": "",
        "bullets": [
            "Led the migration of the billing service to an event-driven design, "
            "cutting invoice latency by 40%.",
            "Built the deployment pipeline used by 12 teams, from commit to production "
            "in under 15 minutes.",
            "Mentored four engineers and ran the on-call rotation for the platform group.",
        ],
    },
    {
        "organization_name": "Sample Labs",
        "position_name": "Software Engineer",
        "organization_description": "",
        "organization_website": "",
        "location": "Remote",
        "is_ongoing": False,
        "start_date": "2018-09-01",
        "end_date": "2022-02-28",
        "bullets": [
            "Designed the search ranking experiments that raised click-through by 8%.",
            "Rewrote the reporting API in Python, serving 2 million requests a day.",
            "Automated database backups and restore drills across three regions.",
        ],
    },
]
_EDUCATION = [
    {"degree": "MSc", "school": "University of Example", "school_url": "https://uni.example.edu",
     "location": "Porto", "field": "Computer Science", "gpa": "", "is_ongoing": False,
     "start_date": "2016-09-01", "end_date": "2018-06-30"},
    {"degree": "BSc", "school": "Example Institute of Technology", "school_url": "",
     "location": "Porto", "field": "Software Engineering", "gpa": "", "is_ongoing": False,
     "start_date": "2013-09-01", "end_date": "2016-06-30"},
]
_LANGUAGES = [("English", "Native"), ("Portuguese", "C1"), ("German", "B1")]
_PROJECTS = [
    {"name": "Open Timetable", "link": "https://github.com/example/open-timetable",
     "start_date": "2021-01-01", "end_date": "", "is_ongoing": True,
     "text": "A small library for building conflict-free class schedules."},
    {"name": "Budget CLI", "link": "https://example.com/budget-cli",
     "start_date": "2019-05-01", "end_date": "2020-02-01", "is_ongoing": False,
     "text": "A command-line tool that categorises bank exports."},
]
_KEYWORDS = ["Python", "Go", "PostgreSQL", "Kubernetes", "Terraform", "Kafka",
             "System design", "Observability"]


def _node(fields: dict) -> dict:
    return {"uid": new_uid(), "origin_id": None, **fields}


def _experience() -> dict:
    items = []
    for job in _JOBS:
        fields = {k: v for k, v in job.items() if k != "bullets"}
        bullets = [{"uid": new_uid(), "origin_id": None, "text": t} for t in job["bullets"]]
        items.append({**_node(fields), "bullets": bullets})
    return {"kind": "experience", "enabled": True, "items": items}


def _sections() -> dict[str, dict]:
    contact = {
        "origin_id": None, "name": "Alex Example", "email": "alex@example.com",
        "phone": "+1 555 0100 123", "location": "Lisbon, PT",
        "websites": [_node({"label": "GitHub", "url": "https://github.com/example"}),
                     _node({"label": "Portfolio", "url": "https://example.com"})],
    }
    summary = ("Backend engineer with eight years of experience building reliable "
               "payment and search systems. Enjoys simple designs, good tooling and "
               "teaching what works.")
    return {
        "contact": {"kind": "contact", "enabled": True, "data": contact},
        "summary": {"kind": "summary", "enabled": True,
                    "data": {"source_profile_id": None, "text": summary}},
        "experience": _experience(),
        "education": {"kind": "education", "enabled": True,
                      "items": [_node(e) for e in _EDUCATION]},
        "languages": {"kind": "languages", "enabled": True,
                      "items": [_node({"name": n, "proficiency_level": lv})
                                for n, lv in _LANGUAGES]},
        "projects": {"kind": "projects", "enabled": True,
                     "items": [_node(p) for p in _PROJECTS]},
        "keywords": {"kind": "keywords", "enabled": True,
                     "items": [{"origin_id": None, "name": k} for k in _KEYWORDS]},
    }


def sample_main(style: dict | None = None) -> dict:
    """A new sample ``main`` (fresh uids), with ``style`` or SAMPLE_STYLE."""
    sections = _sections()
    return {
        "style": copy.deepcopy(style if style is not None else SAMPLE_STYLE),
        "sections": [sections[k] for k in SECTION_ORDER_DEFAULT if k in sections],
    }
