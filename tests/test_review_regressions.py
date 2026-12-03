"""Regression cases from the external review (Astra), kept so they never come back.

1. A single line whose amount happens to equal the PO's open value must not post on
   amount alone: a consulting charge against a PO for cartons and film holds.
2. Sequential invoices on the same day with the same total but on different POs are
   not a "certain" duplicate: the evidence conflicts, so they hold for a person.
3. A corrected invoice says what it changed, and calls out a change of commercial terms.
"""
from datetime import date
from decimal import Decimal as D

from app import actions
from app.pipeline import runner
from tests.helpers import codes, compose, ledger_line, load, sample


def _single(vendor, number, po, desc, amount, **kw):
    return compose(vendor, number, po, [{"line_no": 0, "qty": "1", "unit_price": amount, "description": desc}], **kw)


def test_unrelated_line_equal_to_open_value_holds(fresh):
    r = _single("V002", "NP-9100", "PO-4502", "Consulting services, November", "2044.00")
    assert r["disposition"] == "HOLD" and codes(r) == ["LINE_UNMATCHED"]
    sug = r["d"]["reasons"][0]["evidence"]["bundle_suggested"]
    assert sug["po"] == "PO-4502" and D(sug["amount"]) == D("2044.00")
    assert ledger_line("PO-4502", 1)["billed"] == 0  # nothing posted


def test_documented_bundle_pays(fresh):
    r = _single("V002", "NP-9101", "PO-4502", "Cartons 24x18x12 and stretch film rolls, per PO-4502", "2044.00")
    assert r["disposition"] == "PAY", r["d"]["reasons"]
    assert {m["basis"] for m in r["d"]["mapping"]} == {"bundle"}
    l1, l2 = ledger_line("PO-4502", 1), ledger_line("PO-4502", 2)
    assert (l1["billed"], l2["billed"]) == (80, 60)


def test_bundle_named_by_packing_slip_pays(fresh):
    r = _single("V002", "NP-9102", "PO-4502", "Delivery RS-9020 complete", "2044.00")
    assert r["disposition"] == "PAY", r["d"]["reasons"]


def test_buyer_can_confirm_a_suggested_allocation(fresh, monkeypatch):
    monkeypatch.setattr(runner, "submit", runner.run_sync)
    r = _single("V002", "NP-9103", "PO-4502", "Consulting services, November", "2044.00")
    assert codes(r) == ["LINE_UNMATCHED"]
    assert not actions.can_release_run(r["id"])[0]
    new = load(actions.confirm(r["id"], "Priya (buyer)", {"bundle": "PO-4502"}))
    assert new["disposition"] == "PAY"
    assert all("confirmed by Priya (buyer)" in m["note"] for m in new["d"]["mapping"])


def test_sequential_invoices_on_different_pos_hold_instead_of_returning(fresh):
    actions.add_receipt("PO-4510", 1, "100", "2026-11-20", "RS-T9", "pytest")
    first = compose("V004", "TI-60001", "PO-4495", [{"line_no": 2, "qty": "10", "unit_price": "3.15"}],
                    inv_date=date(2026, 11, 25))
    assert first["disposition"] == "PAY"
    second = compose("V004", "TI-60002", "PO-4510", [{"line_no": 1, "qty": "10", "unit_price": "3.15"}],
                     inv_date=date(2026, 11, 25))
    assert second["disposition"] == "HOLD" and codes(second) == ["SUSPECTED_DUPLICATE"]
    assert second["d"]["reasons"][0]["evidence"]["verdict"] == "conflict"
    rows = {row["field"]: row for row in second["d"]["compare"]["rows"]}
    assert rows["PO"]["same"] is False and rows["Total"]["same"] is True


def test_same_po_same_lines_is_still_a_certain_duplicate(fresh):
    a = compose("V004", "TI-60011", "PO-4495", [{"line_no": 2, "qty": "10", "unit_price": "3.15"}], inv_date=date(2026, 11, 25))
    assert a["disposition"] == "PAY"
    b = compose("V004", "TI-60012", "PO-4495", [{"line_no": 2, "qty": "10", "unit_price": "3.15"}], inv_date=date(2026, 11, 25))
    assert b["disposition"] == "RETURN" and codes(b)[0] == "DUPLICATE"


def test_correction_lists_its_changes_and_keeps_terms(fresh):
    sample("BF-20452.pdf")
    fixed = compose("V001", "BF-20452", "PO-4471", [{"line_no": 1, "qty": "200", "unit_price": "4.20"}],
                    inv_date=date(2026, 11, 13), template="modern")
    assert fixed["disposition"] == "PAY"
    note = next(n for n in fixed["d"]["notes"] if n.startswith("Replaces held invoice BF-20452"))
    assert "line 1 quantity 250 → 200" in note and "unchanged" in note
    assert fixed["d"]["invoice"]["due_date"] == "2026-12-13"
    assert "terms_changed" not in fixed["d"]


def test_correction_that_moves_the_date_says_so(fresh):
    sample("BF-20452.pdf")
    fixed = compose("V001", "BF-20452", "PO-4471", [{"line_no": 1, "qty": "200", "unit_price": "4.20"}],
                    inv_date=date(2026, 11, 30))
    assert fixed["d"]["terms_changed"][0]["field"] == "invoice date"
    assert any("Commercial terms also changed" in n for n in fixed["d"]["notes"])
