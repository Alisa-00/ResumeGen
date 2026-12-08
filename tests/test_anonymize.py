"""
tests/test_anonymize.py
The anonymizer (ats_online/anonymize.py), the personal-data scan of free text
(ats_online/pii.py) and the outgoing copy (ats_online/outgoing.py).
No Qt, no network.

Run:  uv run python tests/test_anonymize.py
"""

from __future__ import annotations

import copy
import json
import random
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from ats_online import anonymize as G  # noqa: E402
from ats_online.anonymize import (  # noqa: E402
    AnonymizeContext, AnonymizeError, anonymize, anonymize_email, anonymize_org,
    anonymize_person, anonymize_phone, anonymize_place, anonymize_url, fold, get_path,
    string_leaves,
)
from ats_online.outgoing import Outgoing, field_label, whole_words  # noqa: E402
from ats_online.standins import COUNTRIES, POOLS  # noqa: E402
from ats_online.vocab import COMMON_WORDS  # noqa: E402
from resume.doc import find_section  # noqa: E402
from resume.sample import sample_main  # noqa: E402
from test_ats import NoNetwork  # noqa: E402

WIDTH = {c: k for k, letters in G._ASCII_CLASSES.items() for c in letters}


def ctx(seed: int = 1, originals=()) -> AnonymizeContext:
    return AnonymizeContext.for_document(originals, random.Random(seed))


def section(main: dict, kind: str) -> dict:
    return find_section(main, kind)


def typical_main() -> dict:
    """The sample with non-ASCII names, a summary full of personal data and a
    colleague's name, and bullets repeating the resume's own values."""
    main = sample_main()
    contact = section(main, "contact")["data"]
    contact.update(name="Zoë Müller-Łukasz", email="zoe.mueller@corp-mail.de",
                   phone="+49 (30) 1234-5678", location="Kraków, PL")
    section(main, "summary")["data"]["text"] = (
        "At Example Corp (corp.example.com) since March 2022, reachable at "
        "zoe.mueller@corp-mail.de or +49 30 1234 5678; mentored by Priya Raman.")
    exp = section(main, "experience")["items"]
    exp[0]["bullets"][0]["text"] = ("Led payments at Example Corp in Kraków; reachable at "
                                    "zoe.mueller@corp-mail.de.")
    exp[1]["bullets"][0]["text"] = "Shipped the 2019 Example Corp roadmap with Kafka and Go."
    return main


# Name shapes, location shapes and date formats (dates in the fields and in
# free text): (name, date format, home, job locations, school location,
# employers, school, (start, end) per job).
EDGE_CASES = (
    ("Maria Fernanda Gómez Ruiz", "YYYY", "Lisbon", ("Portugal", "New York, NY"),
     "Rio de Janeiro, Brazil", ("Banco Santander", "Globant"),
     "Universidad Complutense de Madrid", (("2019", "2021"), ("2016", "2019"))),
    ("Juan García Márquez", "MMM YYYY", "London, United Kingdom",
     ("Remote", "Greater Boston Area"), "Madrid, España", ("Google LLC", "IBM Research"),
     "Instituto Superior Técnico", (("2021-03", ""), ("2018-01-15", "2021-02-28"))),
    ("Ana de la Fuente", "MM/YYYY", "São Paulo, SP, Brasil", ("Remote (EU)", "Berlin, DE"),
     "Spain", ("The Coca-Cola Company", "Zalando SE"), "University of São Paulo",
     (("2020-06", ""), ("2017", "2020-05"))),
    ("Mary Ann Smith-Jones", "MMM YYYY", "Austin TX", ("Hybrid", "Mexico City, Mexico"),
     "Cambridge, MA, USA", ("Dell Technologies", "Rackspace"),
     "Massachusetts Institute of Technology", (("2022-09", ""), ("2015-01", "2022-08"))),
    ("Jean-Pierre van der Berg", "YYYY", "Den Haag", ("Netherlands", "Brussels, Belgium"),
     "Leuven", ("ING Bank", "Philips"), "KU Leuven", (("2020", ""), ("2012", "2019"))),
)
EDGE_BULLETS = ("Ran the 2019–2021 migration; on call since 2018.",
                "Shipped v2 in 03/2021, then Q3 2021 and May 2020 - Jun 2021 releases.",
                "Audit on 2021-05-03 and 12.05.2021, reported to {first} in {city}.")


def edge_main(index: int) -> dict:
    """The sample rewritten with EDGE_CASES[index]."""
    name, fmt, home, job_locs, edu_loc, orgs, school, dates = EDGE_CASES[index]
    main = sample_main()
    main["style"]["date_format"] = fmt
    section(main, "contact")["data"].update(name=name, location=home)
    city = home.split(",")[0]
    for item, loc, org, (start, end) in zip(section(main, "experience")["items"], job_locs,
                                            orgs, dates):
        item.update(location=loc, organization_name=org, start_date=start, end_date=end,
                    is_ongoing=not end)
        item["bullets"] = [dict(item["bullets"][0], text=t.format(first=name.split()[0],
                                                                  city=city))
                           for t in EDGE_BULLETS]
    section(main, "education")["items"][0].update(school=school, location=edu_loc,
                                                  start_date=dates[1][0], end_date=dates[1][1])
    section(main, "summary")["data"]["text"] = f"Engineer at {orgs[0]} in {city}, ex-{orgs[1]}."
    return main


def all_strings(main: dict) -> str:
    return "\n".join(v for *_r, v in string_leaves(main))


# ── §3.1 characters ──────────────────────────────────────────────────────


def test_shape_kept_per_character() -> None:
    c = ctx(2, ["Dave", "Kane", "Wilhelmina", "2019", "x9"])
    for word in ("Dave", "Kane", "Wilhelmina", "McDONALD", "2019", "x9", "Ab3"):
        out = c.token(word)
        assert len(out) == len(word) and out != word, (word, out)
        for a, b in zip(word, out, strict=True):
            assert a.isupper() == b.isupper() and a.isdigit() == b.isdigit(), (word, out)
            if a.isascii() and a.isalpha():
                assert WIDTH[a.lower()] == WIDTH[b.lower()], (word, out, a, b)
    assert c.token("2019")[0] != "0", "a leading digit stays non-zero"


def test_output_depends_only_on_shape() -> None:
    """Same-shape inputs give identical output under one seed: the replacement
    carries the shape (length, case, width class, digits) and nothing else."""
    words = ["Dave", "Kane", "Bose", "Hugo"]  # every letter in the regular class
    outs = {AnonymizeContext(random.Random(21), words).token(w) for w in words}
    assert len(outs) == 1, outs
    nums = ["2019", "8734"]
    assert len({AnonymizeContext(random.Random(22), nums).token(n) for n in nums}) == 1


def test_consistent_and_injective() -> None:
    c = ctx(3)
    assert c.token("Acme") == "".join(x.upper() if i == 0 else x
                                      for i, x in enumerate(c.token("acme")))
    assert fold(c.token("ACME")) == fold(c.token("acme"))
    words = [f"{a}{b}{d}" for a in "bcdgk" for b in "aeou" for d in "pnst"]
    anonymized = [fold(c.token(w)) for w in words]
    assert len(set(anonymized)) == len(words), "two originals got the same replacement"
    assert c.text("Acme, acme-ACME!") == f"{c.token('Acme')}, {c.token('acme')}-" \
                                         f"{c.token('ACME')}!"


def test_never_an_original_or_a_common_word() -> None:
    originals = ["Dave", "Kane", "Dane", "Kate", "Cave"]
    for seed in range(40):
        c = ctx(seed, originals)
        out = {fold(c.token(w)) for w in originals}
        assert not out & {fold(w) for w in originals}, (seed, out)
        assert not out & COMMON_WORDS, (seed, out)


def test_reverse_map() -> None:
    c = ctx(4)
    out = c.token("Lisbon")
    assert c.reverse[fold(out)] == "lisbon" and c.is_anonymized(out)
    assert not c.is_anonymized("Lisbon")


def test_non_ascii_scripts() -> None:
    c = ctx(5, ["Zoë Müller", "Иван Петров", "山田太郎", "Ελένη"])
    for word in ("Zoë", "Müller", "Иван", "Петров", "山田太郎", "Ελένη"):
        out = c.token(word)
        assert len(out) == len(word) and out != word, (word, out)
        for a, b in zip(word, out, strict=True):
            assert G._script(a) == G._script(b) or (a.isascii() and b.isascii()), (word, out)
            assert a.isupper() == b.isupper(), (word, out)


def test_nothing_to_anonymize() -> None:
    c = ctx(6)
    assert c.text("— · ½ ² –") == "— · ½ ² –"
    assert c.text("C++ / C#") == f"{c.token('C')}++ / {c.token('C')}#"


def test_numbers_when_every_number_is_taken() -> None:
    """1000 numbered bullets use every 3-digit number: the phone's '555' still
    becomes another number (never itself), kept out of the reverse map."""
    c = ctx(7, [str(n) for n in range(100, 1000)])
    out = c.token("555")
    assert out != "555" and out.isdigit() and len(out) == 3 and out not in c.reverse
    assert c.token("555") == out and c.token("556") != out


def test_fail_closed() -> None:
    """When no acceptable anonymize exists, AnonymizeError: never the original."""
    c = ctx(7, ["ab"])
    c._used |= {a + b for a in G._ASCII_LOWER for b in G._ASCII_LOWER}
    try:
        out = c.token("ab")
    except AnonymizeError:
        return
    raise AssertionError(f"expected AnonymizeError, got {out}")


# ── §3.3 dates ───────────────────────────────────────────────────────────


def test_dates_and_skills_sent_as_typed() -> None:
    main = sample_main()
    g = anonymize(main, rng=random.Random(3))
    for path, kind, key, value in string_leaves(main):
        if key.endswith("_date") or kind == "keywords":
            assert get_path(g.main, path) == value, (path, value)


# ── stand-in words ───────────────────────────────────────────────────────


def _is_standin(word: str, pool: str) -> bool:
    return word.lower() in POOLS[pool].get(len(word), ())


def test_person_place_org_standins() -> None:
    c = ctx(21, ["Alex", "Example", "Lisbon", "Portugal", "PT", "Stripe"])
    name = anonymize_person("Alex Example", c)
    first, last = name.split()
    assert (len(first), len(last)) == (4, 7) and first[0].isupper() and last[1:].islower()
    assert _is_standin(first, "first") and _is_standin(last, "last"), name
    place = anonymize_place("Lisbon, Portugal", c)
    city, country = place.split(", ")
    assert len(city) == 6 and _is_standin(city, "city") and city != "Lisbon", place
    assert len(country) == 8 and _is_standin(country, "country"), place
    code = anonymize_place("Lisbon, PT", c)
    assert code.startswith(city + ", ") and _is_standin(code[-2:], "code") and code[-2:].isupper()
    org = anonymize_org("Stripe", c)
    assert len(org) == 6 and _is_standin(org, "org"), org
    assert anonymize_org("Example Labs", c) == f"{last} Labs", "a known word keeps its stand-in"


def test_kept_words() -> None:
    c = ctx(22)
    for value in ("Remote", "remote", "Hybrid", "Worldwide", "N/A"):
        assert anonymize_place(value, c) == value
    assert anonymize_place("Remote, PT", c).startswith("Remote, ")
    school = anonymize_org("University of Example", c)
    assert school.startswith("University of ") and len(school) == len("University of Example")
    assert "Example" not in school
    whole = anonymize_org("University 1", c)
    assert not whole.startswith("University"), "nothing but generic words: all replaced"
    acronym = anonymize_org("IBM Research", c)
    assert acronym.endswith(" Research") and acronym[:3].isupper() and acronym[:3] != "IBM"


def _lengths(text: str) -> list[int]:
    return [len(t) for t in re.findall(r"[^\W_]+", text)]


def test_person_name_shapes() -> None:
    c = ctx(31)
    cases = {  # name -> pools of its words (None: a particle, kept)
        "Maria Fernanda Gómez Ruiz": ["first", "first", "last", "last"],
        "Juan García Márquez": ["first", "last", "last"],
        "Ana de la Fuente": ["first", None, None, "last"],
        "Jean-Pierre van der Berg": ["first", "first", None, None, "last"],
        "Mohammed bin Salman Al Saud": ["first", None, "last", None, "last"],
        "Alex": ["first"],
    }
    for name, pools in cases.items():
        out = anonymize_person(name, c)
        assert _lengths(out) == _lengths(name), (name, out)
        words, new = re.findall(r"[^\W_]+", name), re.findall(r"[^\W_]+", out)
        for word, got, pool in zip(words, new, pools, strict=True):
            if pool is None:
                assert got == word, (name, out)
            else:
                assert got != word and _is_standin(got, pool), (name, out, got, pool)
        assert out.count("-") == name.count("-") and out[0].isupper()


def test_place_shapes() -> None:
    c = ctx(32, ["Mexico", "City", "Brasil", "Paulo", "York"])
    city = anonymize_place("Lisbon", c)
    assert _is_standin(city, "city") and city != "Lisbon"
    assert _is_standin(anonymize_place("Portugal", c), "country")
    new_york = anonymize_place("New York, NY", c)
    first, code = new_york.split(", ")
    assert _lengths(first) == [3, 4] and first.lower() != "new york" and code.isupper()
    assert tuple(first.lower().split()) in G.PHRASES["city"][(3, 4)], new_york
    mexico = anonymize_place("Mexico City, Mexico", c)
    stand, _city, country = re.findall(r"[^\W_]+", mexico)
    assert mexico == f"{stand} City, {stand}" and _is_standin(stand, "country"), mexico
    assert anonymize_place("Greater Boston Area", c).startswith("Greater ")
    assert anonymize_place("Greater Boston Area", c).endswith(" Area")
    rio = anonymize_place("Rio de Janeiro", c)
    assert " de " in rio and _lengths(rio) == [3, 2, 7] and "Rio" not in rio
    brasil = anonymize_place("São Paulo, SP, Brasil", c)
    assert "brazil" not in brasil.lower() and "paulo" not in brasil.lower(), brasil
    uk = anonymize_place("United Kingdom", c)
    assert _lengths(uk) == [6, 7] and "United" not in uk and "Kingdom" not in uk
    assert anonymize_place("Remote (EU)", c).startswith("Remote (")


def test_edge_resumes() -> None:
    """Every edge resume: dates and skills as typed, the same word lengths in
    every personal field, no original word left in them."""
    personal = {("contact", "name"), ("contact", "location"), ("experience", "location"),
                ("experience", "organization_name"), ("education", "school"),
                ("education", "location")}
    for index in range(len(EDGE_CASES)):
        main = edge_main(index)
        g = anonymize(main, rng=random.Random(index))
        for (path, kind, key, value), (_p, _k, _key, new) in zip(
                string_leaves(main), string_leaves(g.main), strict=True):
            if key.endswith("_date") or kind == "keywords":
                assert new == value, (index, path)
            if (kind, key) in personal and value:
                assert _lengths(new) == _lengths(value), (value, new)
                assert new != value or value in ("Remote", "Hybrid"), (value, new)
            if kind == "experience" and key == "text":
                for date in re.findall(r"\d[\d./-]*\d|[A-Z][a-z]{2} \d{4}", value):
                    assert date in new, (date, new)
        name = section(main, "contact")["data"]["name"]
        out = all_strings(g.main)
        for word in re.findall(r"[^\W_]+", name):
            if word.lower() not in G.NAME_PARTICLES:
                assert not re.search(rf"\b{re.escape(word)}\b", out), (word, index)


def test_standins_fall_back() -> None:
    c = ctx(23)
    long_city = anonymize_place("Llanfairpwllgwyngyll", c)  # longer than any list word
    assert len(long_city) == 20 and long_city != "Llanfairpwllgwyngyll"
    assert "Kraków" not in anonymize_place("Kraków", c) and len(anonymize_place("Kraków", c)) == 6
    cjk = anonymize_person("山田 太郎", c)  # not Latin: letter by letter, same script
    assert len(cjk) == 5 and cjk[2] == " " and "山田" not in cjk
    used = {anonymize_person(f"Q{'x' * 4} R{chr(97 + i) * 5}", c).split()[1] for i in range(26)}
    assert len(used) == 26, "stand-ins stay injective after a pool runs out"
    for word in used:
        assert len(word) == 6
    assert "germany" in COUNTRIES and "lisbon" not in COUNTRIES


def test_standins_close_in_width() -> None:
    from ats_online.anonymize import _width
    for seed in range(10):
        c = ctx(seed)
        out = anonymize_place("Mumbai", c)  # wide letters: a narrow stand-in would look odd
        assert abs(_width(out) - _width("Mumbai")) < 1.0, out


# ── §3.2 / §3.5 structured fields ────────────────────────────────────────


def test_email_shape() -> None:
    c = ctx(8)
    out = anonymize_email("alex.smith@corp.example.com", c)
    local, domain = out.split("@")
    assert re.fullmatch(r"[a-z]{4}\.[a-z]{5}", local), out
    labels = domain.split(".")
    assert len(labels) == 3 and labels[-1] in G.TLDS_BY_LEN[3], out
    assert "alex" not in out and "smith" not in out and "example" not in out
    assert anonymize_email("ALEX@x.com", c).split("@")[0] == c.token("ALEX")
    assert c.tld("com") == labels[-1], "a TLD maps the same way every time"


def test_phone_shape() -> None:
    c = ctx(9)
    out = anonymize_phone("+49 (30) 1234-5678", c)
    assert out.startswith("+49 (") and re.fullmatch(r"\+49 \(\d\d\) \d{4}-\d{4}", out), out
    assert "1234" not in out or "5678" not in out
    no_cc = anonymize_phone("030 1234 5678", c)
    assert re.fullmatch(r"\d{3} \d{4} \d{4}", no_cc) and no_cc != "030 1234 5678"


def test_url_shapes() -> None:
    c = ctx(10)
    out = anonymize_url("https://www.linkedin.com/in/alex-example/", c)
    assert out.startswith("https://www.linkedin.com/in/") and "alex" not in out, out
    gh = anonymize_url("https://github.com/example/open-timetable", c)
    assert gh.startswith("https://github.com/") and "example" not in gh, gh
    own = anonymize_url("https://alexexample.dev/blog?x=1#top", c)
    assert own.startswith("https://") and "alexexample" not in own, own
    assert re.search(r"/[a-z]{4}\?[a-z]=\d#[a-z]{3}$", own), own
    assert own.split("/")[2].rsplit(".", 1)[1] in G.TLDS_BY_LEN[3]
    hostport = anonymize_url("example.com:8080/x", c)  # no scheme: the host is anonymized too
    assert "example" not in hostport, hostport
    mail = anonymize_url("mailto:alex@example.com", c)
    assert mail.startswith("mailto:") and "alex" not in mail
    userinfo = anonymize_url("https://alex:secret@example.com/", c)
    assert "alex" not in userinfo and "secret" not in userinfo and "example" not in userinfo


def test_anonymize_sample() -> None:
    main = sample_main()
    before = json.dumps(main, sort_keys=True)
    g = anonymize(main, rng=random.Random(11))
    assert json.dumps(main, sort_keys=True) == before, "the input is never modified"
    out = all_strings(g.main)
    for value in ("Alex", "Example", "alex@example.com", "555 0100", "Lisbon", "Porto",
                  "github.com/example", "corp.example", "uni.example", "Open Timetable",
                  "Budget CLI"):
        assert value.lower() not in out.lower(), value
    exp_in, exp_out = section(main, "experience")["items"], section(g.main, "experience")["items"]
    for a, b in zip(exp_in, exp_out, strict=True):
        assert a["position_name"] == b["position_name"] and a["uid"] == b["uid"]
        assert a["organization_name"] != b["organization_name"]
        assert [len(w) for w in a["organization_name"].split()] == \
            [len(w) for w in b["organization_name"].split()]
    assert exp_out[1]["location"] == "Remote"
    edu_in, edu_out = section(main, "education")["items"], section(g.main, "education")["items"]
    assert [e["degree"] for e in edu_in] == [e["degree"] for e in edu_out]
    assert [e["field"] for e in edu_in] == [e["field"] for e in edu_out]
    skills = [k["name"] for k in section(g.main, "keywords")["items"]]
    assert skills == [k["name"] for k in section(main, "keywords")["items"]]
    assert g.main["style"] == main["style"]


def test_unknown_field_is_anonymized() -> None:
    """A field the rules do not list (added later) is never sent as typed."""
    main = sample_main()
    section(main, "experience")["items"][0]["manager_name"] = "Jordan Riversmith"
    g = anonymize(main, rng=random.Random(12))
    assert "Riversmith" not in all_strings(g.main)


def test_user_field_rules() -> None:
    """Settings → Anonymizer: the user's rule per field replaces the default;
    unknown fields or rules are ignored; only changes are saved."""
    assert G.field_rules(None) == G.FIELD_RULES and G.field_rules({}) is not G.FIELD_RULES
    changes = {"contact": {"location": "keep", "bogus": "keep", "phone": "phone"},
               "experience": {"position_name": "magic"}, "nope": {"x": "keep"}, "summary": 3}
    assert G.rule_changes(changes) == {"contact": {"location": "keep"}}
    merged = G.field_rules(changes)
    assert merged["contact"]["location"] == "keep" and merged["experience"]["position_name"] \
        == "keep" and G.FIELD_RULES["contact"]["location"] == "place", "defaults untouched"
    assert G.rule_for("experience", "start_date") == "keep"
    assert G.rule_for("experience", "manager_name", merged) == "text", "unlisted: anonymized"
    main = sample_main()
    contact = section(main, "contact")["data"]
    job = section(main, "experience")["items"][0]
    out = anonymize(main, rng=random.Random(5), rules={
        "contact": {"location": "keep"}, "experience": {"position_name": "text",
                                                         "start_date": "text"}})
    sent_contact = section(out.main, "contact")["data"]
    sent_job = section(out.main, "experience")["items"][0]
    assert sent_contact["location"] == contact["location"]
    assert sent_contact["name"] != contact["name"], "other fields keep their defaults"
    assert sent_job["position_name"] != job["position_name"]
    assert [len(w) for w in sent_job["position_name"].split()] == \
        [len(w) for w in job["position_name"].split()]
    assert sent_job["start_date"] != job["start_date"] and \
        re.sub(r"\d", "0", sent_job["start_date"]) == re.sub(r"\d", "0", job["start_date"])


def test_every_rule_on_every_field() -> None:
    """Any rule the settings offer works on any field: no error, and every
    word keeps its length unless the rule is a contact-detail shape."""
    for main in [sample_main()] + [edge_main(i) for i in range(len(EDGE_CASES))]:
        before = {path: value for path, _k, _f, value in string_leaves(main)}
        for kind, fields in G.FIELD_RULES.items():
            for key in fields:
                for rule in G.RULES:
                    out = anonymize(main, rng=random.Random(3), rules={kind: {key: rule}})
                    for path, k, f, value in string_leaves(out.main):
                        if (k, f) != (kind, key):
                            continue
                        if rule == G.KEEP:
                            assert value == before[path], (kind, key, value)
                        elif rule not in ("email", "phone", "url"):
                            assert [len(w) for w in G.TOKEN.findall(value)] == \
                                [len(w) for w in G.TOKEN.findall(before[path])], (rule, value)


def test_known_values() -> None:
    g = anonymize(sample_main(), rng=random.Random(13))
    texts = {k.text for k in g.known}
    for value in ("Alex Example", "Alex", "Example", "alex@example.com", "Example Corp",
                  "University of Example", "Lisbon, PT", "+1 555 0100 123"):
        assert value in texts, value
    assert "Senior Software Engineer" not in texts and "GitHub" not in texts


# ── §3.4 free text ───────────────────────────────────────────────────────


def test_free_text_personal_values() -> None:
    main = typical_main()
    g = anonymize(main, rng=random.Random(14), keyword_library=["Kafka"])
    summary = section(g.main, "summary")["data"]["text"]
    for value in ("Example Corp", "corp.example.com", "zoe.mueller", "corp-mail",
                  "1234 5678"):
        assert value not in summary, (value, summary)
    assert "mentored by" in summary and "reachable at" in summary and "since March 2022" in summary
    exp = section(g.main, "experience")["items"]
    org = exp[0]["organization_name"]
    assert org in summary and org in exp[0]["bullets"][0]["text"], \
        "free text reuses the field's stand-in"
    for value in ("Example Corp", "Kraków", "zoe.mueller@corp-mail.de"):
        assert value not in exp[0]["bullets"][0]["text"], "known values: in every free text"
    second = exp[1]["bullets"][0]["text"]
    assert "2019" in second and "Example" not in second and "Kafka and Go" in second
    names = [s.text for s in g.suggestions]
    assert "Priya" in names and "Raman" in names, names
    assert "Priya Raman" in summary, "a suggestion is left as typed until the user anonymizes it"
    assert "Kafka" not in names and "Shipped" not in names and "March" not in names


# A summary naming, each more than once: a name, a phone, a city / country,
# an email, a URL and a handle. ``own``: the resume's own values (some typed
# differently from their field); ``others``: someone else's, which only the
# summary's patterns and suggestions find.
SUMMARIES = {
    "own": ("Alex Example builds payment systems. Ask Alex about Lisbon, Portugal; Lisbon "
            "is home and Portugal too. Email alex@example.com (alex@example.com for "
            "recruiters), call +1 555 0100 123 or +1 (555) 0100-123. Code: "
            "https://github.com/example and github.com/example; portfolio example.com, "
            "example.com/cv. Handle @alexexample, also @alexexample on Mastodon."),
    "others": ("Mentored by Priya Raman, then Priya Raman led the Nairobi, Kenya office. "
               "Write to priya.raman@clientco.io or priya.raman@clientco.io, phone "
               "+44 20 7946 0958 / +44 20 7946 0958, site https://priya.dev/blog and "
               "https://priya.dev/blog, @priyar and @priyar. I visited Nairobi twice and "
               "Kenya once."),
}
# What each summary mentions, and whether the anonymizer replaces it (True)
# or suggests it (False: amber, the user decides).
MENTIONS = {
    "own": {"Alex Example": True, "Alex": True, "Lisbon": True, "Portugal": False,
            "alex@example.com": True, "+1 555 0100 123": True, "+1 (555) 0100-123": True,
            "https://github.com/example": True, "github.com/example": True,
            "example.com": True, "example.com/cv": True, "@alexexample": True},
    "others": {"Priya Raman": False, "Nairobi": False, "Kenya": False,
               "priya.raman@clientco.io": True, "+44 20 7946 0958": True,
               "https://priya.dev/blog": True, "@priyar": True},
}


def _shape(text: str) -> str:
    return "".join("0" if c.isdigit() else "A" if c.isupper() else "a" if c.islower() else c
                   for c in text)


def _occurrences(text: str, value: str) -> list[int]:
    """Start of each whole-word occurrence of ``value`` in ``text``."""
    return [m.start() for m in re.finditer(r"(?<![\w@./:-])" + re.escape(value)
                                           + r"(?![\w@-]|[./][\w])", text)]


def test_summary_repeated_mentions() -> None:
    """Every mention in the summary, every time: replaced the same way each
    time (same length, case and digits kept), or suggested at each place;
    the leak scan finds nothing. The same text in a bullet: only the
    resume's own values typed as in their field are replaced, nothing is
    suggested, and the leak scan flags the own phone typed differently."""
    from ats_online import leak

    for case, text in SUMMARIES.items():
        for seed in range(6):
            main = sample_main()
            section(main, "summary")["data"]["text"] = text
            section(main, "experience")["items"][0]["bullets"][0]["text"] = text
            g = anonymize(main, rng=random.Random(seed))
            out = section(g.main, "summary")["data"]["text"]
            bullet = section(g.main, "experience")["items"][0]["bullets"][0]["text"]
            assert len(out) == len(text), (case, seed, out)
            suggested = {(s.start, s.text) for s in g.suggestions
                         if s.path[:3] == ("sections", main["sections"].index(
                             section(main, "summary")), "data")}
            for value, replaced in MENTIONS[case].items():
                where = _occurrences(text, value)
                assert len(where) >= 2 or value in ("Alex Example", "+1 555 0100 123",
                                                    "+1 (555) 0100-123",
                                                    "https://github.com/example",
                                                    "github.com/example", "example.com/cv",
                                                    "example.com"), (case, value, where)
                news = [out[i:i + len(value)] for i in where]
                if replaced:
                    for new in news:
                        assert new != value, (case, seed, value, out)
                        assert _shape(new) == _shape(value), \
                            ("capitals, lower case, digits and punctuation kept", value, new)
                    assert len(set(news)) == 1, ("the same each time", case, value, news)
                else:
                    assert news == [value] * len(where), (case, value, news)
                    for i in where:
                        for m in G.TOKEN.finditer(value):
                            assert (i + m.start(), m.group()) in suggested, \
                                (case, "suggested at each mention", value, i)
            if case == "own":
                contact = section(g.main, "contact")["data"]
                assert out.startswith(contact["name"] + " "), "the name's own stand-in"
                city = contact["location"].split(",")[0]
                assert out.count(city) == 2, (city, out)
            needles = leak.needles(g)
            assert not leak.scan_text(needles, out, "summary"), (case, seed, out)
            # bullets: nothing found by pattern or guess
            assert not any(s.path[3:4] == ("items",) or "bullets" in s.path
                           for s in g.suggestions)
            if case == "others":
                assert bullet == text, "someone else's values: as typed outside the summary"
            else:
                assert "Alex" not in bullet and "alex@example.com" not in bullet
                assert "@alexexample" in bullet, "an unknown handle: only in the summary"
                hits = leak.scan_text(needles, bullet, "bullet")
                assert [h.needle for h in hits] == ["5550100123"], hits
            # the user anonymizes the suggestions: nothing of the original is left
            outgoing = Outgoing(g)
            for word in dict.fromkeys(s.text for s in g.suggestions):
                outgoing.anonymize_word(word)
            final = section(outgoing.main, "summary")["data"]["text"]
            assert len(final) == len(text)
            for value in MENTIONS[case]:
                assert value not in final, (case, value, final)


def test_location_parts_in_free_text() -> None:
    """A city named alone in a bullet is the location's city: anonymized."""
    main = sample_main()
    section(main, "experience")["items"][0]["bullets"][0]["text"] = "Opened the Lisbon office."
    g = anonymize(main, rng=random.Random(19))
    bullet = section(g.main, "experience")["items"][0]["bullets"][0]["text"]
    assert "Lisbon" not in bullet and bullet.startswith("Opened the ") and "office" in bullet
    city = section(g.main, "experience")["items"][0]["location"].split(",")[0]
    assert bullet == f"Opened the {city} office.", bullet
    assert "Lisbon" in {k.text for k in g.known}


def test_free_text_spans_point_at_replacements() -> None:
    main = typical_main()
    g = anonymize(main, rng=random.Random(15))
    for span in g.spans:
        text = get_path(g.main, span.path)
        assert 0 <= span.start < span.end <= len(text), span
    for span in g.suggestions:
        assert get_path(g.main, span.path)[span.start:span.end] == span.text


def test_typical_has_no_original_left() -> None:
    main = typical_main()
    for seed in range(10):
        g = anonymize(main, rng=random.Random(seed))
        out = all_strings(g.main).lower()
        for value in ("zoë", "müller", "łukasz", "kraków", "corp-mail", "example corp",
                      "1234-5678", "lisbon"):
            assert value not in out, (seed, value)


def test_anonymize_makes_no_network_call() -> None:
    with NoNetwork() as guard:
        anonymize(typical_main(), rng=random.Random(16))
    assert not guard.attempts


# ── §4.1 the outgoing copy ───────────────────────────────────────────────


def test_outgoing_edits() -> None:
    main = typical_main()
    before = json.dumps(main, sort_keys=True)
    out = Outgoing(anonymize(main, rng=random.Random(17)))
    item = next(f for f in out.fields() if f.key == "text" and "bullets" in f.path)
    v0 = out.version
    out.set_text(item.path, "Something else")
    assert out.version == v0 + 1 and out.edits[item.path] == "Something else"
    assert out.spans(item.path) == [], "an edited field has no anonymize spans"
    out.set_text(item.path, "Something else")
    assert out.version == v0 + 1, "no change, no new version"
    out.reset(item.path)
    assert item.path not in out.edits and out.text(item.path) == item.text
    out.anonymize_field(item.path)
    assert out.text(item.path) != item.text and item.path in out.edits
    assert json.dumps(main, sort_keys=True) == before, "the resume is never edited"
    assert json.loads(out.main_json()) == out.main


def test_outgoing_anonymize_word() -> None:
    out = Outgoing(anonymize(typical_main(), rng=random.Random(18)))
    changed = out.anonymize_word("Priya")
    assert changed == 1 and "Priya" not in out.main_json() and "Raman" in out.main_json()
    assert "Priya" in out.manual
    assert out.anonymize_word("  ") == 0
    path = next(s.path for s in out.anonymized.suggestions if s.text == "Raman")
    assert [s.text for s in out.spans(path) if s.kind == "suggestion"] == [], \
        "a suggestion that was anonymized is no longer suggested"


def test_whole_words_and_selection_letter_rule() -> None:
    text = "Shipped ACME Widgets v2, in 2024."
    assert whole_words(text, text.index("CME"), text.index("Widgets") + 3) == "ACME Widgets"
    assert whole_words(text, text.index("v2") + 2, text.index("v2") + 4) == ""
    assert whole_words(text, 30, 3)[:7] == "Shipped", "a backwards selection"
    assert whole_words(text, text.index(" ACME"), text.index(" ACME") + 1) == ""
    main = typical_main()
    exp = section(main, "experience")["items"][0]
    exp["bullets"][0]["text"] = "Built ACME-Widgets 2 for O'Neil & co."
    exp["bullets"][1]["text"] = "Ran acme-widgets 2 daily."
    out = Outgoing(anonymize(main, rng=random.Random(9)))
    assert out.anonymize_word("ACME-Widgets 2") == 2
    texts = [item.text for item in out.fields() if "for O'Neil" in item.text
             or item.text.endswith(" daily.")]
    first = next(t for t in texts if t.startswith("Built "))
    second = next(t for t in texts if t.startswith("Ran "))
    phrase, other = first[6:20], second[4:18]
    assert re.fullmatch(r"[A-Z]{4}-[A-Z][a-z]{6} \d", phrase), phrase
    assert re.fullmatch(r"[a-z]{4}-[a-z]{7} \d", other), "case of each occurrence kept"
    assert phrase.lower() == other.lower(), "the same word, the same replacement"
    assert "ACME" not in out.main_json().upper().replace(phrase.upper(), "")


def test_sample_sent_as_typed_with_library_needles() -> None:
    """The template editor's check: the sample unchanged; the leak scan's
    values are the library's, minus those the sample itself contains."""
    from ats_online import run

    library = typical_main()
    out = run.prepare_sample(sample_main(), library)
    assert out.anonymized.reverse == {} and out.anonymized.spans == ()
    assert all_strings(out.main) == all_strings(sample_main())
    known = {k.text for k in out.anonymized.known}
    assert {"Zoë Müller-Łukasz", "zoe.mueller@corp-mail.de", "Kraków, PL"} <= known, known
    assert not known & {"Example Corp", "Lisbon", "Alex", "University of Example"}, known
    assert run.prepare_sample(sample_main()).anonymized.known == ()
    word = "Example"
    assert out.anonymize_word(word) > 0 and word not in out.main_json()


def test_field_labels() -> None:
    main = sample_main()
    labels = {field_label(main, path, kind, key)
              for path, kind, key, _v in string_leaves(main)}
    assert "Experience 1 · Bullet 1" in labels, labels
    assert "Contact · Website 2 · Website" in labels, labels


# ── runner ───────────────────────────────────────────────────────────────


def main() -> int:
    tests = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
        except Exception as e:  # noqa: BLE001 - report any failure as FAIL
            failed += 1
            import traceback
            print(f"FAIL {test.__name__}: {type(e).__name__}: {e}")
            traceback.print_exc()
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
