"""Stage 8: duplicate versus twin.

The registry holds every invoice that was not returned, from the current epoch.
  1. Exact: same vendor and same normalised number -> Return.
  2. Certain near-match: the numbers share a digit core of 4+ digits or differ by one
     character, the date and total are equal, AND the PO and billed lines agree -> Return.
  3. Conflicting evidence: number, date and total say "re-send" but the PO or the billed
     lines differ -> Hold for AP with both records side by side. Sequential invoices from
     one vendor on one day can share a total by coincidence; a different PO is evidence
     of a different transaction, and the process should not guess which way it goes.
  4. Possible: some signals but not all. Ask the ledger whether this invoice fits
     received, unbilled balance. Yes: a separate delivery, pass with a note naming the
     look-alike. No: hold as a suspected duplicate.
"""
from __future__ import annotations

from ..money import digit_core, fmt_date, fmt_money, fmt_num, fmt_price, levenshtein
from .types import PInvoice


def number_similar(a_norm: str, b_norm: str, a_raw: str, b_raw: str) -> str | None:
    ca, cb = digit_core(a_raw), digit_core(b_raw)
    if len(ca) >= 4 and ca == cb:
        return "same number core"
    if a_norm and b_norm and levenshtein(a_norm, b_norm) == 1:
        return "number differs by one character"
    return None


def _lines_sig(lines) -> tuple:
    return tuple(sorted((str(l["po"]), int(l["line_no"]), str(l["qty"]).rstrip("0").rstrip(".")) for l in (lines or [])))


def check(inv: PInvoice, registry: list[dict], fits_received: bool, replaces: dict | None = None,
          po_number: str | None = None, claim_lines: list[dict] | None = None) -> dict:
    """`registry`: this vendor's live invoices (dicts with number_raw, number_norm, invoice_date, total,
    po_number, status and `lines` = their claims). `claim_lines`: what this invoice claims."""
    out: dict = {"verdict": "none", "match": None, "signals": [], "compared": len(registry), "possible": []}
    if replaces:
        out["replaces"] = {"number": replaces["number_raw"], "invoice_id": replaces["id"], "run_id": replaces.get("run_id"),
                           "diff": replaces.get("diff")}
    others = [r for r in registry if not (replaces and r["id"] == replaces["id"])]
    exact = [r for r in others if inv.number_norm and r["number_norm"] == inv.number_norm]
    if exact:
        out.update(verdict="exact", match=exact[0], signals=["same invoice number"])
        return out
    certain, conflict, possible = [], [], []
    mine = _lines_sig(claim_lines)
    for r in others:
        sig = []
        ns = number_similar(inv.number_norm, r["number_norm"], inv.number, r["number_raw"])
        if ns:
            sig.append(ns)
        same_date = bool(inv.date and r["invoice_date"] and inv.date.isoformat() == r["invoice_date"])
        same_total = inv.total is not None and r["total"] is not None and inv.total == r["total"]
        if same_date:
            sig.append("same date")
        if same_total:
            sig.append("same total")
        if ns and same_date and same_total:
            diff_po = bool(po_number and r.get("po_number") and po_number != r["po_number"])
            theirs = _lines_sig(r.get("lines"))
            diff_lines = bool(not diff_po and mine and theirs and mine != theirs)
            if diff_po:
                conflict.append((r, sig + [f"but a different PO ({r['po_number']})"]))
            elif diff_lines:
                conflict.append((r, sig + ["but different PO lines"]))
            else:
                certain.append((r, sig + (["same PO"] if po_number and r.get("po_number") == po_number else [])))
        elif ns or same_total:
            possible.append((r, sig))
    if certain:
        r, sig = certain[0]
        out.update(verdict="certain", match=r, signals=sig)
        return out
    if conflict:
        r, sig = conflict[0]
        out.update(verdict="conflict", match=r, signals=sig)
        return out
    if possible:
        r, sig = possible[0]
        out["possible"] = [{"number": p["number_raw"], "signals": s} for p, s in possible]
        out.update(verdict="twin" if fits_received else "suspected", match=r, signals=sig)
    return out


def describe_match(r: dict | None) -> dict | None:
    if not r:
        return None
    return {
        "invoice_id": r["id"], "number": r["number_raw"], "date": r["invoice_date"], "date_fmt": fmt_date(r["invoice_date"]),
        "total": str(r["total"]) if r["total"] is not None else None, "total_fmt": fmt_money(r["total"]) if r["total"] is not None else "—",
        "status": r["status"], "due_date": r.get("due_date"), "due_fmt": fmt_date(r.get("due_date")),
        "po_number": r.get("po_number"), "run_id": r.get("run_id"), "file_sha256": r.get("file_sha256"),
        "lines": [{"po": l["po"], "line_no": l["line_no"], "qty": str(l["qty"]), "unit_price": str(l["unit_price"])}
                  for l in (r.get("lines") or [])],
    }


def compare_rows(inv: PInvoice, po_number: str | None, claim_lines: list[dict] | None, m: dict) -> list[dict]:
    """Field-by-field view of this invoice against the look-alike, for a person to judge."""
    def lines_txt(ls):
        return "; ".join(f"{l['po']} L{l['line_no']}: {fmt_num(l['qty'])} @ {fmt_price(l['unit_price'])}" for l in ls) or "—"
    mine = [{"po": l["po"], "line_no": l["line_no"], "qty": l["qty"], "unit_price": l["unit_price"]} for l in (claim_lines or [])]
    rows = [
        ("Invoice number", inv.number or "—", m["number"]),
        ("Invoice date", fmt_date(inv.date), m["date_fmt"]),
        ("Total", fmt_money(inv.total, inv.currency) if inv.total is not None else "—", m["total_fmt"]),
        ("PO", po_number or "—", m.get("po_number") or "—"),
        ("Lines billed", lines_txt(mine), lines_txt(m.get("lines") or [])),
    ]
    out = []
    for label, a, b in rows:
        same = a.replace(" ", "").upper() == b.replace(" ", "").upper()
        if label == "Invoice number":  # printed differently, even when the digits agree
            same = "".join(ch for ch in a.upper() if ch.isalnum()) == "".join(ch for ch in b.upper() if ch.isalnum())
        out.append({"field": label, "this": a, "prior": b, "same": same})
    return out
