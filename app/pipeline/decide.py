"""Stage 9: decide. A pure function from stage results to one decision record.

Precedence: any Return reason wins, then any Hold, otherwise Pay. If the read is
unverified, a failed arithmetic check becomes a Hold (confirm value), because
the process cannot blame the document for something it may have misread.
Unverifiable is never treated as pass: a final safety net refuses to Pay while
any required check is not a pass.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from ..money import ZERO, add_days, fmt_date, fmt_money, fmt_num, fmt_pct, fmt_price, plural, q2, sentence
from ..seed import Policy
from .duplicates import compare_rows, describe_match
from .types import LineMap, POInfo
from .verify import VerifyResult

# code: (kind, owner, title, release_when)
REASONS = {
    "NOT_INVOICE": ("return", "vendor", "Not an invoice", "Vendor sends an invoice"),
    "MISSING_FIELD": ("return", "vendor", "Missing required field", "Vendor re-issues the invoice with the missing fields"),
    "DUPLICATE": ("return", "vendor", "Duplicate", "Nothing to release: the original invoice stands"),
    "DOC_INCONSISTENT": ("return", "vendor", "Document contradicts itself", "Vendor sends a corrected invoice"),
    "VENDOR_MISMATCH": ("hold", "ap", "Vendor mismatch", "Vendor is confirmed or onboarded"),
    "CONFIRM_VALUE": ("hold", "ap", "Confirm value", "A person confirms the named field"),
    "CREDIT_NOTE": ("hold", "ap", "Credit note", "AP applies the credit note to the PO by hand"),
    "PO_UNRESOLVED": ("hold", "ap", "PO unresolved", "A person picks the PO from the candidates"),
    "SUSPECTED_DUPLICATE": ("hold", "ap", "Suspected duplicate", "A person compares both invoices side by side"),
    "LINE_UNMATCHED": ("hold", "buyer", "Line unmatched", "Line is mapped by a person or removed"),
    "QTY_OVER_ORDERED": ("hold", "vendor", "Billed over order", "Corrected invoice or credit note, or the PO is amended"),
    "QTY_AHEAD_OF_RECEIPT": ("hold", "receiving", "Billed ahead of receipt", "A receipt is logged and the run is re-evaluated"),
    "PRICE_OVER_TOLERANCE": ("hold", "buyer", "Price over tolerance", "Buyer accepts and amends the PO, or the vendor corrects"),
    "PRICE_DRIFT": ("hold", "buyer", "Price drift", "Buyer accepts and amends the PO, or the vendor corrects"),
}
PRIORITY = ["NOT_INVOICE", "MISSING_FIELD", "DUPLICATE", "DOC_INCONSISTENT", "VENDOR_MISMATCH", "CONFIRM_VALUE",
            "CREDIT_NOTE", "SUSPECTED_DUPLICATE", "PO_UNRESOLVED", "LINE_UNMATCHED", "QTY_OVER_ORDERED",
            "QTY_AHEAD_OF_RECEIPT", "PRICE_OVER_TOLERANCE", "PRICE_DRIFT"]
OWNER_LABEL = {"vendor": "Vendor", "buyer": "Purchasing buyer", "receiving": "Receiving", "ap": "AP specialist"}
INFO_CHECKS = {"doc.instructions", "dup.twin"}

PLURAL = {"box": "boxes", "ea": "units", "each": "units", "bundle": "bundles", "roll": "rolls", "case": "cases",
          "job": "jobs", "visit": "visits", "unit": "units", "pc": "pieces", "set": "sets", "pair": "pairs"}


def units(qty, uom: str) -> str:
    u = (uom or "unit").lower()
    word = u if qty == 1 else PLURAL.get(u, u + "s")
    if qty == 1 and u in ("ea", "each"):
        word = "unit"
    return f"{fmt_num(qty)} {word}"


@dataclass
class DecisionInput:
    policy: Policy
    read_ok: bool = True
    read_error: str = ""
    intake_dup: dict | None = None
    verify: VerifyResult | None = None
    vendor: dict | None = None
    po: dict | None = None
    po_info: POInfo | None = None
    maps: list[LineMap] = field(default_factory=list)
    ledger: dict | None = None
    dups: dict | None = None
    terms_days: int | None = None
    read_type: str = "text"
    map_detail: dict = field(default_factory=dict)


def _r(code: str, detail: str, evidence: dict | None = None, fields: list[str] | None = None, release_when: str | None = None) -> dict:
    kind, owner, title, rw = REASONS[code]
    return {"code": code, "kind": kind, "owner": owner, "owner_label": OWNER_LABEL[owner], "title": title,
            "detail": detail, "release_when": release_when or rw, "evidence": evidence or {}, "fields": fields or []}


def decide(inp: DecisionInput) -> dict:
    pol = inp.policy
    reasons: list[dict] = []
    checks: list[dict] = []
    notes: list[str] = []
    v = inp.verify
    inv = v.invoice if v else None
    rec: dict = {"policy_version": pol.policy_version, "policy": pol.as_dict()}

    # 1. byte-identical file
    if inp.intake_dup:
        m = inp.intake_dup
        checks.append({"id": "dup.file", "label": "File not seen before", "result": "fail", "invoice": "SHA-256 match",
                       "po": f"same file as {m['number']}", "limit": "", "fields": []})
        reasons.append(_r("DUPLICATE", f"This file is byte-identical to {m['number']}, already received.",
                          {"original": m, "signals": ["identical file"]}))
        return _finish(rec, reasons, checks, notes, inp, inv)

    if not inp.read_ok:
        checks.append({"id": "read.ok", "label": "Document read", "result": "fail", "invoice": "", "po": inp.read_error,
                       "limit": "", "fields": []})
        reasons.append(_r("CONFIRM_VALUE", f"The document could not be read: {inp.read_error}",
                          {"fields": ["document"], "read_error": inp.read_error}, release_when="A person reads the document, or it is re-run with an AI reader"))
        return _finish(rec, reasons, checks, notes, inp, inv)

    assert v is not None and inv is not None
    rec["read_assurance"] = v.assurance

    # 2. document type and required fields
    is_inv = inv.doc_type == "invoice"
    checks.append({"id": "doc.type", "label": "Document is an invoice", "result": "pass" if is_inv else "fail",
                   "invoice": inv.doc_type.replace("_", " "), "po": "invoice", "limit": "", "fields": []})
    if inv.doc_type == "credit_note":
        reasons.append(_r("CREDIT_NOTE", "This is a credit note. Credit notes are applied to the PO by hand in this version."))
    elif not is_inv:
        reasons.append(_r("NOT_INVOICE", f"The document reads as a {inv.doc_type.replace('_', ' ')}, not an invoice."))
    checks.append({"id": "doc.fields", "label": "Required fields present", "result": "fail" if v.missing else "pass",
                   "invoice": ", ".join(v.missing) if v.missing else "number, date, total, vendor", "po": "required",
                   "limit": "", "fields": [p for p in ("invoice_number", "invoice_date", "total", "vendor_name")]})
    if v.missing and is_inv:
        reasons.append(_r("MISSING_FIELD", f"The invoice has no {', '.join(v.missing)}.", {"missing": v.missing},
                          release_when=f"Vendor re-issues the invoice with its {', '.join(v.missing)}"))

    # 3. arithmetic and read assurance
    checks.extend(v.checks)
    unverified = v.assurance["unverified_fields"]
    labels = [v.fields[p].label.lower() if p in v.fields else p for p in unverified]
    failed = v.arithmetic_failed
    checks.append({"id": "read.verified", "label": "Read verified", "result": "pass" if not unverified else "fail",
                   "invoice": v.assurance["method"], "po": ("unverified: " + ", ".join(labels)) if unverified else "all critical values",
                   "limit": "", "fields": unverified})
    if failed and not unverified and is_inv:
        f = failed[0]
        ev = {"check": f["id"], "printed": f.get("printed"), "lines_sum": f.get("lines_sum"), "gap": f.get("gap")}
        if f["id"] == "doc.arith.subtotal":
            detail = (f"The lines add up to {fmt_money(f['lines_sum'], inv.currency)} but the printed subtotal is "
                      f"{fmt_money(f['printed'], inv.currency)}, a gap of {fmt_money(abs(Decimal(f['gap'])), inv.currency)}.")
        else:
            detail = f"{f['label']}: printed {f['invoice']}, but {f['po']}."
        reasons.append(_r("DOC_INCONSISTENT", detail, ev, f.get("fields")))
    if unverified:
        alts = {p: v.fields[p].alt for p in unverified if p in v.fields and v.fields[p].alt is not None}
        extra = " Arithmetic also fails, so the read may be wrong rather than the document." if failed else ""
        reasons.append(_r("CONFIRM_VALUE", f"Confirm {', '.join(labels)}: {v.fields[unverified[0]].method if unverified[0] in v.fields else 'unverified'}.{extra}",
                          {"fields": unverified, "alternatives": alts}, unverified,
                          release_when=f"A person confirms the {', '.join(labels)}"))

    # 4. duplicates
    d = inp.dups
    if d is not None:
        m = describe_match(d.get("match"))
        if d["verdict"] in ("exact", "certain"):
            checks.append({"id": "dup.exact", "label": "Not a duplicate", "result": "fail",
                           "invoice": f"{inv.number}, {fmt_date(inv.date)}, {fmt_money(inv.total, inv.currency)}",
                           "po": f"{m['number']}, {m['date_fmt']}, {m['total_fmt']}", "limit": ", ".join(d["signals"]),
                           "fields": ["invoice_number", "invoice_date", "total"]})
            reasons.append(_r("DUPLICATE", f"Duplicate of {m['number']}: {', '.join(d['signals'])}.",
                              {"original": m, "signals": d["signals"], "verdict": d["verdict"]}))
        elif d["verdict"] == "conflict":
            checks.append({"id": "dup.near", "label": "No look-alike invoice", "result": "fail",
                           "invoice": inv.number, "po": f"{m['number']} ({', '.join(d['signals'])})",
                           "limit": "evidence conflicts", "fields": ["invoice_number", "invoice_date", "total", "po_reference"]})
            reasons.append(_r("SUSPECTED_DUPLICATE",
                              f"Number, date and total match {m['number']}, which would make this a re-send, "
                              f"{d['signals'][-1].removeprefix('but ')} says it is a different transaction. A person compares the two.",
                              {"original": m, "signals": d["signals"], "verdict": "conflict"},
                              release_when=f"A person compares it with {m['number']}: release it if it is a separate delivery, return it if it is a re-send"))
        elif d["verdict"] == "suspected":
            checks.append({"id": "dup.near", "label": "No look-alike invoice", "result": "fail",
                           "invoice": inv.number, "po": f"{m['number']} ({', '.join(d['signals'])})",
                           "limit": "no unbilled receipt to fill", "fields": ["invoice_number", "total"]})
            reasons.append(_r("SUSPECTED_DUPLICATE",
                              f"Looks like {m['number']} ({', '.join(d['signals'])}) and the ledger has no received, unbilled balance it would fill.",
                              {"original": m, "signals": d["signals"]}))
        else:
            checks.append({"id": "dup.exact", "label": "Not a duplicate", "result": "pass", "invoice": inv.number,
                           "po": f"{d['compared']} invoices from this vendor compared", "limit": "", "fields": ["invoice_number"]})
            if d["verdict"] == "twin" and m:
                covered = []
                for ev in (inp.ledger or {}).get("lines", []):
                    covered += [fmt_date(r["date"]) for r in ev.get("covers_receipts", [])]
                cov = f"; covers the {', '.join(dict.fromkeys(covered))} receipt" if covered else ""
                note = f"Same {'amount' if 'same total' in d['signals'] else 'number pattern'} as {m['number']}{cov}."
                notes.append(note)
                checks.append({"id": "dup.twin", "label": "Look-alike is a separate delivery", "result": "pass",
                               "invoice": inv.number, "po": f"{m['number']} ({', '.join(d['signals'])})",
                               "limit": "fits received, unbilled balance", "fields": []})
        if m and d["verdict"] in ("exact", "certain", "conflict", "suspected", "twin"):
            claim_lines = [{"po": c.po_number, "line_no": c.line_no, "qty": c.qty, "unit_price": c.unit_price}
                           for c in (inp.ledger or {}).get("claims", [])]
            rec["compare"] = {"prior": m, "verdict": d["verdict"],
                              "rows": compare_rows(inv, (inp.po_info.po_number if inp.po_info else None), claim_lines, m)}
        if d.get("replaces"):
            rp = d["replaces"]
            diff = rp.get("diff") or []
            changes = [f"{x['field']} {x['before']} → {x['after']}" for x in diff if not x.get("terms")]
            if diff:
                note = f"Replaces held invoice {rp['number']}, whose pending claim no longer counts."
            else:
                note = (f"This is the held invoice {rp['number']} sent again with nothing changed. It takes the held "
                        f"copy's place, so the pending claim is not counted twice.")
            if changes:
                note += f" Changed: {'; '.join(changes)}."
            terms = [x for x in diff if x.get("terms")]
            if terms:
                rec["terms_changed"] = terms
                warn = "; ".join(f"{x['field']} {x['before']} → {x['after']}" for x in terms)
                note += f" Commercial terms also changed ({warn}), which moves what is due and when."
            elif diff:
                note += " Invoice date and PO are unchanged."
            notes.append(note)
            rec["replaces"] = {**rp, "diff": diff}

    # 5. vendor
    vend = inp.vendor or {}
    vrow = vend.get("vendor")
    checks.append({"id": "vendor.known", "label": "Approved vendor", "result": "pass" if vend.get("ok") else "fail",
                   "invoice": inv.vendor_name or "—", "po": f"{vrow['name']} ({vrow['status']}, by {vend.get('basis')})" if vrow else "not in vendor master",
                   "limit": "", "fields": ["vendor_name"]})
    if not vend.get("ok"):
        reasons.append(_r("VENDOR_MISMATCH", vend.get("reason") or "Vendor not matched.",
                          {"printed_name": inv.vendor_name, "printed_tax_id": inv.vendor_tax_id}, ["vendor_name"]))
    po = inp.po or {}
    poi = inp.po_info
    if vrow and poi and poi.vendor_id != vrow["id"]:
        checks.append({"id": "vendor.po", "label": "PO belongs to this vendor", "result": "fail", "invoice": vrow["name"],
                       "po": f"{poi.po_number} is {poi.vendor_name}'s", "limit": "", "fields": ["po_reference"]})
        reasons.append(_r("VENDOR_MISMATCH", f"{poi.po_number} belongs to {poi.vendor_name}, not {vrow['name']}.",
                          {"po": poi.po_number, "po_vendor": poi.vendor_name}, ["po_reference", "vendor_name"]))

    # 6. PO
    rec["po_resolution"] = po
    checks.append({"id": "po.resolved", "label": "PO resolved", "result": "pass" if po.get("po_number") else "fail",
                   "invoice": ", ".join(po.get("quoted") or []) or "no PO quoted",
                   "po": f"{po['po_number']} ({po['basis']})" if po.get("po_number") else (po.get("reason") or "unresolved"),
                   "limit": "", "fields": ["po_reference"]})
    if not po.get("po_number"):
        reasons.append(_r("PO_UNRESOLVED", sentence(po.get("reason") or "No PO could be resolved") + ".",
                          {"candidates": po.get("candidates", []), "quoted": po.get("quoted", [])}, ["po_reference"]))
    elif po.get("basis") == "inferred":
        notes.append(f"PO inferred: {po['reason']}.")

    # 7. lines and freight
    if poi is not None:
        unmatched = [m for m in inp.maps if m.po_line_no is None and m.basis not in ("freight",)]
        checks.append({"id": "lines.mapped", "label": "Every line maps to a PO line", "result": "fail" if unmatched else "pass",
                       "invoice": plural(len(inv.goods_lines), "line"), "po": f"{len(unmatched)} not matched" if unmatched else f"mapped on {poi.po_number}",
                       "limit": "", "fields": [f"lines[{m.index}].amount" for m in unmatched]})
        if unmatched:
            sug = (inp.map_detail or {}).get("bundle_suggested")
            if sug:
                ln0 = inv.lines[sug["invoice_line"]]
                reasons.append(_r(
                    "LINE_UNMATCHED",
                    f"Line {sug['invoice_line'] + 1} “{ln0.description}” bills {fmt_money(sug['amount'], inv.currency)}, which equals "
                    f"everything open and received on {poi.po_number}. But the line names none of the PO's goods, the PO or a "
                    f"packing slip, so the amount alone does not show it is for them.",
                    {"unmatched": [sug["invoice_line"]], "po": poi.po_number, "bundle_suggested": sug},
                    [f"lines[{sug['invoice_line']}].amount"],
                    release_when=f"The buyer confirms the allocation to {poi.po_number}, or the vendor itemises the invoice"))
            else:
                descs = [f"line {m.index + 1} “{inv.lines[m.index].description}”" + (f" ({m.note})" if m.note else "") for m in unmatched]
                reasons.append(_r("LINE_UNMATCHED", f"{'; '.join(descs)} does not match any line on {poi.po_number}.",
                                  {"unmatched": [m.index for m in unmatched], "po": poi.po_number},
                                  [f"lines[{m.index}].amount" for m in unmatched]))
        fr = inv.freight_total
        if fr:
            base = inv.subtotal if inv.subtotal is not None else sum((ln.amount or ZERO) for ln in inv.goods_lines)
            limit = min(pol.freight_max_amount, q2(base * pol.freight_max_pct / 100))
            ok = fr <= limit
            checks.append({"id": "freight.limit", "label": "Freight within tolerance", "result": "pass" if ok else "fail",
                           "invoice": fmt_money(fr, inv.currency),
                           "po": f"lower of {fmt_money(pol.freight_max_amount)} or {fmt_num(pol.freight_max_pct)}% = {fmt_money(limit)}",
                           "limit": f"≤ {fmt_money(limit)}", "fields": ["freight"]})
            if not ok:
                reasons.append(_r("LINE_UNMATCHED", f"Freight of {fmt_money(fr, inv.currency)} is over the {fmt_money(limit)} allowed without a PO line.",
                                  {"freight": str(fr), "limit": str(limit)}, ["freight"]))

    # 8. ledger
    led = inp.ledger
    if led:
        checks.extend(led["checks"])
        for ev in led["lines"]:
            n, pon = ev["line_no"], ev["po_number"]
            u = ev["uom"]
            if ev["over_qty"] > 0:
                prior = sorted({c["number"] for c in ev["claims"] if not c.get("excluded")})
                billed_txt = f"{fmt_num(ev['billed'])} were billed" + (f" on {' and '.join(prior)}" if prior else "")
                pend_txt = f" and {fmt_num(ev['pending'])} are pending on held invoices" if ev["pending"] else ""
                open_q = max(ZERO, ev["open"])
                reasons.append(_r(
                    "QTY_OVER_ORDERED",
                    f"Bills {units(ev['claim'], u)} on {pon} line {n}. {fmt_num(ev['ordered'])} were ordered"
                    + (f" and {fmt_num(ev['received'])} received" if ev["three_way"] else "")
                    + f", {billed_txt}{pend_txt}, so {fmt_num(open_q)} remain. Over by {units(ev['over_qty'], u)}, "
                    f"{fmt_money(ev['over_net'], inv.currency)} net, {fmt_money(ev['over_gross'], inv.currency)} with tax.",
                    {"po": pon, "line_no": n, "ordered": ev["ordered"], "received": ev["received"], "billed": ev["billed"],
                     "pending": ev["pending"], "open": open_q, "claimed": ev["claim"], "over_qty": ev["over_qty"],
                     "over_net": ev["over_net"], "over_gross": ev["over_gross"], "open_gross": ev["open_gross"],
                     "prior_invoices": prior, "uom": u},
                    [f"lines[{i}].quantity" for i in ev["invoice_lines"]],
                    release_when=(f"Corrected invoice for {units(open_q, u)} ({fmt_money(ev['open_gross'], inv.currency)} with tax) "
                                  f"or a credit note for {units(ev['over_qty'], u)} ({fmt_money(ev['over_gross'], inv.currency)}), or the PO is amended"),
                ))
            if ev["ahead_qty"] > 0:
                room = max(ZERO, ev["received"] - ev["billed"] - ev["pending"])
                reasons.append(_r(
                    "QTY_AHEAD_OF_RECEIPT",
                    f"Bills {units(ev['claim'], u)} on {pon} line {n}, but only {fmt_num(ev['received'])} have been received "
                    f"and {fmt_num(room)} of those are unbilled. {units(ev['ahead_qty'], u)} ({fmt_money(ev['ahead_net'], inv.currency)}) "
                    f"are billed ahead of receipt.",
                    {"po": pon, "line_no": n, "ordered": ev["ordered"], "received": ev["received"], "billed": ev["billed"],
                     "pending": ev["pending"], "claimed": ev["claim"], "ahead_qty": ev["ahead_qty"], "ahead_net": ev["ahead_net"], "uom": u},
                    [f"lines[{i}].quantity" for i in ev["invoice_lines"]],
                    release_when=f"Receiving logs {units(ev['ahead_qty'], u)} on {pon} line {n} and the run is re-evaluated",
                ))
            if not ev["price_ok"]:
                reasons.append(_r(
                    "PRICE_OVER_TOLERANCE",
                    f"Unit price {fmt_price(ev['unit_price'])} on {pon} line {n} is {fmt_pct(ev['price_pct'])} over the PO price "
                    f"{fmt_price(ev['po_price'])}; the limit is {fmt_num(pol.price_tolerance_pct)}% ({fmt_price(q2(ev['limit_price']))}).",
                    {"po": pon, "line_no": n, "invoice_price": ev["unit_price"], "po_price": ev["po_price"],
                     "pct": q2(ev["price_pct"]), "limit": ev["limit_price"], "qty": ev["claim"],
                     "variance": q2(ev["claim"] * (ev["unit_price"] - ev["po_price"]))},
                    [f"lines[{i}].unit_price" for i in ev["invoice_lines"]],
                ))
            if not ev["drift_ok"]:
                reasons.append(_r(
                    "PRICE_DRIFT",
                    f"Price variance on {pon} line {n} reaches {fmt_money(ev['variance_after'])} "
                    f"({fmt_money(ev['variance_before'])} before this invoice + {fmt_money(ev['variance_this'])}) against a "
                    f"{fmt_money(ev['variance_cap'])} cap.",
                    {"po": pon, "line_no": n, "before": ev["variance_before"], "this": ev["variance_this"],
                     "after": ev["variance_after"], "cap": ev["variance_cap"]},
                    [f"lines[{i}].unit_price" for i in ev["invoice_lines"]],
                ))
    return _finish(rec, reasons, checks, notes, inp, inv)


def baseline(inp: DecisionInput) -> tuple[str, str]:
    """What a stateless invoice-versus-PO check concludes: vendor, PO, price, qty <= ordered."""
    v, poi = inp.verify, inp.po_info
    if not v or not poi or not (inp.vendor or {}).get("ok") or not inp.maps:
        return "n/a", "A per-invoice check needs a known vendor and a PO."
    inv = v.invoice
    pol = inp.policy
    for m in inp.maps:
        if m.po_line_no is None:
            if m.basis == "freight":
                continue
            return "would_flag", "Invoice-versus-PO check alone: would flag an unmatched line."
        pl = poi.lines[m.po_line_no]
        ln = inv.lines[m.index]
        qty = m.qty if m.qty is not None else ln.qty
        price = m.unit_price if m.unit_price is not None else ln.net_unit_price
        if price is None or qty is None:
            return "would_flag", "Invoice-versus-PO check alone: would flag a missing value."
        if price > pl.unit_price * pol.price_factor:
            return "would_flag", "Invoice-versus-PO check alone: would flag the price."
        if qty > pl.qty_ordered:
            return "would_flag", "Invoice-versus-PO check alone: would flag the quantity."
    return "would_pass", "Invoice-versus-PO check alone: would pass."


def _finish(rec: dict, reasons: list[dict], checks: list[dict], notes: list[str], inp: DecisionInput, inv) -> dict:
    # Safety net: never Pay while a required check is not a pass.
    if not any(r["kind"] in ("return", "hold") for r in reasons):
        bad = [c for c in checks if c["result"] in ("fail", "unverifiable") and c["id"] not in INFO_CHECKS]
        if bad:
            reasons.append(_r("CONFIRM_VALUE", f"{bad[0]['label']} could not be verified, so the invoice cannot pay.",
                              {"checks": [c["id"] for c in bad]}, bad[0].get("fields", [])))
    order = {c: i for i, c in enumerate(PRIORITY)}
    reasons.sort(key=lambda r: order.get(r["code"], 99))
    # one reason per code+line: keep the first, merge none
    seen, uniq = set(), []
    for r in reasons:
        key = (r["code"], r["evidence"].get("line_no"), r["evidence"].get("po"))
        if key in seen:
            continue
        seen.add(key)
        uniq.append(r)
    reasons = uniq
    if any(r["kind"] == "return" for r in reasons):
        disp = "RETURN"
        reasons = [r for r in reasons if r["kind"] == "return"] + [r for r in reasons if r["kind"] != "return"]
    elif reasons:
        disp = "HOLD"
    else:
        disp = "PAY"
    rec["disposition"] = disp
    rec["reasons"] = reasons
    rec["checks"] = checks
    rec["notes"] = notes
    bv, bd = baseline(inp)
    rec["baseline_verdict"], rec["baseline_detail"] = bv, bd
    currency = inv.currency if inv else "USD"
    due = None
    if inv and inv.date and inp.terms_days is not None:
        due = add_days(inv.date, inp.terms_days)
    rec["invoice"] = {
        "number": inv.number if inv else "", "date": inv.date.isoformat() if inv and inv.date else None,
        "vendor_name": inv.vendor_name if inv else "", "total": str(inv.total) if inv and inv.total is not None else None,
        "subtotal": str(inv.subtotal) if inv and inv.subtotal is not None else None,
        "tax": str(inv.tax) if inv and inv.tax is not None else None, "currency": currency,
        "due_date": due.isoformat() if due else None, "po_number": (inp.po or {}).get("po_number"),
        "po_basis": (inp.po or {}).get("basis"),
    }
    if inp.ledger:
        rec["ledger"] = inp.ledger["lines"]
    rec["headline"] = headline(disp, reasons, inp, inv, due)
    if disp == "PAY":
        lines = []
        for ev in (inp.ledger or {}).get("lines", []):
            lines.append({"po": ev["po_number"], "line_no": ev["line_no"], "qty": ev["claim"], "amount": ev["claim_amount"],
                          "fully_billed": ev["after"] >= ev["ordered"]})
        rec["payment"] = {"amount": str(inv.total) if inv and inv.total is not None else None,
                          "amount_fmt": fmt_money(inv.total, currency) if inv else "—",
                          "due_date": due.isoformat() if due else None, "due_fmt": fmt_date(due), "lines": lines}
        rec["next_action"] = {"owner": "ap", "owner_label": OWNER_LABEL["ap"],
                              "action": f"Schedule payment of {fmt_money(inv.total, currency)} for {fmt_date(due)}."}
    else:
        p = reasons[0]
        label = p["owner_label"]
        if p["owner"] == "vendor":
            label = (inp.vendor or {}).get("vendor", {}).get("name") if (inp.vendor or {}).get("vendor") else (inv.vendor_name if inv else "Vendor")
            label = f"{label} (vendor)" if label else "The vendor"
        elif p["owner"] == "buyer" and inp.po_info and inp.po_info.buyer_name:
            label = f"{inp.po_info.buyer_name} (buyer)"
        rec["next_action"] = {"owner": p["owner"], "owner_label": label, "action": p["release_when"]}
    rec["primary_code"] = reasons[0]["code"] if reasons else None
    return rec


def headline(disp: str, reasons: list[dict], inp: DecisionInput, inv, due: date | None) -> str:
    cur = inv.currency if inv else "USD"
    if disp == "PAY":
        po = (inp.po or {}).get("po_number")
        inferred = " (inferred)" if (inp.po or {}).get("basis") == "inferred" else ""
        lines = (inp.ledger or {}).get("lines", [])
        full = [ev for ev in lines if ev["after"] >= ev["ordered"]]
        capped = [ev for ev in lines if ev["after"] >= ev["cap"]]
        tail = ""
        if lines and len(full) == len(lines):
            tail = " Every line it touches is now fully billed." if len(lines) > 1 else " The line is now fully billed."
        elif lines and len(capped) == len(lines):
            tail = " Everything received on it is now billed."
        return f"Approved for payment: {fmt_money(inv.total, cur)} against {po}{inferred}, due {fmt_date(due)}.{tail}"
    p = reasons[0]
    e = p["evidence"]
    c = p["code"]
    if c == "QTY_OVER_ORDERED":
        return f"Bills {units(e['claimed'], e['uom'])}; {fmt_num(e['open'])} remain open on {e['po']} line {e['line_no']}."
    if c == "QTY_AHEAD_OF_RECEIPT":
        return (f"Bills {units(e['claimed'], e['uom'])} on {e['po']} line {e['line_no']}; "
                f"only {fmt_num(max(ZERO, e['received'] - e['billed'] - e['pending']))} received and unbilled.")
    if c == "PRICE_OVER_TOLERANCE":
        return (f"Unit price {fmt_price(e['invoice_price'])} is {fmt_pct(e['pct'])} over the PO price "
                f"{fmt_price(e['po_price'])} on {e['po']} line {e['line_no']}.")
    if c == "PRICE_DRIFT":
        return f"Price variance on {e['po']} line {e['line_no']} reaches {fmt_money(e['after'])} against a {fmt_money(e['cap'])} cap."
    if c == "DUPLICATE":
        o = e.get("original") or {}
        return f"Duplicate of {o.get('number')}: {', '.join(e.get('signals', []))}."
    if c == "LINE_UNMATCHED" and e.get("bundle_suggested"):
        return (f"The amount matches everything open on {e['po']}, but nothing on the line ties it to those goods, "
                f"so the buyer has to confirm it.")
    if c == "SUSPECTED_DUPLICATE":
        o = e.get("original") or {}
        return f"Looks like {o.get('number')} and there is no unbilled receipt it would fill."
    if c == "DOC_INCONSISTENT":
        if e.get("check") == "doc.arith.subtotal":
            return (f"Lines add to {fmt_money(e['lines_sum'], cur)} but the printed subtotal is "
                    f"{fmt_money(e['printed'], cur)}.")
        return p["detail"]
    return p["detail"]
