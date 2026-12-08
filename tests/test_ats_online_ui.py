"""
tests/test_ats_online_ui.py
The online check's UI (docs/plans/ats-online.md §7, §9): the editor button,
the review dialog's send gate and the Settings group. PySide6, offscreen.

Nothing here reaches the network: ``send`` is a recorder, except in
test_end_to_end_loopback, which sends to tools/fake_ats_server.py on
127.0.0.1. The per-machine config is redirected to a temp file.

Run:  uv run python tests/test_ats_online_ui.py
"""

from __future__ import annotations

import dataclasses
import json
import os
import stat
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QMessageBox  # noqa: E402

from ats.model import Location  # noqa: E402
from ats_online import config as C  # noqa: E402
from ats_online.config import OnlineConfig  # noqa: E402
from ats_online.strategies import HttpResponse  # noqa: E402
from db.database import Database  # noqa: E402
from resume.doc import find_section  # noqa: E402
from test_ats import NoNetwork  # noqa: E402
from tools.fake_ats_server import (  # noqa: E402
    FakeAts, affinda_parser_body, edenai_parser_body, edenai_reply,
)
from tools.perf_fixtures import build_fixture  # noqa: E402
from ui.ats.online_dialog import OnlineCheckDialog  # noqa: E402
from ui.ats.online_settings import OnlineSettings, masked  # noqa: E402
from ui.wizard.step_preview import StepPreview  # noqa: E402

_app = QApplication.instance() or QApplication(sys.argv)
_tmp = Path(tempfile.mkdtemp(prefix="resumegen-online-ui-"))
C.CONFIG_PATH = _tmp / "online.json"  # never the user's real file
_count = 0
AFFINDA_KEY = "aff-secret-0123456789"


def _spin(done, timeout_ms: int = 20_000) -> bool:
    loop = QEventLoop()
    poll = QTimer()
    poll.setInterval(5)
    poll.timeout.connect(lambda: done() and loop.quit())
    QTimer.singleShot(timeout_ms, loop.quit)
    poll.start()
    if not done():
        loop.exec()
    poll.stop()
    return done()


EDEN_KEY = "eden-secret-0123456789"


def configure(enabled: bool = True, ready: bool = True, eden: bool = False) -> None:
    """Online checks on (or off) with an Affinda account (ready or turned off),
    and an Eden AI one (``eden``)."""
    accounts = {"affinda": {"enabled": ready, "region": "api.eu1.affinda.com",
                            "api_key": AFFINDA_KEY}}
    if eden:
        accounts["edenai"] = {"enabled": True, "api_key": EDEN_KEY, "model": "extracta"}
    OnlineConfig(enabled, [], accounts).save()


def unconfigure() -> None:
    C.CONFIG_PATH.unlink(missing_ok=True)


def new_step() -> StepPreview:
    global _count
    _count += 1
    fx = build_fixture(_tmp / f"ui-{_count}.db", "typical")
    db = Database(fx.db_path)
    db.connect()
    job = {"profile_id": fx.profile_id, "position_name": "Dev", "company_name": "Ops Co",
           "status_id": db.get_statuses()[0]["id"]}
    step = StepPreview(db, fx.db_path, job)
    step.show()
    assert _spin(lambda: step.render_loop.idle() and step._pdf_bytes is not None)
    return step


class Recorder:
    """Stands in for transport.send: records what would have been sent and
    answers like Affinda reading the outgoing resume with one employer read
    with extra text (one finding)."""

    def __init__(self):
        self.sent: list = []
        self.dlg: OnlineCheckDialog | None = None

    def __call__(self, request):
        self.sent.append(request)
        body = affinda_parser_body(self.dlg.review.payload.truth, org_suffix={0: " Remote"},
                                   links=2)
        return HttpResponse(200, (("Content-Type", "application/json"),),
                            json.dumps(body).encode())


def open_review(step: StepPreview, send=None, confirm=None) -> OnlineCheckDialog:
    send = send or Recorder()
    dlg = step.open_online_check(send=send, confirm=confirm or (lambda *_a: True))
    if isinstance(send, Recorder):
        send.dlg = dlg
    assert dlg.page() == "choose"
    dlg.start_review()
    assert dlg.page() == "review"
    assert _spin(lambda: dlg.review is not None), dlg.send_problems()
    return dlg


def visible(step: StepPreview) -> bool:
    return step.online_btn is not None and step.online_btn.isVisible()


def main_json(step: StepPreview) -> str:
    return json.dumps(step.doc["main"], sort_keys=True)


# ── §7.1 the editor button ───────────────────────────────────────────────


def test_button_hidden_by_default() -> None:
    unconfigure()
    step = new_step()
    assert step.online_btn is None, "off: the header is unchanged (no button at all)"
    configure(enabled=False)
    step.hide()
    step.show()
    assert not visible(step), "off by default, even with providers"
    configure(ready=False)
    step.hide()
    step.show()
    assert not visible(step), "no enabled provider"
    step.deleteLater()


def test_button_shown_when_configured() -> None:
    configure()
    step = new_step()
    assert visible(step) and step.online_btn.text() == "Check online…"
    step.deleteLater()


# ── §4.4 the send gate ───────────────────────────────────────────────────


def test_nothing_sent_before_send_and_sent_equals_reviewed() -> None:
    configure()
    step = new_step()
    before = main_json(step)
    rec = Recorder()
    with NoNetwork() as guard:
        dlg = open_review(step, send=rec)
        assert rec.sent == [] and not guard.attempts
        assert "ats_online.transport" not in sys.modules, "no network module before Send"
        assert dlg.review.hits == (), dlg.review.hits
        assert dlg.send_problems() == ["Tick 'I reviewed what will be sent'."]
        assert not dlg.send_btn.isEnabled() and not dlg.send() and rec.sent == []
        dlg.reviewed.setChecked(True)
        assert dlg.send_problems() == [] and dlg.send_btn.isEnabled()
        shown = [p.request for p in dlg.review.prepared]
        assert dlg.send()
        assert _spin(lambda: len(dlg.results) == 1)
    assert [id(r) for r in rec.sent] == [id(r) for r in shown], "the shown objects are sent"
    assert dlg.page() == "results" and not dlg.send(), "Send works once"
    assert main_json(step) == before, "the resume document is never modified"
    contact = find_section(step.doc["main"], "contact")["data"]
    assert contact["name"] and contact["name"].encode() not in rec.sent[0].body
    dlg.close()
    step.deleteLater()


def test_declined_confirmation_sends_nothing() -> None:
    configure()
    step = new_step()
    rec = Recorder()
    dlg = open_review(step, send=rec, confirm=lambda *_a: False)
    dlg.reviewed.setChecked(True)
    assert not dlg.send() and rec.sent == [] and dlg.page() == "review"
    dlg.close()
    step.deleteLater()


def test_edit_clears_the_tick_and_rebuilds() -> None:
    configure()
    step = new_step()
    before = main_json(step)
    dlg = open_review(step)
    dlg.reviewed.setChecked(True)
    old = dlg.review
    row = next(r for p, r in dlg._rows.items() if "bullets" in p)
    row.editor.setPlainText("Wrote zygomorphic parsers")
    assert dlg.review is None and not dlg.reviewed.isChecked() and not dlg.send_btn.isEnabled()
    assert _spin(lambda: dlg.review is not None)
    assert dlg.review is not old and "zygomorphic" in dlg.review.payload.text
    assert dlg.outgoing.edits[row.path] == "Wrote zygomorphic parsers"
    assert main_json(step) == before, "edits change only the outgoing copy"
    dlg.reset_field(row.path)
    assert row.editor.toPlainText() != "Wrote zygomorphic parsers"
    dlg.close()
    step.deleteLater()


def test_unacknowledged_leak_blocks_send() -> None:
    configure()
    step = new_step()
    name = find_section(step.doc["main"], "contact")["data"]["name"]
    rec = Recorder()
    dlg = open_review(step, send=rec)
    row = next(r for p, r in dlg._rows.items() if "bullets" in p)
    row.editor.setPlainText(f"Reports to {name}")
    assert _spin(lambda: dlg.review is not None)
    assert dlg.review.hits, "the original name is found"
    dlg.reviewed.setChecked(True)
    problems = dlg.send_problems()
    assert problems and "leak" in problems[0], problems
    assert not dlg.send() and rec.sent == []
    dlg.focus_needle(dlg.review.hits[0].needle)
    for hit in dlg.review.hits:
        dlg.acknowledge(hit)
    assert dlg.send_problems() == []
    dlg.acknowledge(dlg.review.hits[0], False)
    assert dlg.send_problems()
    dlg.anonymize_field(row.path)
    assert _spin(lambda: dlg.review is not None)
    assert dlg.review.hits == (), "anonymized by hand: clean again"
    dlg.close()
    step.deleteLater()


def test_broken_provider_blocks_send() -> None:
    configure()
    step = new_step()
    dlg = open_review(step)
    object.__setattr__(dlg._providers[0], "api_key", "a\nb")  # broken after load
    dlg.set_field(next(iter(dlg._rows)), "x")
    assert _spin(lambda: dlg.review is not None)
    dlg.reviewed.setChecked(True)
    assert dlg.review.prepared[0].request is None
    assert "could not be built" in dlg.send_problems()[0]
    dlg.close()
    step.deleteLater()


def test_anonymize_suggested_word() -> None:
    """Names in the summary are suggested (amber, a button); in a bullet they
    are not (select them to anonymize)."""
    configure()
    step = new_step()
    find_section(step.doc["main"], "summary")["data"]["text"] = \
        "Engineer mentored by Priya Raman."
    exp = find_section(step.doc["main"], "experience")["items"][0]
    exp["bullets"][0]["text"] = "Paired with Priya Raman on the parser."
    dlg = open_review(step)
    assert "Priya" in dlg.outgoing.main_json()
    suggested = {(s.path[1], s.text) for s in dlg.outgoing.anonymized.suggestions}
    summary_at = step.doc["main"]["sections"].index(find_section(step.doc["main"], "summary"))
    assert suggested == {(summary_at, "Priya"), (summary_at, "Raman")}, suggested
    row = next(r for path, r in dlg._rows.items() if path[1] == summary_at)
    buttons = [row.suggestions.itemAt(i).widget() for i in range(row.suggestions.count())]
    assert [b.text() for b in buttons if b] == ["Anonymize “Priya”", "Anonymize “Raman”"]
    dlg.anonymize_word("Priya")
    assert "Priya" not in dlg.outgoing.main_json()
    assert _spin(lambda: dlg.review is not None)
    assert dlg.review.hits == ()
    dlg.close()
    step.deleteLater()


def _letter_shape(text: str) -> list[tuple[int, str]]:
    """Each word's length and case pattern (U / l / d): what the letter rule keeps."""
    import re
    return [(len(w), "".join("U" if c.isupper() else "l" if c.islower() else "d" for c in w))
            for w in re.findall(r"[^\W_]+", text)]


def test_anonymize_selection() -> None:
    """Selecting part of a phrase on the review page anonymizes the whole
    words, wherever the phrase occurs, by the letter rule (same length,
    capitals stay capitals, digits stay digits)."""
    configure()
    step = new_step()
    bullets = find_section(step.doc["main"], "experience")["items"][0]["bullets"]
    bullets[0]["text"] = "Shipped ACME Widgets v2 for the 2024 launch."
    bullets[1]["text"] = "Kept ACME Widgets running."
    dlg = open_review(step)
    row = next(r for r in dlg._rows.values() if "Shipped ACME" in r.editor.toPlainText())
    assert not row.selection_btn.isEnabled(), "nothing selected"
    assert not row.context_menu().actions()[-1].isEnabled()
    text = row.editor.toPlainText()
    cursor = row.editor.textCursor()
    cursor.setPosition(text.index("CME"))
    cursor.setPosition(text.index("Widgets") + 3, cursor.MoveMode.KeepAnchor)
    row.editor.setTextCursor(cursor)
    assert row.selected_words() == "ACME Widgets" and row.selection_btn.isEnabled()
    menu = row.context_menu()
    action = next(a for a in menu.actions() if a.text() == "Anonymize “ACME Widgets” everywhere")
    assert action.isEnabled()
    action.trigger()
    menu.deleteLater()
    out = dlg.outgoing.main_json()
    assert "ACME" not in out and "Widgets" not in out
    first = next(r for r in dlg._rows.values() if "v2 for the 2024 launch." in
                 r.editor.toPlainText()).editor.toPlainText()
    assert _letter_shape(first) == _letter_shape(bullets[0]["text"]), first
    assert first.startswith("Shipped ") and first.endswith(" v2 for the 2024 launch.")
    new_phrase = first[len("Shipped "):-len(" v2 for the 2024 launch.")]
    second = next(r for r in dlg._rows.values() if r.editor.toPlainText().endswith(
        " running.")).editor.toPlainText()
    assert second == f"Kept {new_phrase} running.", "the same replacement everywhere"
    assert "ACME Widgets" in dlg.outgoing.manual, "remembered for the leak scan"
    assert _spin(lambda: dlg.review is not None) and dlg.review.hits == ()
    dlg.close()
    step.deleteLater()


def test_anonymizer_settings_used_by_the_review() -> None:
    unconfigure()
    view = OnlineSettings()
    combos = view.anonymizer.combos
    assert set(combos) == {(k, f) for k, fs in __import__("ats_online.anonymize", fromlist=[
        "FIELD_RULES"]).FIELD_RULES.items() for f in fs}
    assert combos["contact", "location"].currentText().endswith("(default)")
    combos["contact", "location"].setCurrentIndex(combos["contact", "location"].findData("keep"))
    combos["experience", "position_name"].setCurrentIndex(
        combos["experience", "position_name"].findData("text"))
    view.accounts["affinda"].enabled.setChecked(True)
    view.accounts["affinda"].inputs["api_key"].setText(AFFINDA_KEY)
    view.enabled.setChecked(True)
    assert view.save()
    raw = json.loads(C.CONFIG_PATH.read_text())
    assert raw["field_rules"] == {"contact": {"location": "keep"},
                                  "experience": {"position_name": "text"}}, "changes only"
    view.anonymizer.restore_defaults()
    assert view.anonymizer.changes() == {}
    view.deleteLater()

    step = new_step()
    contact = find_section(step.doc["main"], "contact")["data"]
    title = find_section(step.doc["main"], "experience")["items"][0]["position_name"]
    dlg = open_review(step)
    sent = json.loads(dlg.outgoing.main_json())
    assert contact["location"] and contact["location"] in json.dumps(sent), "sent as typed"
    sent_exp = find_section(sent, "experience")["items"][0]["position_name"]
    assert sent_exp != title and _letter_shape(sent_exp) == _letter_shape(title)
    dlg.close()
    step.deleteLater()
    unconfigure()


class _TwoProviders(OnlineConfig):
    """Affinda plus a second ready provider (only Affinda can be set up today)."""

    def enabled_providers(self):
        affinda = super().enabled_providers()[0]
        return [affinda, dataclasses.replace(affinda, id="second", name="Second parser")]


def _two_provider_dialog(cfg: _TwoProviders, remembered: list):
    from resume.sample import sample_main
    return OnlineCheckDialog(sample_main(), cfg, send=Recorder(), confirm=lambda *_a: True,
                             remember=lambda ids, all_: remembered.append((ids, all_)))


def test_run_all_online_checks() -> None:
    """"Run all online checks" ticks and greys out every provider; unticked,
    the providers are picked one by one. Both choices are remembered."""
    accounts = {"affinda": {"enabled": True, "region": "api.eu1.affinda.com",
                            "api_key": AFFINDA_KEY}}
    remembered: list = []
    dlg = _two_provider_dialog(_TwoProviders(True, [], accounts), remembered)
    boxes = [box for box, _p in dlg._choices]
    assert "2 providers set up" in dlg.all_box.text()
    assert dlg.all_box.isChecked(), "nothing remembered: all"
    assert all(b.isChecked() and not b.isEnabled() for b in boxes)
    assert [p.id for p in dlg.chosen()] == ["affinda", "second"] and dlg.next_btn.isEnabled()
    dlg.select_all(False)
    assert all(b.isEnabled() for b in boxes)
    dlg.select(["second"])
    assert not dlg.all_box.isChecked() and [p.id for p in dlg.chosen()] == ["second"]
    dlg.select_all(True)
    assert [p.id for p in dlg.chosen()] == ["affinda", "second"]
    dlg.select_all(False)
    assert [p.id for p in dlg.chosen()] == ["second"], "the picks before 'all' come back"
    dlg.select([])
    assert not dlg.next_btn.isEnabled()
    dlg.select(["affinda"])
    dlg.start_review()
    assert remembered[-1] == (["affinda"], False) and [p.id for p in dlg._providers] == ["affinda"]
    dlg.close()

    dlg = _two_provider_dialog(_TwoProviders(True, ["second"], accounts), remembered)
    assert not dlg.all_box.isChecked() and [p.id for p in dlg.chosen()] == ["second"]
    dlg.select_all()
    dlg.start_review()
    assert remembered[-1] == (["affinda", "second"], True)
    dlg.close()
    dlg = _two_provider_dialog(_TwoProviders(True, ["second"], accounts, select_all=True),
                               remembered)
    assert dlg.all_box.isChecked() and len(dlg.chosen()) == 2, "all, remembered"
    dlg.close()


def test_run_all_remembered_in_the_config_file() -> None:
    from ui.ats.online_dialog import save_selection
    configure()
    save_selection(["affinda"], True)
    cfg = OnlineConfig.load()
    assert cfg.select_all and json.loads(C.CONFIG_PATH.read_text())["select_all"] is True
    save_selection(["affinda"], False)
    cfg = OnlineConfig.load()
    assert not cfg.select_all and cfg.last_selection == ["affinda"]
    step = new_step()
    dlg = open_review(step)
    assert dlg.page() == "review" and not dlg.all_box.isChecked()
    dlg.close()
    step.deleteLater()
    unconfigure()


# ── §7.3 results ─────────────────────────────────────────────────────────


def test_results_button_and_show() -> None:
    configure()
    step = new_step()
    dlg = open_review(step)
    dlg.reviewed.setChecked(True)
    assert dlg.send() and _spin(lambda: len(dlg.results) == 1)
    assert dlg.outgoing is None, "the anonymized copy is dropped once results are in"
    assert step.online_btn.text() == "Online: 1 issue", step.online_btn.text()
    shown = []
    dlg.show_requested.connect(shown.append)
    loc = Location("experience", find_section(step.doc["main"], "experience")["items"][0]["uid"],
                   "organization_name")
    dlg._show_location(loc)
    assert shown == [loc] and not dlg.isVisible()
    step._on_change()
    assert step.online_btn.text() == "Online: 1 issue", "no edit, still current"
    find_section(step.doc["main"], "summary")["data"]["text"] += " More."
    step._on_change()
    assert step.online_btn.text().endswith("(older version)"), step.online_btn.text()
    again = step.open_online_check()
    assert again.page() == "results", "the button reopens the results"
    again._check_again()
    assert again.page() == "choose" and again.outgoing is None
    again.close()
    step.deleteLater()


def test_provider_error_is_shown() -> None:
    configure()
    step = new_step()

    def failing(_request):
        raise OSError("connection refused")

    dlg = open_review(step, send=failing)
    dlg.reviewed.setChecked(True)
    assert dlg.send() and _spin(lambda: len(dlg.results) == 1)
    assert step.online_btn.text() == "Online: failed"
    title, _panel, table = dlg._panels["affinda"]
    assert table.isHidden(), "a failed check has no field table"
    assert "connection refused" in title.text()
    dlg.close()
    step.deleteLater()


def test_end_to_end_loopback() -> None:
    """The real Send path (transport.send) against the loopback fake server."""
    holder: list[OnlineCheckDialog] = []

    def reply(_got):
        body = affinda_parser_body(holder[0].review.payload.truth)
        return 200, [("Content-Type", "application/json")], json.dumps(body).encode()

    with FakeAts(reply) as fake, patch("ats_online.providers.affinda.endpoint",
                                       lambda _account: fake.url):
        configure()
        step = new_step()
        dlg = step.open_online_check(confirm=lambda *_a: True)
        holder.append(dlg)
        dlg.start_review()
        assert _spin(lambda: dlg.review is not None)
        assert fake.received == [], "nothing sent during review"
        dlg.reviewed.setChecked(True)
        body = dlg.review.prepared[0].request.body
        assert dlg.send() and _spin(lambda: len(dlg.results) == 1)
        assert len(fake.received) == 1 and fake.received[0].body == body
        assert fake.received[0].headers["Authorization"] == f"Bearer {AFFINDA_KEY}"
        assert "ats_online.transport" in sys.modules
        assert step.online_btn.text() == "Online: passed", "read correctly: no findings"
        dlg.close()
        step.deleteLater()


def test_edenai_in_the_dialog_loopback() -> None:
    """Eden AI next to Affinda: the review shows its three calls (the later
    two with the upload's id as a placeholder), the confirmation lists them,
    and Send makes them, in order, to its host only."""
    from ats_online.providers import edenai

    holder: list[OnlineCheckDialog] = []

    def reply(got):
        if got.path.startswith("/v3/"):
            body = edenai_parser_body(holder[0].review.payload.truth, provider="extracta")
            return edenai_reply(body)(got)
        body = affinda_parser_body(holder[0].review.payload.truth)
        return 200, [("Content-Type", "application/json")], json.dumps(body).encode()

    asked = []
    with FakeAts(reply) as fake, \
            patch("ats_online.providers.affinda.endpoint", lambda _account: fake.url), \
            patch.object(edenai, "HOST", f"http://127.0.0.1:{fake.port}"):
        configure(eden=True)
        step = new_step()
        dlg = step.open_online_check(confirm=lambda _w, prepared, what: asked.append(
            ([len(p.steps) for p in prepared], what)) or True)
        holder.append(dlg)
        assert [p.name for _b, p in dlg._choices] == ["Affinda", "Eden AI (Extracta)"]
        dlg.start_review()
        assert _spin(lambda: dlg.review is not None), dlg.send_problems()
        assert fake.received == [] and dlg.review.hits == (), dlg.review.hits
        eden = next(p for p in dlg.review.prepared if p.provider.id == "edenai")
        assert [label for label, _r in eden.shown()] == [
            "upload the PDF (expires in 1 day)", "parse it", "delete the upload"]
        texts = "\n".join(w.text() for w in dlg._details.findChildren(QLabel))
        assert "3 requests: upload the PDF" in texts and edenai.PREVIEW_ID not in texts
        assert "built from the upload's response" in texts and EDEN_KEY not in texts
        dlg.reviewed.setChecked(True)
        assert dlg.send() and _spin(lambda: len(dlg.results) == 2)
        assert asked == [([1, 3], "the anonymized resume you reviewed")], asked
        paths = sorted(g.path for g in fake.received)
        assert paths == ["/check", "/v3/universal-ai", "/v3/upload", "/v3/upload/delete"], paths
        upload = next(g for g in fake.received if g.path == "/v3/upload")
        assert upload.body == eden.request.body, "sent == reviewed"
        assert all(not isinstance(r, str) for _p, r in dlg.results.values()), dlg.results
        assert step.online_btn.text() == "Online: passed", step.online_btn.text()
        dlg.close()
        step.deleteLater()
    unconfigure()


def _template_editor():
    from ui.template_editor.editor import TemplateEditor
    global _count
    _count += 1
    fx = build_fixture(_tmp / f"tpl-{_count}.db", "typical")
    db = Database(fx.db_path)
    db.connect()
    from ui.template_editor import model
    editor = TemplateEditor(db)
    editor.set_template(model.default_template(), stored=True)
    editor.resize(1400, 900)
    editor.show()
    assert _spin(lambda: editor.render_loop.idle() and editor._pdf_bytes is not None)
    return editor, db


def test_template_editor_online_check() -> None:
    """The template editor sends the SAMPLE resume with the template as
    edited (even while it previews the library); the leak scan flags a
    library value the template prints itself; results show on its button."""
    from resume import doc as resume_doc
    from resume.sample import sample_main

    unconfigure()
    editor, db = _template_editor()
    assert editor.online_btn is None, "off: no button"
    editor.hide()
    configure()
    editor.show()
    assert editor.online_btn is not None and editor.online_btn.isVisible()
    db.conn.execute("UPDATE contact SET name = ?, email = ?", ("Maren Quistgaard",
                                                              "maren@quistgaard.dk"))
    db.conn.commit()
    editor.set_preview_data("library")
    library = resume_doc.build(db, None)["main"]
    own_name = find_section(library, "contact")["data"]["name"]
    assert own_name and own_name != "Alex Example"

    rec = Recorder()
    asked = []
    with NoNetwork() as guard:
        dlg = editor.open_online_check(send=rec, confirm=lambda _w, _p, what: asked.append(
            what) or True)
        rec.dlg = dlg
        assert dlg.sample and "sample resume" in dlg.windowTitle() + dlg.wording.intro
        dlg.start_review()
        assert _spin(lambda: dlg.review is not None), dlg.send_problems()
        assert not guard.attempts and rec.sent == []
    truth = dlg.review.payload.truth
    assert truth.name.text == find_section(sample_main(), "contact")["data"]["name"]
    assert dlg.outgoing.anonymized.reverse == {}, "the sample is sent as typed"
    assert dlg.review.hits == (), dlg.review.hits
    style = json.loads(dlg.outgoing.main_json())["style"]
    assert style == json.loads(editor._sample_json())["style"], "the template as edited"
    dlg.reviewed.setChecked(True)
    assert dlg.send() and _spin(lambda: len(dlg.results) == 1)
    assert asked == ["the sample resume with this template"]
    assert own_name.encode() not in rec.sent[0].body
    assert editor.online_btn.text() == "Online: 1 issue", editor.online_btn.text()
    dlg.close()

    # a template that prints the user's own name: caught before Send
    editor.layout_form.fields["label:summary"].setText(own_name[:40])
    assert editor.online_btn.text().endswith("(older version)")
    dlg = editor.open_online_check(send=Recorder(), confirm=lambda *_a: True)
    assert dlg.page() == "results", "opens on the last results"
    dlg._check_again()
    dlg.start_review()
    assert _spin(lambda: dlg.review is not None)
    hits = [h for h in dlg.review.hits if h.needle]
    assert hits and any(own_name.split()[0] in h.needle for h in hits), dlg.review.hits
    assert any("leak-scan hit" in p for p in dlg.send_problems())
    dlg.close()
    editor.set_template(editor.template(), stored=False)
    assert editor.online_btn.text() == "Check online…", "results were another template's"
    editor.deleteLater()
    db.close()
    unconfigure()


def test_affinda_results_table() -> None:
    """A ready Affinda account appears in Choose; its result shows what Affinda
    read next to the real resume, and double-click shows the field."""
    OnlineConfig(True, [], {"affinda": {
        "enabled": True, "region": "api.eu1.affinda.com",
        "api_key": "aff-secret-0123456789"}}).save()
    step = new_step()
    sent = []

    def affinda(request):
        sent.append(request)
        truth = dlg.review.payload.truth
        body = affinda_parser_body(truth, org_suffix={0: " Remote"})
        return HttpResponse(200, (("Content-Type", "application/json"),),
                            json.dumps(body).encode())

    with NoNetwork() as guard:
        dlg = open_review(step, send=affinda)
        assert [p.id for p in dlg._providers] == ["affinda"]
        assert dlg.review.prepared[0].request.url.startswith("https://resume-parser.eu1.")
        dlg.reviewed.setChecked(True)
        assert dlg.send() and _spin(lambda: len(dlg.results) == 1)
    assert not guard.attempts and len(sent) == 1
    title, panel, table = dlg._panels["affinda"]
    assert not table.isHidden() and table.rowCount() == len(table.rows) > 5
    real_name = find_section(step._doc["main"], "contact")["data"]["name"]
    name = next(i for i, r in enumerate(table.rows) if r.label == "Name")
    assert table.item(name, 2).text() == real_name == table.item(name, 3).text()
    assert table.mark(name) == "✓"
    extra = next(i for i, r in enumerate(table.rows) if r.label == "Employer")
    assert table.mark(extra) == "≈" and table.item(extra, 3).text().endswith(" Remote")
    assert "employer-read-with-extra-text" in " ".join(
        f.rule_id for f in dlg.results["affinda"][1].report.findings)
    assert step.online_btn.text().startswith("Online: ")
    shown = []
    table.show_requested.connect(shown.append)
    table.cellDoubleClicked.emit(extra, 1)  # Show: closes the dialog
    assert shown and shown[0].field == "organization_name"
    step.deleteLater()
    unconfigure()


# ── §7.2 settings ────────────────────────────────────────────────────────


def test_settings_group() -> None:
    unconfigure()
    view = OnlineSettings()
    assert not view.enabled.isChecked() and not hasattr(view, "list"), "no custom providers"
    assert masked("") == "no API key" and masked("short") == "API key ••••"
    view.enabled.setChecked(True)
    aff = view.accounts["affinda"]
    aff.enabled.setChecked(True)
    aff.inputs["api_key"].setText(AFFINDA_KEY)
    assert view.save() and OnlineConfig.load().is_active()
    assert [p.id for p in OnlineConfig.load().enabled_providers()] == ["affinda"]
    view.deleteLater()
    unconfigure()


def test_settings_accounts() -> None:
    """Affinda / Eden AI account fields: saved to the local 0600 file only,
    keys never shown in full, an incomplete enabled account not saved."""
    unconfigure()
    view = OnlineSettings()
    aff, eden = view.accounts["affinda"], view.accounts["edenai"]
    assert not aff.enabled.isChecked() and aff.inputs["region"].currentData() == "api.affinda.com"
    assert aff.inputs["api_key"].echoMode() == QLineEdit.EchoMode.Password
    aff.enabled.setChecked(True)
    with patch.object(QMessageBox, "warning", lambda *a: None):
        assert not view.save(), "enabled without an API key"
    aff.inputs["api_key"].setText("  aff-secret-0123456789  ")
    aff.inputs["region"].setCurrentIndex(aff.inputs["region"].findData("api.us1.affinda.com"))
    eden.enabled.setChecked(True)
    eden.inputs["api_key"].setText("eden-secret-0123456789")
    eden.inputs["model"].setEditText("klippa")
    assert view.save()
    assert stat.S_IMODE(C.CONFIG_PATH.stat().st_mode) == 0o600
    back = OnlineConfig.load()
    assert back.account("affinda") == {"enabled": True, "region": "api.us1.affinda.com",
                                    "api_key": "aff-secret-0123456789"}
    assert back.account("edenai")["model"] == "klippa"
    assert "6789" in aff.key_status.text() and "secret" not in aff.key_status.text()
    again = OnlineSettings()
    assert again.accounts["edenai"].inputs["model"].currentData() == "klippa"
    assert again.accounts["affinda"].inputs["region"].currentData() == "api.us1.affinda.com"
    view.deleteLater()
    again.deleteLater()
    unconfigure()


def test_settings_tabs() -> None:
    """Settings in tabs; the database (synced) never holds online-checker data."""
    from db.database import Database
    from ui.views.settings import SettingsView

    unconfigure()
    with tempfile.TemporaryDirectory() as tmp:
        db = Database(Path(tmp) / "t.db")
        db.connect()
        try:
            view = SettingsView(db)
            assert [view.tabs.tabText(i) for i in range(view.tabs.count())] == \
                ["Templates", "Generator", "Sync", "Online checker", "About"]
            view.show_tab("Online checker")
            assert view.tabs.currentIndex() == 3
            box = view.online_settings.accounts["edenai"]
            box.enabled.setChecked(True)
            box.inputs["api_key"].setText("eden-secret-0123456789")
            assert view.online_settings.save()
            with patch.object(QMessageBox, "information", lambda *a: None):
                view._save()
            db.close()
            assert b"eden-secret" not in (Path(tmp) / "t.db").read_bytes()
            view.deleteLater()
        finally:
            db.close()
    unconfigure()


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
