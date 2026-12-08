"""
ui/ats/online_dialog.py
The online ATS check (docs/plans/ats-online.md §7.3): Choose → Review → Results.

Privacy, in the order things happen:
- Choose: nothing is anonymized or sent.
- Review: the resume is anonymized into an outgoing COPY (ats_online/outgoing.py);
  the user sees and can edit every field that will be sent, the outgoing PDF,
  each provider's request (secret headers redacted) and the leak scan's hits.
  Nothing is sent from this page except by Send, which needs (``send_problems``):
  a current render, requests built from it, every leak hit fixed or
  acknowledged, and the "I reviewed what will be sent" tick; then one more
  confirmation listing the hosts. Any edit clears the tick and the
  acknowledgements and rebuilds the requests.
- Send: the request objects shown are the objects sent (frozen); nothing is
  rebuilt after confirmation. Affinda: one request. Eden AI: the upload shown,
  then the parse and delete calls shown with a placeholder for the upload's
  file id (all to api.edenai.run, run.send_steps). One budgeted call per
  request (transport.CallBudget). The network module
  (ats_online/transport.py) is imported only here, at Send.
- Template editor (``sample=True``): the synthetic sample resume, rendered
  with the template being edited, is sent as it is (nothing personal to
  anonymize); the leak scan looks for the user's library values in it (a
  template that prints them itself). The same review, gate and confirmation.
- Results: findings mapped back to the real resume. The anonymized copy and the
  original values the leak scan looked for live in this dialog only.

The resume document is never written: the outgoing copy is a deep copy.
``send`` (HttpRequest -> HttpResponse) and ``confirm`` can be injected (tests).
"""

from __future__ import annotations

import json
import random
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QObject, QPoint, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QFrame, QHBoxLayout, QHeaderView, QLabel,
    QMenu, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSplitter, QStackedWidget,
    QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget,
)

from ats_online import leak, run
from ats_online.compare import EXTRA, OK, Row
from ats_online.config import OnlineConfig, Provider, proxy_note
from ats_online.anonymize import AnonymizeError, FieldPath
from ats_online.outgoing import OutField, Outgoing, whole_words
from ats_online.strategies import STRATEGIES, HttpRequest, HttpResponse
from pdf.display import PdfPreviewWidget
from ui.ats.panel import AtsPanel
from ui.render_loop import RenderLoop
from ui.widgets import primary_btn, section_title

GREEN, AMBER, RED = QColor("#2f5a3a"), QColor("#6b5520"), QColor("#7a2a35")
SENDS_LABEL = {"pdf": "PDF", "text": "text", "view": "structured data"}
FIELD_MAX_HEIGHT = 140

SendFn = Callable[[HttpRequest], HttpResponse]
ConfirmFn = Callable[[QWidget, list[run.Prepared], str], bool]  # parent, calls, what is sent


@dataclass(frozen=True)
class Wording:
    """The texts that differ between the resume editor and the template editor."""

    title: str
    intro: str
    next_label: str
    review_head: str
    what: str  # "the anonymized resume" (confirmation)
    done: str


RESUME = Wording(
    "Online ATS check",
    "An anonymized copy of this resume is prepared first: names, places, employers and "
    "schools are replaced by stand-ins of the same length, contact details by look-alikes; "
    "dates and skills are kept. You review it, and can edit it, before anything is sent. "
    "Nothing is sent until you press Send.",
    "Next: prepare the anonymized copy",
    "Review what will be sent. Green: anonymized. Amber: possibly a name, not anonymized. "
    "Red: an original value still in the outgoing copy. Edits change only this copy, never "
    "your resume.",
    "the anonymized resume you reviewed",
    "Done. Findings are about your real resume; Show takes you to the field.")
SAMPLE = Wording(
    "Online ATS check: template",
    "The sample resume (Alex Example, made-up data) is rendered with this template, as "
    "edited, and sent as it is: your own resume is not used. Your library's personal "
    "values are searched for in what is sent, in case the template prints them itself. "
    "You review it before anything is sent. Nothing is sent until you press Send.",
    "Next: prepare the sample",
    "Review what will be sent: the sample resume with this template. Red: a value from "
    "your library found in it (the template prints it). Edits change only this copy.",
    "the sample resume with this template",
    "Done. Findings are about the sample resume with this template.")


def network_send(request: HttpRequest) -> HttpResponse:
    """The real send: one call (CallBudget(1)) for this provider's request."""
    from ats_online import transport  # the only network module, loaded at Send

    return transport.send(request, transport.CallBudget(1))


def calls_text(prepared: run.Prepared) -> str:
    n = len(prepared.steps)
    if n <= 1:
        return "one request"
    return f"{n} requests: " + ", ".join(step.label for step in prepared.steps)


def ask_to_send(parent: QWidget, prepared: list[run.Prepared], what: str) -> bool:
    hosts = "\n".join(f"• {p.provider.name} ({p.provider.host}): {calls_text(p)}"
                      for p in prepared)
    answer = QMessageBox.question(
        parent, "Send?",
        f"{what[0].upper()}{what[1:]} will now be sent to:\n\n{hosts}\n\n"
        "Exactly as shown. Send?",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No)
    return answer == QMessageBox.StandardButton.Yes


def save_selection(ids: list[str], select_all: bool = False) -> None:
    """Remember the providers picked (or "Run all online checks") for next time."""
    cfg = OnlineConfig.load()
    cfg.select_all = select_all
    if not select_all:
        cfg.last_selection = ids
    try:
        cfg.save()
    except (OSError, ValueError):
        pass  # remembering the selection is a convenience


# ── workers ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ReviewState:
    """What the review page shows and Send sends, for one outgoing state."""

    main_json: str
    payload: run.Payload
    prepared: tuple[run.Prepared, ...]
    hits: tuple[leak.Hit, ...]


class _Sig(QObject):
    done = Signal(object)  # ReviewState | str (error)
    result = Signal(str, object, float)  # provider id, run.Checked | str, seconds


def _emit(signal, *args) -> None:
    try:
        signal.emit(*args)
    except RuntimeError as e:  # the dialog closed meanwhile
        if "deleted" not in str(e):
            raise


class _ReviewTask(QRunnable):
    """Extract the outgoing PDF's text, build the requests, scan for leaks."""

    def __init__(self, pdf: bytes, main_json: str, providers: list[Provider],
                 needles: list[leak.Needle]):
        super().__init__()
        self.pdf, self.main_json, self.providers, self.needles = pdf, main_json, providers, needles
        self.sigs = _Sig()

    def run(self) -> None:
        from pdf.extract import pdf_facts

        try:
            text = "\n".join(pdf_facts(self.pdf).pages)
            payload = run.build_payload(json.loads(self.main_json), self.pdf, text)
            prepared = tuple(run.build_requests(payload, self.providers))
            hits = leak.scan(self.needles, pdf=self.pdf, text=text, requests=[
                (f"{p.provider.name} · {label}" if len(p.steps) > 1 else p.provider.name,
                 request) for p in prepared if p.request is not None
                for label, request in p.shown()])
            _emit(self.sigs.done, ReviewState(self.main_json, payload, prepared, tuple(hits)))
        except Exception as e:  # noqa: BLE001 - shown on the review page, blocks Send
            _emit(self.sigs.done, f"{type(e).__name__}: {e}")


class _SendTask(QRunnable):
    def __init__(self, prepared: run.Prepared, payload: run.Payload, outgoing: Outgoing,
                 send: SendFn):
        super().__init__()
        self.prepared, self.payload, self.anonymized = prepared, payload, outgoing.anonymized
        self.send = send
        self.sigs = _Sig()

    def run(self) -> None:
        start = time.perf_counter()
        try:
            result: object = run.check_provider(self.prepared, self.payload, self.anonymized,
                                                self.send)
        except Exception as e:  # noqa: BLE001 - the provider's error status
            result = str(e) or type(e).__name__
        _emit(self.sigs.result, self.prepared.provider.id, result, time.perf_counter() - start)


# ── a field of the outgoing copy ─────────────────────────────────────────


class FieldRow(QFrame):
    edited = Signal(object, str)  # path, text

    def __init__(self, item: OutField, dialog: OnlineCheckDialog):
        super().__init__()
        self.path: FieldPath = item.path
        self._dialog = dialog
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 4, 0, 4)
        head = QHBoxLayout()
        self.label = QLabel(item.label)
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setStyleSheet("color: #a6adc8; font-size: 16px;")
        reset = QPushButton("Reset")
        reset.setToolTip("Back to the anonymized text")
        reset.clicked.connect(lambda: dialog.reset_field(self.path))
        anonymize = QPushButton("Anonymize all")
        anonymize.setToolTip("Anonymize every word of this field")
        anonymize.clicked.connect(lambda: dialog.anonymize_field(self.path))
        self.selection_btn = QPushButton("Anonymize selection")
        self.selection_btn.setToolTip("Anonymize the selected words everywhere they occur: "
                                      "same length, capitals stay capitals, digits stay "
                                      "digits")
        self.selection_btn.setEnabled(False)
        self.selection_btn.clicked.connect(self.anonymize_selection)
        head.addWidget(self.label, 1)
        head.addWidget(reset)
        head.addWidget(self.selection_btn)
        head.addWidget(anonymize)
        lay.addLayout(head)
        self.editor = QPlainTextEdit(item.text)
        self.editor.setMaximumHeight(FIELD_MAX_HEIGHT)
        self.editor.textChanged.connect(lambda: self.edited.emit(self.path,
                                                                 self.editor.toPlainText()))
        self.editor.selectionChanged.connect(
            lambda: self.selection_btn.setEnabled(bool(self.selected_words())))
        self.editor.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.editor.customContextMenuRequested.connect(self._context_menu)
        lay.addWidget(self.editor)
        self.suggestions = QHBoxLayout()
        lay.addLayout(self.suggestions)

    def selected_words(self) -> str:
        """The selected text widened to whole words ("" without a selection)."""
        cursor = self.editor.textCursor()
        if not cursor.hasSelection():
            return ""
        return whole_words(self.editor.toPlainText(), cursor.selectionStart(),
                           cursor.selectionEnd())

    def anonymize_selection(self) -> None:
        if words := self.selected_words():
            self._dialog.anonymize_word(words)

    def context_menu(self) -> QMenu:
        """The editor's standard menu plus "Anonymize … everywhere"."""
        menu: QMenu = self.editor.createStandardContextMenu()
        menu.addSeparator()
        words = self.selected_words()
        action = menu.addAction(f"Anonymize “{words}” everywhere" if words
                                else "Anonymize selection")
        action.setEnabled(bool(words))
        action.triggered.connect(self.anonymize_selection)
        return menu

    def _context_menu(self, pos: QPoint) -> None:
        menu = self.context_menu()
        menu.exec(self.editor.mapToGlobal(pos))
        menu.deleteLater()

    def set_text(self, text: str) -> None:
        if self.editor.toPlainText() != text:
            self.editor.blockSignals(True)
            self.editor.setPlainText(text)
            self.editor.blockSignals(False)

    def decorate(self, spans: list, leaks: list[tuple[int, int, QColor, str]]) -> None:
        """Highlight anonymized parts (green), suggestions (amber), leaks (red)."""
        selections = []
        marks = [(s.start, s.end, AMBER if s.kind == "suggestion" else GREEN, s.label)
                 for s in spans]
        for start, end, color, tip in [*marks, *leaks]:
            sel = QTextEdit.ExtraSelection()
            cursor = QTextCursor(self.editor.document())
            cursor.setPosition(start)
            cursor.setPosition(min(end, len(self.editor.toPlainText())),
                               QTextCursor.MoveMode.KeepAnchor)
            fmt = QTextCharFormat()
            fmt.setBackground(color)
            fmt.setToolTip(tip)
            sel.cursor, sel.format = cursor, fmt
            selections.append(sel)
        self.editor.setExtraSelections(selections)
        while self.suggestions.count():
            item = self.suggestions.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for word in dict.fromkeys(s.text for s in spans if s.kind == "suggestion"):
            btn = QPushButton(f"Anonymize “{word}”")
            btn.setToolTip("Possibly a name: anonymize it everywhere")
            btn.clicked.connect(lambda _=False, w=word: self._dialog.anonymize_word(w))
            self.suggestions.addWidget(btn)
        self.suggestions.addStretch()


# ── the dialog ───────────────────────────────────────────────────────────


class OnlineCheckDialog(QDialog):
    show_requested = Signal(object)  # ats.Location on the real resume
    results_ready = Signal(object)  # list[(Provider, run.Checked | str)]

    def __init__(self, main: dict, config: OnlineConfig, parent=None, *,
                 results: list | None = None, send: SendFn | None = None,
                 confirm: ConfirmFn | None = None, rng: random.Random | None = None,
                 keyword_library: tuple[str, ...] = (),
                 remember: Callable[[list[str], bool], None] | None = save_selection,
                 sample: bool = False, library_main: dict | None = None):
        super().__init__(parent)
        self.sample = sample
        self._library_main = library_main  # sample: the leak scan's values
        self.wording = SAMPLE if sample else RESUME
        self.setWindowTitle(self.wording.title)
        self.resize(1500, 1000)
        self._main = main  # read only: prepare() anonymizes a deep copy
        self._config = config
        self._send_fn: SendFn = send or network_send
        self._confirm: ConfirmFn = confirm or ask_to_send
        self._rng = rng
        self._keyword_library = keyword_library
        self._remember = remember
        self._providers: list[Provider] = []
        self.outgoing: Outgoing | None = None
        self.review: ReviewState | None = None
        self.review_error = ""
        self._acks: set[leak.Hit] = set()
        self._rows: dict[FieldPath, FieldRow] = {}
        self._loop: RenderLoop | None = None
        self._tasks: set[QRunnable] = set()
        self.sent: list[run.Prepared] = []
        self.results: dict[str, tuple[Provider, object]] = {}

        self._stack = QStackedWidget()
        lay = QVBoxLayout(self)
        lay.addWidget(self._stack)
        self._build_choose()
        self._build_review()
        self._build_results()
        if results:
            self._show_results(results)

    # ── page 1: choose ────────────────────────────────────────────────

    def _build_choose(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.addWidget(section_title("Check online"))
        info = QLabel(self.wording.intro)
        info.setWordWrap(True)
        lay.addWidget(info)
        self._choices: list[tuple[QCheckBox, Provider]] = []
        remembered = set(self._config.last_selection)
        ready = self._config.enabled_providers()
        self.all_box = QCheckBox(f"Run all online checks  ({len(ready)} provider"
                                 f"{'s' if len(ready) != 1 else ''} set up)")
        self.all_box.setToolTip("Every provider set up in Settings → Online checker, "
                                "including ones you add later. Untick to pick providers.")
        lay.addWidget(self.all_box)
        for provider in ready:
            strategy = STRATEGIES.get(provider.strategy)
            sends = sorted(strategy.sends(provider.options)) if strategy else []
            box = QCheckBox(f"{provider.name}  ({provider.host}; receives "
                            f"{', '.join(SENDS_LABEL[s] for s in sends) or 'nothing'})")
            box.setChecked(provider.id in remembered or not remembered)
            box.toggled.connect(self._update_next)
            box.setContentsMargins(24, 0, 0, 0)
            lay.addWidget(box)
            self._choices.append((box, provider))
        self._picked = {p.id for box, p in self._choices if box.isChecked()}
        self.all_box.setChecked(self._config.select_all or not remembered)
        self._choose_status = QLabel("")
        self._choose_status.setWordWrap(True)
        self._choose_status.setStyleSheet("color: #f38ba8;")
        lay.addWidget(self._choose_status)
        lay.addStretch()
        row = QHBoxLayout()
        row.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        self.next_btn = primary_btn(self.wording.next_label)
        self.next_btn.clicked.connect(self.start_review)
        row.addWidget(cancel)
        row.addWidget(self.next_btn)
        lay.addLayout(row)
        self._stack.addWidget(page)
        self._apply_all(self.all_box.isChecked())
        self.all_box.toggled.connect(self._apply_all)

    def _apply_all(self, on: bool) -> None:
        """All: every provider ticked and greyed out; off: back to the picks
        made before (the individual boxes are enabled again)."""
        if on and self._choices and all(box.isEnabled() for box, _p in self._choices):
            self._picked = {p.id for box, p in self._choices if box.isChecked()}
        for box, provider in self._choices:
            box.blockSignals(True)
            box.setChecked(on or provider.id in self._picked)
            box.setEnabled(not on)
            box.blockSignals(False)
        self._update_next()

    def _update_next(self) -> None:
        self.next_btn.setEnabled(any(box.isChecked() for box, _p in self._choices))

    def select(self, provider_ids: list[str]) -> None:
        """Pick these providers (and not "Run all online checks")."""
        self.all_box.setChecked(False)
        for box, provider in self._choices:
            box.setChecked(provider.id in provider_ids)

    def select_all(self, on: bool = True) -> None:
        self.all_box.setChecked(on)

    def chosen(self) -> list[Provider]:
        if self.all_box.isChecked():
            return [p for _box, p in self._choices]
        return [p for box, p in self._choices if box.isChecked()]

    def start_review(self) -> None:
        """Anonymize the resume (nothing is sent) and show the review page."""
        self._providers = self.chosen()
        if not self._providers:
            return
        if self._remember is not None:
            self._remember([p.id for p in self._providers], self.all_box.isChecked())
        try:
            if self.sample:
                self.outgoing = run.prepare_sample(self._main, self._library_main,
                                                   rules=self._config.field_rules)
            else:
                self.outgoing = run.prepare(self._main, rng=self._rng,
                                            keyword_library=self._keyword_library,
                                            rules=self._config.field_rules)
        except AnonymizeError as e:
            self._choose_status.setText(f"The resume could not be anonymized safely: {e}")
            return
        self._fill_review()
        self._stack.setCurrentIndex(1)
        self._loop = RenderLoop(self.outgoing.main_json, scope="all", parent=self, check=False)
        self._loop.rendered.connect(self._on_rendered)
        self._loop.failed.connect(self._on_render_failed)
        self._outgoing_changed(rebuild_rows=False)

    # ── page 2: review ────────────────────────────────────────────────

    def _build_review(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        head = QLabel(self.wording.review_head)
        head.setWordWrap(True)
        lay.addWidget(head)
        vsplit = QSplitter(Qt.Orientation.Vertical)
        hsplit = QSplitter(Qt.Orientation.Horizontal)
        self._fields_box = QWidget()
        self._fields_lay = QVBoxLayout(self._fields_box)
        fields_scroll = QScrollArea()
        fields_scroll.setWidgetResizable(True)
        fields_scroll.setWidget(self._fields_box)
        self._fields_scroll = fields_scroll
        self.preview = PdfPreviewWidget()
        hsplit.addWidget(fields_scroll)
        hsplit.addWidget(self.preview)
        hsplit.setSizes([700, 700])
        vsplit.addWidget(hsplit)
        self._details = QWidget()
        self._details_lay = QVBoxLayout(self._details)
        details_scroll = QScrollArea()
        details_scroll.setWidgetResizable(True)
        details_scroll.setWidget(self._details)
        vsplit.addWidget(details_scroll)
        vsplit.setSizes([650, 300])
        lay.addWidget(vsplit, 1)
        self.reviewed = QCheckBox("I reviewed what will be sent")
        self.reviewed.toggled.connect(self._update_send)
        self.send_status = QLabel("")
        self.send_status.setWordWrap(True)
        self.send_status.setStyleSheet("color: #f9e2af;")
        row = QHBoxLayout()
        back = QPushButton("← Back")
        back.clicked.connect(self._back_to_choose)
        self.send_btn = primary_btn("Send")
        self.send_btn.clicked.connect(self.send)
        row.addWidget(back)
        row.addWidget(self.send_status, 1)
        row.addWidget(self.reviewed)
        row.addWidget(self.send_btn)
        lay.addLayout(row)
        self._stack.addWidget(page)

    def _fill_review(self) -> None:
        _clear(self._fields_lay)
        self._rows = {}
        for item in self.outgoing.fields():
            row = FieldRow(item, self)
            row.edited.connect(self.set_field)
            self._fields_lay.addWidget(row)
            self._rows[item.path] = row
        self._fields_lay.addStretch()

    def field_row(self, path: FieldPath) -> FieldRow | None:
        return self._rows.get(path)

    # edits (only the outgoing copy changes)

    def set_field(self, path: FieldPath, text: str) -> None:
        self.outgoing.set_text(path, text)
        self._outgoing_changed(rebuild_rows=False, only=path)

    def reset_field(self, path: FieldPath) -> None:
        self.outgoing.reset(path)
        self._outgoing_changed()

    def anonymize_field(self, path: FieldPath) -> None:
        self.outgoing.anonymize_field(path)
        self._outgoing_changed()

    def anonymize_word(self, word: str) -> None:
        self.outgoing.anonymize_word(word)
        self._outgoing_changed()

    def _outgoing_changed(self, rebuild_rows: bool = True, only: FieldPath | None = None) -> None:
        """Every change: the old requests, scan, acknowledgements and tick are void."""
        self.review = None
        self.review_error = ""
        self._acks.clear()
        self.reviewed.setChecked(False)
        if rebuild_rows:
            for path, row in self._rows.items():
                row.set_text(self.outgoing.text(path))
        self._decorate(only)
        _clear(self._details_lay)
        self._details_lay.addWidget(QLabel("Preparing the outgoing PDF and requests…"))
        self._loop.request()
        self._update_send()

    def _decorate(self, only: FieldPath | None = None) -> None:
        needles = [h.needle for h in (self.review.hits if self.review else ()) if h.needle]
        for path, row in self._rows.items():
            if only is not None and path != only:
                continue
            text = self.outgoing.text(path)
            leaks = [(m.start(), m.end(), RED, f"original value: {n}") for n in needles
                     for m in re.finditer(re.escape(n), text, re.I)]
            row.decorate(self.outgoing.spans(path), leaks)

    # render → review task

    def _on_rendered(self, token: int, rendered) -> None:
        if self.outgoing is None or self._loop is None:
            return
        self.preview.load_bytes(rendered.pdf)
        if self._loop.dirty or rendered.main_json != self.outgoing.main_json():
            return  # a newer edit is on its way
        task = _ReviewTask(rendered.pdf, rendered.main_json, list(self._providers),
                           leak.needles(self.outgoing.anonymized, self.outgoing.manual))
        task.sigs.done.connect(self._on_review)
        self._start(task)

    def _on_render_failed(self, token: int, message: str) -> None:
        if self.outgoing is None:
            return
        self.review_error = f"The outgoing PDF failed to render: {message.splitlines()[0]}"
        self._update_send()

    def _on_review(self, state: object) -> None:
        if self.outgoing is None or self._loop is None:
            return  # dropped meanwhile (Back, Close, Check again)
        if isinstance(state, str):
            if not self._loop.busy():
                self.review_error = f"Could not prepare the requests: {state}"
                self._update_send()
            return
        if not self._loop.idle() or state.main_json != self.outgoing.main_json():
            return  # built for an older state
        self.review = state
        self._show_details()
        self._decorate()
        self._update_send()

    def _show_details(self) -> None:
        _clear(self._details_lay)
        lay = self._details_lay
        if note := proxy_note():
            lay.addWidget(_note(note))
        for prepared in self.review.prepared:
            lay.addWidget(self._request_box(prepared))
        lay.addWidget(section_title("Leak scan"))
        if not self.review.hits:
            lay.addWidget(_note("No original value found in the PDF, its text or the requests.",
                                "#a6e3a1"))
        for hit in self.review.hits:
            lay.addWidget(self._hit_row(hit))
        lay.addStretch()

    def _request_box(self, prepared: run.Prepared) -> QWidget:
        box = QFrame()
        box.setFrameShape(QFrame.Shape.StyledPanel)
        lay = QVBoxLayout(box)
        title = QLabel(f"<b>{_esc(prepared.provider.name)}</b> — {_esc(calls_text(prepared))}")
        lay.addWidget(title)
        if prepared.request is None:
            lay.addWidget(_note(f"Cannot build the request: {prepared.error}. Go back and "
                                "deselect this provider, or fix it in Settings.", "#f38ba8"))
            return box
        several = len(prepared.steps) > 1
        for index, step in enumerate(prepared.steps, 1):
            req = step.shown()
            if several:
                later = "" if isinstance(step.request, HttpRequest) else \
                    " (built from the upload's response: its file id replaces the placeholder)"
                lay.addWidget(_note(f"{index}. {step.label}{later}"
                                    + (" — also after a failure" if step.cleanup else ""),
                                    "#cdd6f4"))
            lines = [f"{req.method} {req.url}",
                     *(f"{name}: {value}" for name, value in req.shown_headers()),
                     *(f"part '{part.name}': {part.content_type}, {part.size:,} bytes"
                       for part in req.parts),
                     f"body: {len(req.body):,} bytes, SHA-256 {req.short_hash}…"]
            detail = QLabel("\n".join(lines))
            detail.setTextFormat(Qt.TextFormat.PlainText)
            detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            detail.setStyleSheet("font-family: monospace; font-size: 15px;")
            lay.addWidget(detail)
            for part in req.parts:
                if part.preview:
                    view = QPushButton(f"View '{part.name}'")
                    view.clicked.connect(
                        lambda _=False, p=part: _show_text(self, p.name, p.preview))
                    lay.addWidget(view, 0, Qt.AlignmentFlag.AlignLeft)
                elif part.content_type == "application/pdf":
                    lay.addWidget(_note(f"'{part.name}' is the PDF shown above."))
        return box

    def _hit_row(self, hit: leak.Hit) -> QWidget:
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        what = (f"Unchecked: {hit.excerpt}" if not hit.needle else
                f"{hit.label} “{hit.needle}” found in {hit.where}: …{hit.excerpt}…")
        label = QLabel(what)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setStyleSheet("color: #f38ba8;")
        lay.addWidget(label, 1)
        if hit.needle:
            edit = QPushButton("Edit")
            edit.clicked.connect(lambda _=False, n=hit.needle: self.focus_needle(n))
            lay.addWidget(edit)
        ack = QCheckBox("Not private, send anyway")
        ack.toggled.connect(lambda on, h=hit: self.acknowledge(h, on))
        lay.addWidget(ack)
        return row

    def acknowledge(self, hit: leak.Hit, on: bool = True) -> None:
        if on:
            self._acks.add(hit)
        else:
            self._acks.discard(hit)
        self._update_send()

    def focus_needle(self, needle: str) -> None:
        for path, row in self._rows.items():
            if needle.lower() in self.outgoing.text(path).lower():
                row.editor.setFocus()
                self._fields_scroll.ensureWidgetVisible(row)
                return

    def _back_to_choose(self) -> None:
        self._drop_outgoing()
        self._stack.setCurrentIndex(0)

    # the send gate

    def send_problems(self) -> list[str]:
        """Why Send is disabled ([] when it may be pressed)."""
        if not self._providers or self.outgoing is None:
            return ["Select at least one provider."]
        if self.review_error:
            return [self.review_error]
        if self._loop is None or not self._loop.idle() or self.review is None \
                or self.review.main_json != self.outgoing.main_json():
            return ["Preparing the outgoing PDF and requests…"]
        out = []
        if any(p.request is None for p in self.review.prepared):
            out.append("A provider's request could not be built (see below).")
        open_hits = [h for h in self.review.hits if h not in self._acks]
        if open_hits:
            out.append(f"{len(open_hits)} leak-scan hit(s): edit them away or mark them "
                       "'Not private, send anyway'.")
        if not self.reviewed.isChecked():
            out.append("Tick 'I reviewed what will be sent'.")
        return out

    def _update_send(self) -> None:
        problems = self.send_problems()
        n = len(self._providers)
        self.send_btn.setText(f"Send to {n} provider{'s' if n != 1 else ''}")
        self.send_btn.setEnabled(not problems)
        self.send_status.setText(problems[0] if problems else
                                 "Ready: Send sends exactly what is shown here.")

    def send(self) -> bool:
        """Send the reviewed requests (after one more confirmation)."""
        if self.send_problems() or self.sent:
            return False
        review = self.review
        if not self._confirm(self, list(review.prepared), self.wording.what):
            return False
        if self.review is not review or self.send_problems():
            return False  # changed while the confirmation was open
        self.sent = list(review.prepared)
        self._stack.setCurrentIndex(2)
        self._results_status.setText("Sending… Closing this window stops waiting; requests "
                                     "already sent may have been received.")
        _clear(self._results_lay)
        self._panels: dict[str, tuple[QLabel, AtsPanel]] = {}
        for prepared in self.sent:
            self._add_result_box(prepared.provider, "sending…")
            task = _SendTask(prepared, review.payload, self.outgoing, self._send_fn)
            task.sigs.result.connect(self._on_result)
            self._start(task)
        return True

    # ── page 3: results ───────────────────────────────────────────────

    def _build_results(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.addWidget(section_title("Online check results"))
        self._results_status = QLabel("")
        self._results_status.setWordWrap(True)
        lay.addWidget(self._results_status)
        box = QWidget()
        self._results_lay = QVBoxLayout(box)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(box)
        lay.addWidget(scroll, 1)
        row = QHBoxLayout()
        again = QPushButton("Check again")
        again.setToolTip("A new anonymized copy, a new review and a new confirmation")
        again.clicked.connect(self._check_again)
        close = primary_btn("Close")
        close.clicked.connect(self.accept)
        row.addWidget(again)
        row.addStretch()
        row.addWidget(close)
        lay.addLayout(row)
        self._stack.addWidget(page)
        self._panels = {}

    def _add_result_box(self, provider: Provider, status: str) -> None:
        title = QLabel(f"<b>{_esc(provider.name)}</b> — {_esc(status)}")
        table = ReadTable(provider.name)
        table.show_requested.connect(self._show_location)
        table.hide()
        panel = AtsPanel()
        panel.setMinimumHeight(260)
        panel.show_requested.connect(self._show_location)
        self._results_lay.addWidget(title)
        self._results_lay.addWidget(table)
        self._results_lay.addWidget(panel)
        self._panels[provider.id] = (title, panel, table)

    def _on_result(self, provider_id: str, result: object, seconds: float) -> None:
        provider = next(p.provider for p in self.sent if p.provider.id == provider_id)
        self.results[provider_id] = (provider, result)
        self._show_result(provider, result, f"done in {seconds:.1f} s")
        if len(self.results) == len(self.sent):
            self._results_status.setText(self.wording.done)
            self._drop_outgoing()  # the anonymized copy and needles are no longer needed
            self.results_ready.emit([self.results[p.provider.id] for p in self.sent])

    def _show_result(self, provider: Provider, result: object, status: str) -> None:
        title, panel, table = self._panels[provider.id]
        if isinstance(result, run.Checked):
            notes = "".join(f"<br><span style='color:#f9e2af'>{_esc(n)}</span>"
                            for n in result.notes)
            title.setText(f"<b>{_esc(provider.name)}</b> — {_esc(status)}{notes}")
            table.set_rows(result.rows)
            table.setVisible(bool(result.rows))
            panel.set_report(result.report)
        else:
            title.setText(f"<b>{_esc(provider.name)}</b> — error: {_esc(str(result))}")
            panel.set_unknown("No findings: the check failed.")

    def _show_results(self, results: list) -> None:
        _clear(self._results_lay)
        self._panels = {}
        self._results_status.setText("Results of the last online check.")
        for provider, result in results:
            self._add_result_box(provider, "")
            self._show_result(provider, result, "done")
        self._stack.setCurrentIndex(2)

    def _show_location(self, location) -> None:
        self.show_requested.emit(location)
        self.accept()

    def _check_again(self) -> None:
        self._drop_outgoing()
        self.sent, self.results = [], {}
        self._choose_status.setText("")
        self._stack.setCurrentIndex(0)

    # ── lifetime ──────────────────────────────────────────────────────

    def page(self) -> str:
        return ("choose", "review", "results")[self._stack.currentIndex()]

    def _start(self, task: QRunnable) -> None:
        self._tasks.add(task)
        task.sigs.done.connect(lambda *_a, t=task: self._tasks.discard(t))
        task.sigs.result.connect(lambda *_a, t=task: self._tasks.discard(t))
        QThreadPool.globalInstance().start(task)

    def _drop_outgoing(self) -> None:
        """Forget the anonymized copy (and with it the original values it maps)."""
        if self._loop is not None:
            self._loop.deleteLater()
            self._loop = None
        self.outgoing, self.review, self.review_error = None, None, ""
        self._acks.clear()
        self._rows = {}
        _clear(self._fields_lay)
        _clear(self._details_lay)
        self.preview.clear()
        self.reviewed.setChecked(False)

    def done(self, result: int) -> None:  # accept / reject / close
        self._drop_outgoing()
        super().done(result)


# ── helpers ──────────────────────────────────────────────────────────────


class ReadTable(QTableWidget):
    """What the provider read, field by field, next to what the resume says
    (ats_online/compare.py Rows, mapped back). Double-click: Show."""

    show_requested = Signal(object)  # Location
    MARKS = {OK: ("✓", GREEN), EXTRA: ("≈", AMBER)}

    def __init__(self, provider_name: str, parent=None):
        super().__init__(0, 4, parent)
        self.setHorizontalHeaderLabels(["", "Field", "Your resume", f"{provider_name} read"])
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setWordWrap(True)
        self.verticalHeader().hide()
        header = self.horizontalHeader()
        for col, mode in enumerate((QHeaderView.ResizeMode.ResizeToContents,
                                    QHeaderView.ResizeMode.ResizeToContents,
                                    QHeaderView.ResizeMode.Stretch,
                                    QHeaderView.ResizeMode.Stretch)):
            header.setSectionResizeMode(col, mode)
        self.setToolTip("Double-click a row to show the field in the editor.")
        self.rows: tuple[Row, ...] = ()
        self.cellDoubleClicked.connect(self._double_clicked)

    def set_rows(self, rows: tuple[Row, ...]) -> None:
        self.rows = rows
        self.setRowCount(len(rows))
        for i, row in enumerate(rows):
            mark, color = self.MARKS.get(row.status, ("✗", RED))
            cells = (mark, f"{row.area} · {row.label}" if row.area != row.label else row.label,
                     row.sent, row.read or "(nothing)")
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                if col == 0:
                    item.setBackground(color)
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.setItem(i, col, item)
        self.resizeRowsToContents()
        height = self.horizontalHeader().height() + 4 + sum(
            self.rowHeight(i) for i in range(len(rows)))
        self.setMinimumHeight(min(height, 420))

    def mark(self, index: int) -> str:
        return self.item(index, 0).text()

    def _double_clicked(self, index: int, _col: int) -> None:
        if 0 <= index < len(self.rows) and self.rows[index].location is not None:
            self.show_requested.emit(self.rows[index].location)


def _clear(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        if item.widget() is not None:
            item.widget().deleteLater()
        elif item.layout() is not None:
            _clear(item.layout())


def _esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _note(text: str, color: str = "#a6adc8") -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setStyleSheet(f"color: {color};")
    return label


def _show_text(parent: QWidget, title: str, text: str) -> None:
    dlg = QDialog(parent)
    dlg.setWindowTitle(f"Part '{title}' as sent")
    dlg.resize(900, 700)
    lay = QVBoxLayout(dlg)
    view = QPlainTextEdit(text)
    view.setReadOnly(True)
    lay.addWidget(view)
    dlg.open()
