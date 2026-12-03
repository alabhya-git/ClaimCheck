"""M0: is the AI read verifiable enough that nothing misread ever reaches the ledger?

    ANTHROPIC_API_KEY=... python -m tools.m0_read_check            # 24 PDFs, two reads each
    python -m tools.m0_read_check --limit 4                        # a cheap smoke test

Two templates x six invoices x (text, scan) = 24 PDFs with ground truth. Each is
read twice. For every critical field the script records whether the read was
right and, when it was wrong, whether verification caught it: on a text PDF by
grounding on the text layer, on a scan by the second read disagreeing, and on
both by arithmetic.

Go:    no critical-field error passes every check, and >= 85% of scans verify.
No-go: any silent misread. Then add a local OCR layer as a third check, or route
       every scan to "confirm value", and re-test.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from decimal import Decimal

from app import config
from app.models import InvoiceRead
from app.money import parse_amount, parse_date, parse_qty
from app.pipeline import intake
from app.pipeline.read import _read_once
from app.pipeline.verify import verify
from app.seed import DEFAULT_POLICY
from tools.make_invoices import demo_specs, render, to_scan, truth

CRITICAL = ["vendor_name", "invoice_number", "invoice_date_printed", "po_reference", "subtotal", "tax_amount", "total"]


def same(field: str, a: str, b: str) -> bool:
    a, b = (a or "").strip(), (b or "").strip()
    if field in ("subtotal", "tax_amount", "total", "amount", "unit_price"):
        return parse_amount(a) == parse_amount(b)
    if field == "quantity":
        return parse_qty(a) == parse_qty(b)
    if field == "invoice_date_printed":
        return parse_date(a)[0] == parse_date(b)[0]
    return a.upper() == b.upper()


def compare(read: InvoiceRead, t: dict) -> list[str]:
    wrong = [f for f in CRITICAL if not same(f, getattr(read, f), t[f])]
    if len(read.lines) != len(t["lines"]):
        wrong.append("lines")
    else:
        for i, (a, b) in enumerate(zip(read.lines, t["lines"])):
            for f in ("quantity", "unit_price", "amount"):
                if not same(f, getattr(a, f), b[f]):
                    wrong.append(f"lines[{i}].{f}")
    return wrong


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if not config.has_ai_credentials():
        print("M0 needs ANTHROPIC_API_KEY: it measures the model's reads. Nothing was called.")
        return 2
    docs = []
    for tpl in ("classic", "modern"):
        for key, spec in demo_specs().items():
            spec.template = tpl
            pdf = render(spec)
            t = truth(spec)
            docs.append((f"{key}/{tpl}/text", pdf, t, "text"))
            docs.append((f"{key}/{tpl}/scan", to_scan(pdf, seed=hash(key + tpl) % 1000), t, "scanned"))
    if a.limit:
        docs = docs[: a.limit]
    rows, silent, scans, scans_ok, cost, failed = [], 0, 0, 0, 0.0, 0
    for name, pdf, t, kind in docs:
        info = intake.inspect(pdf)
        if kind == "scanned":
            scans += 1  # every attempted scan is in the denominator, read or not
        r1 = _read_once(pdf, "A")
        r2 = _read_once(pdf, "B") if kind == "scanned" else None
        cost += r1.meta.get("cost_usd", 0) + (r2.meta.get("cost_usd", 0) if r2 else 0)
        if not r1.ok or (r2 and not r2.ok):
            failed += 1
            rows.append({"doc": name, "error": r1.error or (r2 and r2.error)})
            print(f"{name:34} READ FAILED     {r1.error or (r2 and r2.error)}")
            continue
        reads = [r1.parsed] + ([r2.parsed] if r2 else [])
        v = verify(reads, info["read_type"], info["doc"], DEFAULT_POLICY)
        wrong = compare(r1.parsed, t)
        arith_fail = bool(v.arithmetic_failed)
        caught, missed = [], []
        for f in wrong:
            path = {"invoice_date_printed": "invoice_date"}.get(f, f)
            fc = v.fields.get(path)
            flagged = (fc is not None and fc.status != "verified") or arith_fail
            (caught if flagged else missed).append(f)
        silent += len(missed)
        if kind == "scanned":
            scans_ok += v.verified
        rows.append({"doc": name, "verified": v.verified, "wrong": wrong, "caught": caught, "silent": missed,
                     "arith_fail": arith_fail, "ms": r1.meta.get("duration_ms")})
        mark = "SILENT MISREAD" if missed else ("caught" if wrong else "exact")
        print(f"{name:34} {'verified' if v.verified else 'unverified':10} {mark:15} {', '.join(wrong)}")
    scan_rate = scans_ok / scans if scans else 0.0
    if failed:
        verdict = "INCOMPLETE"  # a read that never happened proves nothing either way
    elif silent == 0 and scans and scan_rate >= 0.85:
        verdict = "GO"
    else:
        verdict = "NO-GO"
    go = verdict == "GO"
    summary = {"documents": len(docs), "read_failures": failed, "silent_misreads": silent, "scans": scans,
               "scans_verified": scans_ok, "scan_verified_rate": round(scan_rate, 3), "cost_usd": round(cost, 4),
               "verdict": verdict}
    print(json.dumps(summary, indent=2))
    out = config.ROOT / "eval" / "results" / f"m0-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"summary": summary, "rows": rows}, indent=2, default=str), encoding="utf-8")
    return 0 if go else (3 if verdict == "INCOMPLETE" else 1)


if __name__ == "__main__":
    raise SystemExit(main())
