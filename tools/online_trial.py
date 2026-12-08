"""
tools/online_trial.py
Try the built-in online ATS providers (Affinda, Eden AI) with your accounts
from Settings → Online checker, sending ONLY the synthetic sample resume
(resume/sample.py, "Alex Example"); there is no option to send anything else.
Saves what was sent and the raw responses, so the response reading can be
written against real data. Instructions: docs/ats-online-trial.md.

    uv run python tools/online_trial.py --provider edenai --dry-run
    uv run python tools/online_trial.py --provider affinda --variant both

Nothing is sent before you type "send" for that provider. Network: only the
provider's own host, through ats_online/transport.py (no redirects, https
only), one budgeted call per step. API keys are never printed or written.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ats_online.accounts import ACCOUNTS  # noqa: E402
from ats_online.config import OnlineConfig, url_host  # noqa: E402
from ats_online.providers import PROVIDERS  # noqa: E402
from ats_online.providers._http import Step  # noqa: E402
from ats_online.strategies._base import HttpRequest, HttpResponse, StrategyError  # noqa: E402

VARIANTS = ("plain", "anonymized")


def render_samples(variants: list[str], out: Path) -> dict[str, bytes]:
    """The sample resume (and/or a freshly anonymized copy) as PDF + text files."""
    import json as _json

    from PySide6.QtGui import QGuiApplication

    from ats_online import run
    from pdf.extract import pdf_facts
    from resume.render import render_full
    from resume.sample import sample_main

    _app = QGuiApplication.instance() or QGuiApplication(sys.argv)  # noqa: F841 (QtPdf)
    pdfs = {}
    for variant in variants:
        main = sample_main()
        if variant == "anonymized":
            main = run.prepare(main).main  # fresh OS randomness every run
        pdf = render_full(_json.dumps(main)).pdf
        (out / f"sample-{variant}.pdf").write_bytes(pdf)
        (out / f"sample-{variant}.txt").write_text("\n".join(pdf_facts(pdf).pages))
        pdfs[variant] = pdf
    return pdfs


def describe(request: HttpRequest) -> dict:
    """What a request carries, for the screen and the log: no secret values."""
    info = {"method": request.method, "url": request.url, "headers": request.shown_headers(),
            "body_bytes": len(request.body), "body_sha256": request.body_sha256,
            "parts": [{"name": p.name, "type": p.content_type, "bytes": p.size,
                       **({"value": p.preview} if p.preview and p.name != "json" else {})}
                      for p in request.parts]}
    if any(p.name == "json" for p in request.parts):
        info["json"] = json.loads(request.body)
    return info


def show_plan(pid: str, variant: str, steps: list[Step]) -> None:
    print(f"\n── {ACCOUNTS[pid].name} · sample-{variant}.pdf ──")
    for n, step in enumerate(steps, 1):
        if isinstance(step.request, HttpRequest):
            r = step.request
            fields = ", ".join(f"{p.name}={p.preview!r}" if p.preview else
                               f"{p.name}=<{p.content_type}, {p.size} bytes>" for p in r.parts)
            print(f"  {n}. {step.label}\n     {r.method} {r.url}\n     {fields}")
        else:
            print(f"  {n}. {step.label}  (built from the previous response)")


def run_steps(pid: str, steps: list[Step], send, out: Path, tag: str) -> list[dict]:
    """Send the steps in order; after a failure only cleanup steps still run."""
    host = None
    done: list[HttpResponse] = []
    log: list[dict] = []
    failed = False
    for n, step in enumerate(steps, 1):
        if failed and not step.cleanup:
            log.append({"step": n, "label": step.label, "skipped": "an earlier step failed"})
            continue
        try:
            request = step.request if isinstance(step.request, HttpRequest) else step.request(done)
        except (StrategyError, IndexError) as e:  # e.g. no upload to delete
            log.append({"step": n, "label": step.label, "skipped": str(e) or "nothing to do"})
            failed = True
            continue
        host = host or url_host(request.url)
        if url_host(request.url) != host:
            raise SystemExit(f"refusing: step {n} goes to {url_host(request.url)}, not {host}")
        started = time.monotonic()
        try:
            response = send(request)
        except Exception as e:  # noqa: BLE001 - TransportError and the like: log, go on
            log.append({"step": n, "label": step.label, "request": describe(request),
                        "error": f"{type(e).__name__}: {e}"})
            failed = True
            continue
        seconds = round(time.monotonic() - started, 2)
        done.append(response)
        name = f"{tag}-{n}-response.json"
        (out / name).write_bytes(response.body)
        log.append({"step": n, "label": step.label, "request": describe(request),
                    "status": response.status, "seconds": seconds, "response_file": name,
                    "response_headers": [(k, v) for k, v in response.headers
                                         if k.lower() not in ("set-cookie",)]})
        print(f"  {n}. {step.label}: HTTP {response.status} in {seconds}s → {name}")
        failed = failed or not 200 <= response.status < 300
    return log


def main(argv: list[str] | None = None, *, send=None, base: dict | None = None,
         answer=input, config: OnlineConfig | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--provider", action="append", choices=sorted(PROVIDERS),
                        required=True, help="repeat for several")
    parser.add_argument("--variant", choices=(*VARIANTS, "both"), default="plain")
    parser.add_argument("--out", type=Path, help="default: ./online-trial-<time>/")
    parser.add_argument("--dry-run", action="store_true", help="show the requests, send nothing")
    args = parser.parse_args(argv)

    cfg = config or OnlineConfig.load()
    accounts = {}
    for pid in dict.fromkeys(args.provider):
        spec, values = ACCOUNTS[pid], cfg.account(pid)
        if not spec.ready(values):
            why = spec.problems({**values, "enabled": True})
            print(f"{spec.name}: not set up in Settings → Online checker"
                  f"{' (' + why[0] + ')' if why else ' (not enabled)'}.")
            return 2
        accounts[pid] = values

    out = args.out or Path.cwd() / time.strftime("online-trial-%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    variants = list(VARIANTS) if args.variant == "both" else [args.variant]
    pdfs = render_samples(variants, out)
    print(f"Synthetic sample written to {out}/ (open the PDFs to see what goes out).")

    if send is None:
        from ats_online import transport  # the only network path; only after "send"

        def send(request: HttpRequest) -> HttpResponse:  # noqa: F811
            return transport.send(request, transport.CallBudget(1), timeout=120)

    summary = []
    for pid, account in accounts.items():
        for variant in variants:
            steps = list(PROVIDERS[pid].steps(account, pdfs[variant], (base or {}).get(pid)))
            show_plan(pid, variant, steps)
            if args.dry_run:
                continue
            if answer(f"Type 'send' to send sample-{variant}.pdf to {ACCOUNTS[pid].name}: "
                      ).strip().lower() != "send":
                print("  not sent.")
                continue
            log = run_steps(pid, steps, send, out, f"{pid}-{variant}")
            summary.append({"provider": pid, "variant": variant, "steps": log})
    (out / "trial-log.json").write_text(json.dumps(summary, indent=1))
    print(f"\nLog: {out / 'trial-log.json'} (no API keys in it).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
