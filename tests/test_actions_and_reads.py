"""Human actions, two-read scans (with fixture reads, no AI) and the ledger lock."""
import json
import threading
from decimal import Decimal as D

import pytest

from app import actions
from app.models import InvoiceRead
from app.pipeline import runner
from app.pipeline.read import ReadOutcome
from tests.helpers import SAMPLES, codes, compose, ledger_line, load, run_bytes, sample


def _truth(sample_id: str) -> dict:
    man = json.loads((SAMPLES / "manifest.json").read_text(encoding="utf-8"))
    return next(m for m in man if m["id"] == sample_id)["truth"]


def _fake_reads(monkeypatch, a: dict, b: dict):
    def fake(pdf_bytes, doc, read_type, reader=None):
        return ReadOutcome(ok=True, reads=[InvoiceRead(**a), InvoiceRead(**b)],
                           metas=[{"variant": "A", "model": "fixture"}, {"variant": "B", "model": "fixture"}], reader="claude")
    monkeypatch.setattr(runner, "read_document", fake)


def test_scan_with_agreeing_reads_returns_inconsistent(fresh, monkeypatch):
    t = _truth("edge4")
    _fake_reads(monkeypatch, t, t)
    r = run_bytes((SAMPLES / "OTD-90231-scan.pdf").read_bytes(), "scan.pdf")
    assert r["read_type"] == "scanned"
    assert r["d"]["read_assurance"]["level"] == "verified"
    assert r["disposition"] == "RETURN" and codes(r)[0] == "DOC_INCONSISTENT"


def test_scan_with_disagreeing_reads_holds_for_that_field(fresh, monkeypatch):
    a = _truth("edge4")
    b = {**a, "subtotal": "1,787.00"}  # the blurred copy: reads disagree on one field
    _fake_reads(monkeypatch, a, b)
    monkeypatch.setattr(runner, "submit", runner.run_sync)
    r = run_bytes((SAMPLES / "OTD-90231-blurred-scan.pdf").read_bytes(), "blurred.pdf")
    assert r["disposition"] == "HOLD" and codes(r) == ["CONFIRM_VALUE"]
    assert r["d"]["reasons"][0]["evidence"]["fields"] == ["subtotal"]
    # a person confirms the printed value; re-evaluation now blames the document, not the read
    new = load(actions.confirm(r["id"], "pytest", {"subtotal": "1,767.00"}))
    assert new["disposition"] == "RETURN" and codes(new)[0] == "DOC_INCONSISTENT"


def test_scanned_resend_is_a_duplicate(fresh, monkeypatch):
    t = _truth("edge2b")
    _fake_reads(monkeypatch, t, t)
    r = run_bytes((SAMPLES / "CH-10058-notice-scan.pdf").read_bytes(), "scan.pdf")
    assert r["disposition"] == "RETURN" and codes(r)[0] == "DUPLICATE"


def test_release_posts_the_claim(fresh):
    r = sample("BF-20452.pdf")
    actions.release(r["id"], "Dana", "PO amended to 1,050")
    after = load(r["id"])
    assert after["inv"]["status"] == "released"
    assert ledger_line("PO-4471", 1)["billed"] == 1050


def test_release_needs_a_reason(fresh):
    r = sample("BF-20452.pdf")
    with pytest.raises(actions.ActionError):
        actions.release(r["id"], "Dana", "")


def test_return_voids_the_claim_so_a_correction_can_pay(fresh):
    r = sample("BF-20452.pdf")
    actions.return_to_vendor(r["id"], "AP", "sent the draft")
    assert ledger_line("PO-4471", 1)["pending"] == 0
    assert compose("V001", "BF-20463", "PO-4471", [{"line_no": 1, "qty": "200", "unit_price": "4.20"}])["disposition"] == "PAY"


def test_pick_po_resolves_an_ambiguous_invoice(fresh, monkeypatch):
    monkeypatch.setattr(runner, "submit", runner.run_sync)
    actions.add_receipt("PO-4510", 1, "100", "2026-11-20", "RS-T3", "pytest")
    r = compose("V004", "TI-55902", "PO-4510", [{"line_no": 1, "qty": "100", "unit_price": "3.15"}], show_po=False)
    assert codes(r) == ["PO_UNRESOLVED"]
    new = load(actions.confirm(r["id"], "pytest", {"po_number": "PO-4510"}))
    assert new["disposition"] == "PAY" and new["d"]["invoice"]["po_number"] == "PO-4510"


def test_policy_change_moves_a_reevaluated_hold(fresh, monkeypatch):
    monkeypatch.setattr(runner, "submit", runner.run_sync)
    r = sample("BF-20452.pdf")
    actions.save_policy({"qty_tolerance_pct": "5"}, "pytest")
    new = load(actions.reevaluate(r["id"], "pytest"))
    assert new["disposition"] == "PAY"
    actions.save_policy({"qty_tolerance_pct": "0"}, "pytest")


def _race(pdfs):
    ids = [runner.create_run(p, f"race{i}.pdf", "upload") for i, p in enumerate(pdfs)]
    ts = [threading.Thread(target=runner.run_sync, args=(i,)) for i in ids]
    [t.start() for t in ts]
    [t.join() for t in ts]
    return [load(i) for i in ids]


def test_concurrent_near_duplicates_cannot_both_pay(fresh):
    """Same content, numbers one character apart, enough balance for both: one pays, one returns."""
    from tools.make_invoices import compose_spec, render
    from datetime import date
    pdfs = [render(compose_spec("V002", f"NP-9910{i}", date(2026, 11, 30), "PO-4560",
                                [{"line_no": 1, "qty": "10", "unit_price": "42.00"}], template="classic")) for i in range(2)]
    runs = _race(pdfs)
    assert sorted(r["disposition"] for r in runs) == ["PAY", "RETURN"]
    assert ledger_line("PO-4560", 1)["billed"] == 10


def test_two_invoices_cannot_claim_the_same_balance(fresh):
    """200 boxes open; two different invoices of 150 and 140 race. The lock lets exactly one pay."""
    from tools.make_invoices import compose_spec, render
    from datetime import date
    pdfs = [render(compose_spec("V001", num, date(2026, 11, 2 + i), "PO-4471",
                                [{"line_no": 1, "qty": q, "unit_price": "4.20"}], template="classic"))
            for i, (num, q) in enumerate([("BF-31001", "150"), ("BF-47222", "140")])]
    runs = _race(pdfs)
    assert sorted(r["disposition"] for r in runs) == ["HOLD", "PAY"]
    l = ledger_line("PO-4471", 1)
    assert l["billed"] + l["pending"] == 1090 and l["billed"] in (940, 950)


def test_decide_safety_net_never_pays_on_unverifiable():
    from app.pipeline.decide import _finish, DecisionInput
    from app.seed import DEFAULT_POLICY
    rec = _finish({}, [], [{"id": "lines.mapped", "label": "x", "result": "unverifiable", "fields": []}], [],
                  DecisionInput(policy=DEFAULT_POLICY), None)
    assert rec["disposition"] == "HOLD"


def test_explain_guard_rejects_unknown_numbers():
    from app.pipeline.explain import guard, record_numbers
    allowed = record_numbers({"a": "210.00", "b": 50, "due": "2026-11-20"})
    assert guard("Over by 50 boxes ($210.00), due 20 Nov 2026", allowed) == []
    assert guard("Over by 55 boxes", allowed) == ["55"]
