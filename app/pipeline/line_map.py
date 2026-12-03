"""Stage 6: map invoice lines to PO lines.

Code first: item code, then description tokens. The model is asked only about
lines code could not place, and every mapping it proposes is re-checked
numerically (unit price within tolerance) before it is used. A wrong mapping
therefore fails a check and becomes a hold; it cannot quietly pay.
"""
from __future__ import annotations

import json
import re

from ..models import LineMapResult
from ..money import ZERO, fmt_money, fmt_num, fmt_price, q2
from ..seed import Policy
from . import ai
from .textmatch import norm_code, similarity
from .types import LineMap, PInvoice, POInfo


def map_lines_code(inv: PInvoice, po: POInfo, policy: Policy, person: dict[int, int] | None = None) -> dict[int, LineMap]:
    person = person or {}
    out: dict[int, LineMap] = {}
    po_lines = list(po.lines.values())
    for ln in inv.lines:
        if ln.is_freight:
            out[ln.index] = LineMap(ln.index, None, "freight")
            continue
        if ln.index in person and person[ln.index] in po.lines:
            out[ln.index] = LineMap(ln.index, person[ln.index], "person")
            continue
        code = norm_code(ln.item_code)
        hit = [pl for pl in po_lines if code and norm_code(pl.item_code) == code]
        if len(hit) == 1:
            out[ln.index] = LineMap(ln.index, hit[0].line_no, "item code", 10.0)
            continue
        scored = sorted(((similarity(ln.description, pl.description), pl) for pl in po_lines),
                        key=lambda t: t[0][0], reverse=True)
        if scored:
            (best, ratio), pl = scored[0]
            second = scored[1][0][0] if len(scored) > 1 else 0.0
            if best >= 2.0 and ratio >= 0.5 and best - second >= 1.0:
                out[ln.index] = LineMap(ln.index, pl.line_no, "description", round(best, 2))
                continue
            # a single PO line at exactly this price, with some description overlap
            if ln.net_unit_price is not None:
                same_price = [p for (s, _), p in scored if p.unit_price == q2(ln.net_unit_price) and s >= 1.0]
                if len(same_price) == 1:
                    out[ln.index] = LineMap(ln.index, same_price[0].line_no, "price + description", 1.0)
                    continue
        out[ln.index] = LineMap(ln.index, None, "none")
    return out


def bundle_evidence(desc: str, po: POInfo, open_lines: list) -> str | None:
    """What ties a single bundled line to this PO, beyond its amount. None if nothing does."""
    d = desc or ""
    digits = po.po_number.split("-")[-1]
    if re.search(rf"(?<!\d){re.escape(digits)}(?!\d)", d) and re.search(r"p\.?\s?o\b|purchase|order", d, re.I):
        return f"names {po.po_number}"
    for pl in po.lines.values():
        for rc in pl.receipts:
            slip = (rc.get("slip") or "").strip()
            if slip and slip.lower() in d.lower():
                return f"names packing slip {slip}"
    if open_lines and all(similarity(d, pl.description)[0] >= 1.0 for pl in open_lines):
        return "names the goods on every open line"
    return None


def try_bundle(inv: PInvoice, po: POInfo, policy: Policy, maps: dict[int, LineMap],
               confirmed_by: str | None = None) -> tuple[list[LineMap] | None, dict | None]:
    """A single unmatched line whose amount equals everything open and received on the PO.

    The amount alone is a coincidence waiting to happen (a $2,044 consulting charge can
    equal $2,044 of open cartons), so it only proposes an allocation. The allocation posts
    when the line names the PO, a packing slip or the goods, or when the buyer confirms it.
    Returns (mappings to use, suggestion to show)."""
    goods = inv.goods_lines
    if len(goods) != 1:
        return None, None
    ln = goods[0]
    if ln.net_amount is None or (ln.qty is not None and ln.qty > 1):
        return None, None
    open_lines = [pl for pl in po.lines.values() if pl.open > 0]
    value = q2(sum((pl.open * pl.unit_price for pl in open_lines), ZERO))
    if len(open_lines) < 2 or abs(value - ln.net_amount) > policy.rounding_tolerance:
        return None, None
    allocation = [{"line_no": pl.line_no, "description": pl.description, "qty": pl.open, "unit_price": pl.unit_price,
                   "amount": q2(pl.open * pl.unit_price)} for pl in open_lines]
    why = bundle_evidence(ln.description, po, open_lines)
    if confirmed_by:
        why = f"allocation confirmed by {confirmed_by}"
    suggestion = {"po": po.po_number, "invoice_line": ln.index, "amount": value, "allocation": allocation, "evidence": why}
    if not why:
        return None, suggestion
    return [LineMap(ln.index, pl.line_no, "bundle", 0.0, f"bundled line, {why}", qty=pl.open, unit_price=pl.unit_price)
            for pl in open_lines], suggestion


AI_INSTRUCTIONS = """Map each invoice line below to the purchase order line it bills.
Vendors word items differently from the buyer: match on what the item is (type, size, material, pack size), not on exact wording.
Return po_line_no 0 when no PO line is the same item. Do not consider prices or quantities: they are checked separately.
Return one mapping per invoice line listed."""


def ai_map(inv: PInvoice, po: POInfo, indices: list[int]) -> tuple[dict[int, tuple[int, str]], dict]:
    inv_lines = [{"invoice_line": ln.index, "description": ln.description, "vendor_item_code": ln.item_code,
                  "unit": ln.unit} for ln in inv.lines if ln.index in indices]
    po_lines = [{"po_line_no": pl.line_no, "item_code": pl.item_code, "description": pl.description, "uom": pl.uom}
                for pl in po.lines.values()]
    text = (f"{AI_INSTRUCTIONS}\n\nInvoice lines:\n{json.dumps(inv_lines, ensure_ascii=False)}\n\n"
            f"PO {po.po_number} lines:\n{json.dumps(po_lines, ensure_ascii=False)}")
    from .. import config
    res = ai.parse(LineMapResult, [{"type": "text", "text": text}], effort=config.AUX_EFFORT, max_tokens=4000,
                   purpose="map lines")
    if not res.ok:
        return {}, {**res.meta, "error": res.error}
    out = {}
    for m in res.parsed.mappings:
        if m.invoice_line in indices and m.po_line_no in po.lines:
            out[m.invoice_line] = (m.po_line_no, m.reason)
    return out, res.meta


def map_lines(inv: PInvoice, po: POInfo, policy: Policy, person: dict[int, int] | None = None,
              use_ai: bool = False, reuse_ai: dict | None = None,
              bundle_confirmed_by: str | None = None) -> tuple[list[LineMap], dict]:
    """Returns the mappings and a detail dict for the run trace."""
    maps = map_lines_code(inv, po, policy, person)
    detail: dict = {"code": {i: m.basis for i, m in maps.items()}, "ai": None, "rejected": []}
    unmapped = [i for i, m in maps.items() if m.po_line_no is None and m.basis == "none"]
    # One line, quantity 1, priced at the open value of two or more PO lines is a bundle by its
    # shape, even when its wording also matches one of those lines. Judge it as a bundle first.
    bundle, suggestion = (None, None) if person else try_bundle(inv, po, policy, maps, bundle_confirmed_by)
    if bundle or suggestion:
        if bundle:
            detail["bundle"] = suggestion
            return bundle + [m for m in maps.values() if m.basis == "freight"], detail
        if suggestion:
            # amount fits, nothing else does: hold with the allocation proposed, never post on amount alone
            detail["bundle_suggested"] = suggestion
            i = suggestion["invoice_line"]
            maps[i] = LineMap(i, None, "none", 0.0,
                              f"its amount equals everything open and received on {po.po_number}, "
                              f"but it names none of the PO's goods, the PO or a packing slip")
            return list(maps.values()), detail
    proposals: dict[int, tuple[int, str]] = {}
    if unmapped and reuse_ai:
        proposals = {int(k): (v[0], v[1]) for k, v in reuse_ai.items() if int(k) in unmapped}
        detail["ai"] = {"reused": True, "proposals": reuse_ai}
    elif unmapped and use_ai:
        proposals, meta = ai_map(inv, po, unmapped)
        detail["ai"] = {**meta, "proposals": {str(k): list(v) for k, v in proposals.items()}}
    for i, (line_no, reason) in proposals.items():
        ln = inv.lines[i]
        pl = po.lines[line_no]
        limit = pl.unit_price * policy.price_factor
        if ln.net_unit_price is not None and ln.net_unit_price <= limit:
            maps[i] = LineMap(i, line_no, "the model, price checked", 0.0, reason)
        else:
            maps[i] = LineMap(i, None, "none", 0.0,
                              f"model proposed line {line_no} ({pl.description}); rejected: price "
                              f"{fmt_price(ln.net_unit_price) if ln.net_unit_price is not None else '?'} vs PO {fmt_price(pl.unit_price)}")
            detail["rejected"].append({"invoice_line": i, "po_line_no": line_no, "reason": maps[i].note})
    return list(maps.values()), detail


def describe(m: LineMap, inv: PInvoice, po: POInfo | None) -> dict:
    ln = inv.lines[m.index]
    pl = po.lines.get(m.po_line_no) if (po and m.po_line_no) else None
    return {
        "invoice_line": m.index, "description": ln.description, "item_code": ln.item_code,
        "qty": fmt_num(m.qty if m.qty is not None else ln.qty), "unit_price": fmt_price(ln.unit_price),
        "amount": fmt_money(ln.amount, inv.currency) if ln.amount is not None else "—",
        "po_line_no": m.po_line_no, "po_description": pl.description if pl else None, "basis": m.basis,
        "score": m.score, "note": m.note,
    }
