"""Reads the PO book: lines, receipts and claims for the current epoch.

Open balance is computed here by query every time. It is never stored, so it
cannot drift from the receipts and claims behind it.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import and_, select

from .. import db
from ..money import ZERO, D
from .types import POInfo, POLineInfo


def vendor_rows(conn, epoch: int) -> list[dict]:
    rows = conn.execute(select(db.vendors).where(db.vendors.c.epoch == epoch).order_by(db.vendors.c.id)).mappings().all()
    return [dict(r) for r in rows]


def vendor_by_id(conn, epoch: int, vendor_id: str | None) -> dict | None:
    if not vendor_id:
        return None
    r = conn.execute(select(db.vendors).where(and_(db.vendors.c.epoch == epoch, db.vendors.c.id == vendor_id))).mappings().first()
    return dict(r) if r else None


def po_numbers(conn, epoch: int, vendor_id: str | None = None) -> list[str]:
    q = select(db.purchase_orders.c.po_number).where(db.purchase_orders.c.epoch == epoch)
    if vendor_id:
        q = q.where(db.purchase_orders.c.vendor_id == vendor_id)
    return [r[0] for r in conn.execute(q.order_by(db.purchase_orders.c.po_number)).all()]


def load_pos(conn, epoch: int, po_list: list[str] | None = None, exclude_invoice_ids: set[int] | None = None,
             lock: bool = False) -> dict[str, POInfo]:
    """Load POs with ledger state. `exclude_invoice_ids` removes an invoice's own claims
    (used when re-evaluating it or when a corrected invoice replaces a held one)."""
    exclude = set(exclude_invoice_ids or ())
    po_t, ln_t, v_t = db.purchase_orders, db.po_lines, db.vendors
    q = select(po_t, v_t.c.name.label("vendor_name")).select_from(
        po_t.outerjoin(v_t, and_(v_t.c.id == po_t.c.vendor_id, v_t.c.epoch == po_t.c.epoch))
    ).where(po_t.c.epoch == epoch)
    if po_list is not None:
        if not po_list:
            return {}
        q = q.where(po_t.c.po_number.in_(po_list))
    pos: dict[str, POInfo] = {}
    for r in conn.execute(q.order_by(po_t.c.po_number)).mappings():
        pos[r["po_number"]] = POInfo(
            po_number=r["po_number"], vendor_id=r["vendor_id"], vendor_name=r["vendor_name"] or "",
            order_date=r["order_date"], buyer_name=r["buyer_name"] or "", buyer_email=r["buyer_email"] or "",
            status=r["status"] or "open", lines={},
        )
    if not pos:
        return pos
    lq = select(ln_t).where(and_(ln_t.c.epoch == epoch, ln_t.c.po_number.in_(list(pos))))
    if lock and not db.config.IS_SQLITE:
        lq = lq.with_for_update()
    for r in conn.execute(lq.order_by(ln_t.c.po_number, ln_t.c.line_no)).mappings():
        pos[r["po_number"]].lines[r["line_no"]] = POLineInfo(
            po_number=r["po_number"], line_no=r["line_no"], item_code=r["item_code"] or "",
            description=r["description"], uom=r["uom"] or "", qty_ordered=D(r["qty_ordered"]),
            unit_price=D(r["unit_price"]), match_policy=r["match_policy"],
        )
    rq = select(db.receipts).where(and_(db.receipts.c.epoch == epoch, db.receipts.c.po_number.in_(list(pos))))
    for r in conn.execute(rq.order_by(db.receipts.c.received_date, db.receipts.c.id)).mappings():
        line = pos[r["po_number"]].lines.get(r["line_no"])
        if line is None:
            continue
        line.received += D(r["qty_received"])
        line.receipts.append({
            "id": r["id"], "qty": D(r["qty_received"]), "date": r["received_date"], "slip": r["slip_ref"],
            "source": r["source"], "by": r["created_by"],
        })
    c, inv = db.claims, db.invoices
    cq = select(c, inv.c.number_raw, inv.c.status.label("inv_status"), inv.c.run_id, inv.c.invoice_date).select_from(
        c.join(inv, inv.c.id == c.c.invoice_id)
    ).where(and_(c.c.epoch == epoch, c.c.po_number.in_(list(pos)), c.c.status.in_(["posted", "pending"])))
    for r in conn.execute(cq.order_by(c.c.id)).mappings():
        line = pos[r["po_number"]].lines.get(r["line_no"])
        if line is None:
            continue
        qty, price = D(r["qty"]), D(r["unit_price"])
        entry = {
            "claim_id": r["id"], "invoice_id": r["invoice_id"], "number": r["number_raw"], "qty": qty,
            "unit_price": price, "amount": D(r["amount"]), "status": r["status"], "run_id": r["run_id"],
            "invoice_status": r["inv_status"], "invoice_date": r["invoice_date"],
            "excluded": r["invoice_id"] in exclude,
        }
        line.claims.append(entry)
        if r["invoice_id"] in exclude:
            continue
        if r["status"] == "posted":
            line.billed += qty
        else:
            line.pending += qty
        line.variance_used += max(ZERO, qty * (price - line.unit_price))
    return pos


def ledger_signature(pos: dict[str, POInfo], keys: list[tuple[str, int]]) -> list:
    """A comparable fingerprint of the balances a decision depended on."""
    out = []
    for po, ln in sorted(keys):
        line = pos.get(po).lines.get(ln) if pos.get(po) else None
        if line is None:
            out.append([po, ln, None])
            continue
        out.append([po, ln, str(line.qty_ordered), str(line.received), str(line.billed), str(line.pending), str(line.variance_used)])
    return out


def receipts_covering(line: POLineInfo, start: Decimal, qty: Decimal) -> list[dict]:
    """Which receipts a claim of `qty` units, starting after `start` units already
    billed or pending, draws on. Receipts are consumed oldest first."""
    out, pos = [], ZERO
    end = start + qty
    for rc in line.receipts:
        lo, hi = pos, pos + rc["qty"]
        if hi > start and lo < end:
            out.append(rc)
        pos = hi
    return out
