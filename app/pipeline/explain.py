"""Stage 10: explain. A two-sentence summary and a drafted message to the owner.

Templates always produce a complete draft from the decision record. When an AI
reader is configured the model may rewrite it for clarity, but every number in
its draft must appear in the decision record; otherwise the template is used.
"""
from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation

from .. import config
from ..models import Explanation
from ..money import ZERO, D, fmt_date, fmt_money, fmt_num, fmt_pct, fmt_price
from . import ai
from .decide import units

NUM_RX = re.compile(r"(?<![A-Za-z])\d[\d,]*(?:\.\d+)?")


def _norm(s: str) -> str | None:
    try:
        v = Decimal(s.replace(",", ""))
    except InvalidOperation:
        return None
    return format(v.normalize(), "f")


def record_numbers(obj) -> set[str]:
    out: set[str] = set()

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                walk(k)
                walk(v)
        elif isinstance(o, (list, tuple, set)):
            for v in o:
                walk(v)
        elif isinstance(o, (int, float, Decimal)) and not isinstance(o, bool):
            n = _norm(str(o))
            if n:
                out.add(n)
        elif isinstance(o, str):
            for m in NUM_RX.findall(o):
                n = _norm(m)
                if n:
                    out.add(n)
    walk(obj)
    return out


def guard(text: str, allowed: set[str]) -> list[str]:
    bad = []
    for m in NUM_RX.findall(text or ""):
        n = _norm(m)
        if n is not None and n not in allowed:
            bad.append(m)
    return bad


# --- templates ------------------------------------------------------------------

def _status_text(o: dict) -> str:
    st = (o.get("status") or "").lower()
    if st == "paid":
        return f"was paid (due {o.get('due_fmt')})"
    if st in ("approved", "released"):
        return f"was received and approved; payment is due {o.get('due_fmt')}"
    if st == "on_hold":
        return "is on hold with us and is being worked on"
    return f"is recorded with status “{st}”"


def template(rec: dict, ctx: dict) -> tuple[str, str, str]:
    """(summary, subject, body)."""
    inv = rec.get("invoice", {})
    num = inv.get("number") or "this invoice"
    cur = inv.get("currency") or "USD"
    vendor = ctx.get("vendor_name") or inv.get("vendor_name") or "the vendor"
    disp = rec["disposition"]
    if disp == "PAY":
        pay = rec.get("payment", {})
        notes = " ".join(rec.get("notes", []))
        summary = f"{rec['headline']} {notes}".strip()
        lines = "; ".join(f"{l['po']} line {l['line_no']}: {fmt_num(D(l['qty']))} for {fmt_money(D(l['amount']), cur)}"
                          for l in pay.get("lines", []))
        subject = f"Approved for payment: {num}, {pay.get('amount_fmt')} due {pay.get('due_fmt')}"
        body = (f"{num} from {vendor} passed every check and is approved for payment of {pay.get('amount_fmt')}, "
                f"due {pay.get('due_fmt')}. It bills {lines}.")
        if notes:
            body += f" Note: {notes}"
        return summary, subject, body
    r = rec["reasons"][0]
    e = r["evidence"]
    code = r["code"]
    others = [x["title"] for x in rec["reasons"][1:]]
    also = f" Also on hold for: {', '.join(others)}." if others and disp == "HOLD" else ""
    summary = f"{rec['headline']} Next: {rec['next_action']['action']}.{also}".replace("..", ".")
    if code == "QTY_OVER_ORDERED":
        u = e.get("uom")
        rec_txt = "ordered and received" if e.get("received") == e.get("ordered") else f"ordered and {fmt_num(D(e['received']))} received"
        prior = " and ".join(e.get("prior_invoices") or [])
        billed = f"{fmt_num(D(e['billed']))} were billed" + (f" on {prior}" if prior else "")
        if D(e.get("pending") or 0):
            billed += f" and {fmt_num(D(e['pending']))} are pending on held invoices"
        subject = f"{num}: bills {units(D(e['over_qty']), u)} over {e['po']} line {e['line_no']}"
        body = (f"{num} bills {units(D(e['claimed']), u)} on {e['po']} line {e['line_no']}. "
                f"{fmt_num(D(e['ordered']))} were {rec_txt}, and {billed}, so {fmt_num(D(e['open']))} remain. "
                f"Please send a corrected invoice for {units(D(e['open']), u)} ({fmt_money(D(e['open_gross']), cur)} with tax) "
                f"or a credit note for {units(D(e['over_qty']), u)} ({fmt_money(D(e['over_gross']), cur)}). "
                f"The invoice is on hold until then; nothing on it has been paid.")
    elif code == "QTY_AHEAD_OF_RECEIPT":
        u = e.get("uom")
        room = max(ZERO, D(e["received"]) - D(e["billed"]) - D(e["pending"]))
        subject = f"Receipt check: {e['po']} line {e['line_no']} for {num}"
        body = (f"{num} from {vendor} bills {units(D(e['claimed']), u)} on {e['po']} line {e['line_no']}. "
                f"The receiving log shows {fmt_num(D(e['received']))} received, {fmt_num(room)} of them unbilled. "
                f"If the goods have arrived, please log a receipt for {units(D(e['ahead_qty']), u)}; if the delivery was short, "
                f"reply with the quantity actually received. The invoice is held and will re-evaluate once the receipt is logged.")
    elif code == "PRICE_OVER_TOLERANCE":
        subject = f"Price check: {num} on {e['po']} line {e['line_no']}"
        body = (f"{num} from {vendor} prices {e['po']} line {e['line_no']} at {fmt_price(D(e['invoice_price']))} against the PO price "
                f"{fmt_price(D(e['po_price']))}, {fmt_pct(D(e['pct']))} over and outside tolerance. On {fmt_num(D(e['qty']))} units that is "
                f"{fmt_money(D(e['variance']), cur)} extra. Accept the price and amend the PO, or ask {vendor} to correct the invoice.")
    elif code == "PRICE_DRIFT":
        subject = f"Price drift: {e['po']} line {e['line_no']}"
        body = (f"Each invoice on {e['po']} line {e['line_no']} has been inside the unit-price tolerance, but the accumulated variance "
                f"now reaches {fmt_money(D(e['after']), cur)} ({fmt_money(D(e['before']), cur)} before {num} plus "
                f"{fmt_money(D(e['this']), cur)} on it) against a {fmt_money(D(e['cap']), cur)} cap. Accept the new price and amend the PO, "
                f"or ask {vendor} to correct the invoice.")
    elif code == "DUPLICATE":
        o = e.get("original") or {}
        subject = f"{num}: duplicate of {o.get('number')}"
        why = ", ".join(e.get("signals", []))
        body = (f"Thank you for {num}. It duplicates {o.get('number')} ({o.get('date_fmt')}, {o.get('total_fmt')}), which we "
                f"already have ({why}). {o.get('number')} {_status_text(o)}, so there is nothing further to send. "
                f"We are not processing this copy.")
    elif code == "SUSPECTED_DUPLICATE":
        o = e.get("original") or {}
        subject = f"Compare {num} with {o.get('number')}"
        body = (f"{num} from {vendor} resembles {o.get('number')} ({', '.join(e.get('signals', []))}). The ledger has no received, "
                f"unbilled balance it would fill, so it may be a re-send. Open both invoices side by side and either return it as a "
                f"duplicate or release it with a reason.")
    elif code == "DOC_INCONSISTENT":
        if e.get("check") == "doc.arith.subtotal":
            subject = f"{num}: subtotal does not match the lines"
            body = (f"The lines on {num} add up to {fmt_money(D(e['lines_sum']), cur)}, but the printed subtotal is "
                    f"{fmt_money(D(e['printed']), cur)}, a gap of {fmt_money(abs(D(e['gap'])), cur)}. We cannot choose which figure to pay, "
                    f"so we are returning the invoice. Please send a corrected invoice.")
        else:
            subject = f"{num}: figures do not reconcile"
            body = f"{r['detail']} We cannot choose which figure to pay, so we are returning the invoice. Please send a corrected invoice."
    elif code == "MISSING_FIELD":
        subject = "Invoice missing required details"
        body = (f"The document you sent has no {', '.join(e.get('missing', []))}. Please re-issue it with those details so we can "
                f"match it to the purchase order.")
    elif code == "NOT_INVOICE":
        subject = "Document received is not an invoice"
        body = "The document we received does not read as an invoice. If you meant to bill us, please send the invoice itself."
    elif code == "PO_UNRESOLVED":
        cands = e.get("candidates") or []
        fit = [c["po"] for c in cands if c["fits"]]
        subject = f"Pick the PO for {num}"
        if fit:
            body = (f"{num} from {vendor} quotes no PO, and {len(fit)} open POs could absorb it: {', '.join(fit)}. "
                    f"Pick the right one; the invoice re-evaluates against it with no new AI call.")
        else:
            body = f"{r['detail']} Check with purchasing which PO this belongs to, then pick it here."
    elif code == "LINE_UNMATCHED":
        subject = f"Unmatched line on {num}"
        body = f"{r['detail']} Map it to a PO line, or ask {vendor} to remove or itemise it."
    elif code == "VENDOR_MISMATCH":
        subject = f"Vendor check for {num}"
        body = f"{r['detail']} Confirm the vendor (or onboard it) before this invoice can be matched to a PO."
    elif code == "CONFIRM_VALUE":
        alts = e.get("alternatives") or {}
        alt_txt = "".join(f" One read says “{v}” for {k}." for k, v in alts.items() if v)
        subject = f"Confirm a value on {num}"
        body = f"{r['detail']}{alt_txt} Type the value printed on the document; the invoice then re-evaluates."
    elif code == "CREDIT_NOTE":
        subject = "Credit note received"
        body = "A credit note arrived. Apply it to the PO by hand; automatic credit handling is not built yet."
    else:
        subject = r["title"]
        body = r["detail"]
    return summary, subject, body


SYSTEM = """You write short, factual accounts-payable messages in plain business English. Use only facts and numbers that appear in the decision record. Write money as $1,480.00 and quantities as 80, never with trailing zeros such as 80.0000. Never invent a number, date or reference. No greetings, sign-offs or markdown."""


def explain(rec: dict, ctx: dict, use_ai: bool) -> dict:
    summary, subject, body = template(rec, ctx)
    allowed = record_numbers(rec) | record_numbers(ctx)
    out = {"summary": summary, "subject": subject, "body": body, "method": "template",
           "owner": rec.get("next_action", {}).get("owner"), "owner_label": rec.get("next_action", {}).get("owner_label"),
           "guard": {"checked": True, "offending": guard(summary + " " + subject + " " + body, allowed)}}
    if not use_ai:
        out["reason"] = "re-evaluation, so no model call" if ctx.get("reeval") else "no API key, so no model call"
        return out
    compact = {k: rec.get(k) for k in ("disposition", "headline", "reasons", "notes", "invoice", "next_action", "payment")}
    from .. import db as _db  # normalised numbers: the model sees 80 and 18.5, not 80.0000 and 18.5000
    prompt = (f"Decision record:\n{_db.dumps(compact)}\n\n"
              f"Recipient: {out['owner_label']}\n\nTemplate draft:\nSubject: {subject}\n{body}\n\n"
              "Write (1) a two-sentence summary for the AP specialist, (2) a subject line and (3) a plain-text message body "
              "for the recipient, at most 110 words, clearer than the template if you can. Keep every number exactly as written.")
    res = ai.parse(Explanation, [{"type": "text", "text": prompt}], effort=config.AUX_EFFORT, max_tokens=4000,
                   system=SYSTEM, purpose="explain")
    out["ai"] = {k: v for k, v in res.meta.items() if k != "raw"}
    if not res.ok:
        out["reason"] = f"AI draft failed ({res.error}); template used"
        return out
    e: Explanation = res.parsed
    bad = guard(" ".join([e.summary, e.subject, e.body]), allowed)
    out["ai"]["draft"] = e.model_dump()
    if bad:
        out["guard"] = {"checked": True, "offending": bad}
        out["reason"] = f"AI draft used numbers not in the decision record ({', '.join(bad[:4])}); template used"
        return out
    out.update(summary=e.summary, subject=e.subject, body=e.body, method="ai",
               guard={"checked": True, "offending": []}, reason="every number in the draft appears in the decision record")
    return out
