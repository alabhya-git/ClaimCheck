"""Stage 7: judge the invoice against each PO line's running balance.

For every PO line the invoice touches:
    ordered, received, billed (posted), pending (held claims), open, this claim.
Checks, each with the two values it compared:
    unit price      invoice price <= PO price x (1 + price tolerance)
    within received billed + pending + this <= received          (three-way lines)
    within ordered  billed + pending + this <= ordered
    price drift     sum of qty x (invoice price - PO price) on the line <= cap
When a claim exceeds both received and ordered, only the excess beyond the order
is "billed over order"; quantity still inside the order is "billed ahead of receipt".
"""
from __future__ import annotations

from decimal import Decimal

from ..money import ZERO, D, fmt_money, fmt_num, fmt_pct, fmt_price, q2
from ..seed import Policy
from .book import receipts_covering
from .types import Claim, LineMap, PInvoice, POInfo


def tax_factor(inv: PInvoice) -> Decimal:
    """Multiplier from net to gross for amounts quoted back to the vendor."""
    if inv.tax_treatment == "included":
        return Decimal(1)
    if inv.tax_rate:
        return 1 + inv.tax_rate / 100
    if inv.tax and inv.subtotal:
        return 1 + (inv.tax / inv.subtotal)
    return Decimal(1)


def build_claims(inv: PInvoice, maps: list[LineMap]) -> list[Claim]:
    by: dict[int, Claim] = {}
    for m in maps:
        if m.po_line_no is None:
            continue
        ln = inv.lines[m.index]
        qty = m.qty if m.qty is not None else ln.qty
        price = m.unit_price if m.unit_price is not None else ln.net_unit_price
        if qty is None or price is None:
            continue
        amount = q2(qty * price) if m.basis == "bundle" else (ln.net_amount if ln.net_amount is not None else q2(qty * price))
        c = by.get(m.po_line_no)
        if c is None:
            by[m.po_line_no] = Claim(po_number="", line_no=m.po_line_no, qty=qty, unit_price=price, amount=amount,
                                     invoice_lines=[m.index])
        else:
            c.qty += qty
            c.amount += amount
            c.unit_price = (c.amount / c.qty) if c.qty else price
            c.invoice_lines.append(m.index)
    return [by[k] for k in sorted(by)]


def evaluate(inv: PInvoice, po: POInfo, maps: list[LineMap], policy: Policy) -> dict:
    claims = build_claims(inv, maps)
    for c in claims:
        c.po_number = po.po_number
    tf = tax_factor(inv)
    lines_eval: list[dict] = []
    checks: list[dict] = []
    for c in claims:
        pl = po.lines[c.line_no]
        before = pl.billed + pl.pending
        after = before + c.qty
        ordered_cap = pl.qty_ordered * policy.qty_factor
        received_cap = pl.received * policy.qty_factor
        over_qty = max(ZERO, after - ordered_cap)
        ahead_qty = max(ZERO, min(after, ordered_cap) - received_cap) if pl.three_way else ZERO
        unit = (c.amount / c.qty) if c.qty else c.unit_price
        limit = pl.unit_price * policy.price_factor
        price_rows = []
        this_var = ZERO
        for m in maps:
            if m.po_line_no != c.line_no:
                continue
            ln = inv.lines[m.index]
            p = m.unit_price if m.unit_price is not None else ln.net_unit_price
            q = m.qty if m.qty is not None else ln.qty
            if p is None or q is None:
                continue
            this_var += max(ZERO, q * (p - pl.unit_price))
            price_rows.append({"invoice_line": m.index, "price": p, "ok": p <= limit,
                               "pct": ((p - pl.unit_price) / pl.unit_price * 100) if pl.unit_price else ZERO})
        price_ok = all(r["ok"] for r in price_rows)
        worst = max(price_rows, key=lambda r: r["pct"]) if price_rows else None
        cum_before = pl.variance_used
        cum_after = cum_before + this_var
        drift_ok = cum_after <= policy.cumulative_variance_cap
        open_before = pl.open
        covered = receipts_covering(pl, before, min(c.qty, max(ZERO, pl.received - before))) if pl.three_way else []
        ev = {
            "po_number": po.po_number, "line_no": c.line_no, "description": pl.description, "uom": pl.uom,
            "item_code": pl.item_code, "three_way": pl.three_way,
            "ordered": pl.qty_ordered, "received": pl.received, "billed": pl.billed, "pending": pl.pending,
            "open": open_before, "cap": pl.cap, "claim": c.qty, "after": after,
            "claim_amount": q2(c.amount), "unit_price": q2(unit) if unit == q2(unit) else unit,
            "po_price": pl.unit_price, "limit_price": limit, "price_ok": price_ok,
            "price_pct": worst["pct"] if worst else ZERO,
            "over_qty": over_qty, "over_net": q2(over_qty * unit), "over_gross": q2(over_qty * unit * tf),
            "ahead_qty": ahead_qty, "ahead_net": q2(ahead_qty * unit), "ahead_gross": q2(ahead_qty * unit * tf),
            "open_gross": q2(max(ZERO, open_before) * unit * tf), "open_net": q2(max(ZERO, open_before) * unit),
            "variance_before": q2(cum_before), "variance_this": q2(this_var), "variance_after": q2(cum_after),
            "variance_cap": policy.cumulative_variance_cap, "drift_ok": drift_ok,
            "invoice_lines": c.invoice_lines, "covers_receipts": covered,
            "receipts": pl.receipts, "claims": [cl for cl in pl.claims],
        }
        lines_eval.append(ev)
        n = c.line_no
        fields = [f"lines[{i}].unit_price" for i in c.invoice_lines]
        qfields = [f"lines[{i}].quantity" for i in c.invoice_lines]
        checks.append({
            "id": f"price.unit.L{n}", "label": f"Line {n}: unit price within {fmt_num(policy.price_tolerance_pct)}%",
            "result": "pass" if price_ok else "fail",
            "invoice": fmt_price(worst["price"]) if worst else "—",
            "po": f"PO {fmt_price(pl.unit_price)}" + (f" ({'+' if worst and worst['pct'] >= 0 else ''}{fmt_pct(worst['pct'])})" if worst else ""),
            "limit": f"≤ {fmt_price(q2(limit) if limit == q2(limit) else limit.quantize(Decimal('0.001')))}",
            "fields": fields,
        })
        if pl.three_way:
            checks.append({
                "id": f"qty.received.L{n}", "label": f"Line {n}: within received",
                "result": "pass" if ahead_qty == 0 else "fail",
                "invoice": f"{fmt_num(before)} billed/pending + {fmt_num(c.qty)} = {fmt_num(after)}",
                "po": f"received {fmt_num(pl.received)}", "limit": "≤ received", "fields": qfields,
            })
        checks.append({
            "id": f"qty.ordered.L{n}", "label": f"Line {n}: within ordered",
            "result": "pass" if over_qty == 0 else "fail",
            "invoice": f"{fmt_num(before)} billed/pending + {fmt_num(c.qty)} = {fmt_num(after)}",
            "po": f"ordered {fmt_num(pl.qty_ordered)}", "limit": "≤ ordered", "fields": qfields,
        })
        checks.append({
            "id": f"price.cumulative.L{n}", "label": f"Line {n}: cumulative price variance",
            "result": "pass" if drift_ok else "fail",
            "invoice": f"{fmt_money(cum_before)} + {fmt_money(this_var)} = {fmt_money(cum_after)}",
            "po": f"cap {fmt_money(policy.cumulative_variance_cap)}", "limit": f"≤ {fmt_money(policy.cumulative_variance_cap)}",
            "fields": fields,
        })
    return {"claims": claims, "lines": lines_eval, "checks": checks}


def fits_received(lines_eval: list[dict]) -> bool:
    """Every touched line has received, unbilled balance for this claim (duplicate-vs-twin test)."""
    if not lines_eval:
        return False
    for ev in lines_eval:
        room = (ev["received"] if ev["three_way"] else ev["ordered"]) - ev["billed"] - ev["pending"]
        if ev["claim"] > room or ev["claim"] <= 0:
            return False
    return True


def availability(inv: PInvoice, po: POInfo, maps: dict[int, LineMap], policy: Policy) -> list[str]:
    """Reasons a candidate PO cannot absorb the invoice (empty list = it fits)."""
    reasons: list[str] = []
    need: dict[int, Decimal] = {}
    for ln in inv.goods_lines:
        m = maps.get(ln.index)
        short = (ln.description[:34] + "…") if len(ln.description) > 35 else ln.description
        if m is None or m.po_line_no is None:
            reasons.append(f"no line for “{short}”")
            continue
        pl = po.lines[m.po_line_no]
        if ln.net_unit_price is not None and ln.net_unit_price > pl.unit_price * policy.price_factor:
            reasons.append(f"line {pl.line_no} price {fmt_price(pl.unit_price)} below invoice {fmt_price(ln.net_unit_price)}")
        need[pl.line_no] = need.get(pl.line_no, ZERO) + D(ln.qty or 0)
    for line_no, qty in need.items():
        pl = po.lines[line_no]
        if qty <= pl.open:
            continue
        if pl.three_way and pl.received == 0:
            reasons.append(f"line {line_no}: nothing received")
        elif pl.open <= 0:
            reasons.append(f"line {line_no}: nothing open (fully billed)")
        else:
            reasons.append(f"line {line_no}: {fmt_num(pl.open)} open, invoice needs {fmt_num(qty)}")
    return reasons
