"""Human actions. Every one is logged with who, when and why.

  release      a person releases a hold with a typed reason; the pending claim posts
  return       a person returns a held invoice to the vendor; its claim is voided
  confirm      a person confirms one field (or picks the PO, maps a line, confirms
               the vendor); the invoice then re-evaluates with no new AI call
  receipt      receiving logs a delivery against a PO line
  policy       tolerances change; held invoices can be re-evaluated against them
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from sqlalchemy import and_, select

from . import config, db
from .money import D, from_iso
from .pipeline import runner


class ActionError(Exception):
    pass


def _clean_actor(actor: str | None) -> str:
    a = (actor or "").strip()[:80]
    return a or "Reviewer"


def _run_and_invoice(conn, run_id: str):
    run = conn.execute(select(db.runs).where(db.runs.c.id == run_id)).mappings().first()
    if not run:
        raise ActionError("Run not found")
    if not run["invoice_id"]:
        raise ActionError("This run has no invoice record")
    inv = conn.execute(select(db.invoices).where(db.invoices.c.id == run["invoice_id"])).mappings().first()
    if inv["epoch"] != db.current_epoch(conn):
        raise ActionError("This invoice belongs to an earlier data reset; run it again to act on it")
    return dict(run), dict(inv)


def latest_run_for_invoice(conn, invoice_id: int) -> str | None:
    return conn.execute(select(db.invoices.c.run_id).where(db.invoices.c.id == invoice_id)).scalar()


def can_release(conn, invoice_id: int) -> tuple[bool, str]:
    holds = conn.execute(select(db.holds.c.code).where(and_(db.holds.c.invoice_id == invoice_id,
                                                           db.holds.c.status == "open"))).scalars().all()
    blocked = {"PO_UNRESOLVED": "pick the PO first", "LINE_UNMATCHED": "map the line first",
               "CONFIRM_VALUE": "confirm the value first", "CREDIT_NOTE": "apply the credit note by hand"}
    for h in holds:
        if h in blocked:
            return False, f"Release is not available while the hold is “{h.replace('_', ' ').lower()}”: {blocked[h]}."
    pending = conn.execute(select(db.claims.c.id).where(and_(db.claims.c.invoice_id == invoice_id,
                                                            db.claims.c.status == "pending"))).first()
    if not pending:
        return False, "There is no pending claim to post."
    return True, ""


def can_release_run(run_id: str) -> tuple[bool, str]:
    with db.connect() as conn:
        inv_id = conn.execute(select(db.runs.c.invoice_id).where(db.runs.c.id == run_id)).scalar()
        return can_release(conn, inv_id) if inv_id else (False, "No invoice record")


def release(run_id: str, actor: str, note: str) -> str:
    actor, note = _clean_actor(actor), (note or "").strip()
    if len(note) < 3:
        raise ActionError("A release needs a reason")
    with db.LEDGER_LOCK:
        with db.tx() as conn:
            run, inv = _run_and_invoice(conn, run_id)
            if inv["status"] != "on_hold":
                raise ActionError(f"The invoice is {inv['status'].replace('_', ' ')}, not on hold")
            ok, why = can_release(conn, inv["id"])
            if not ok:
                raise ActionError(why)
            ts = db.now()
            conn.execute(db.holds.update().where(and_(db.holds.c.invoice_id == inv["id"], db.holds.c.status == "open"))
                         .values(status="released", released_by=actor, release_note=note, released_at=ts))
            conn.execute(db.claims.update().where(and_(db.claims.c.invoice_id == inv["id"], db.claims.c.status == "pending"))
                         .values(status="posted", updated_at=ts))
            conn.execute(db.invoices.update().where(db.invoices.c.id == inv["id"]).values(status="released", updated_at=ts))
            conn.execute(db.actions.insert().values(at=ts, kind="release", actor=actor, note=note, run_id=inv["run_id"],
                                                    invoice_id=inv["id"], epoch=inv["epoch"]))
    return inv["run_id"]


def return_to_vendor(run_id: str, actor: str, note: str) -> str:
    actor = _clean_actor(actor)
    with db.LEDGER_LOCK:
        with db.tx() as conn:
            run, inv = _run_and_invoice(conn, run_id)
            if inv["status"] != "on_hold":
                raise ActionError(f"The invoice is {inv['status'].replace('_', ' ')}, not on hold")
            ts = db.now()
            conn.execute(db.holds.update().where(and_(db.holds.c.invoice_id == inv["id"], db.holds.c.status == "open"))
                         .values(status="returned", released_by=actor, release_note=note or "returned to vendor", released_at=ts))
            conn.execute(db.claims.update().where(and_(db.claims.c.invoice_id == inv["id"], db.claims.c.status == "pending"))
                         .values(status="void", updated_at=ts))
            conn.execute(db.invoices.update().where(db.invoices.c.id == inv["id"]).values(status="returned", updated_at=ts))
            conn.execute(db.actions.insert().values(at=ts, kind="return", actor=actor, note=note or "", run_id=inv["run_id"],
                                                    invoice_id=inv["id"], epoch=inv["epoch"]))
    return inv["run_id"]


CONFIRMABLE_PREFIX = ("lines[", "map[")
CONFIRMABLE = {"vendor_name", "invoice_number", "invoice_date", "po_reference", "subtotal", "tax_amount", "freight", "total",
               "po_number", "vendor_id", "bundle"}


def confirm(run_id: str, actor: str, values: dict[str, str]) -> str:
    """Store confirmed values on the invoice and re-evaluate it. Returns the new run id."""
    actor = _clean_actor(actor)
    clean = {}
    for k, v in values.items():
        v = (v or "").strip()
        if not v:
            continue
        if k not in CONFIRMABLE and not k.startswith(CONFIRMABLE_PREFIX):
            raise ActionError(f"Unknown field {k}")
        clean[k] = v
    if not clean:
        raise ActionError("Nothing to confirm")
    with db.tx() as conn:
        run, inv = _run_and_invoice(conn, run_id)
        if inv["status"] != "on_hold":
            raise ActionError(f"The invoice is {inv['status'].replace('_', ' ')}, not on hold")
        if inv["run_id"] != run_id:
            raise ActionError("A newer evaluation of this invoice exists; act on the latest run")
        conf = db.loads(inv["confirmations"], {}) or {}
        ts = db.now()
        for k, v in clean.items():
            conf[k] = {"value": v, "by": actor, "at": ts.isoformat(timespec="seconds")}
        conn.execute(db.invoices.update().where(db.invoices.c.id == inv["id"]).values(confirmations=db.dumps(conf)))
        conn.execute(db.actions.insert().values(at=ts, kind="confirm", actor=actor,
                                                note=", ".join(f"{k} = {v}" for k, v in clean.items()),
                                                run_id=run_id, invoice_id=inv["id"], epoch=inv["epoch"], detail=db.dumps(clean)))
    rid = runner.create_reeval(run_id, source="confirm")
    runner.submit(rid)
    return rid


def reevaluate(run_id: str, actor: str = "") -> str:
    with db.tx() as conn:
        run, inv = _run_and_invoice(conn, run_id)
        if inv["status"] != "on_hold":
            raise ActionError(f"Only held invoices re-evaluate; this one is {inv['status'].replace('_', ' ')}")
        if inv["run_id"] != run_id:
            raise ActionError("A newer evaluation of this invoice exists; act on the latest run")
        conn.execute(db.actions.insert().values(at=db.now(), kind="reevaluate", actor=_clean_actor(actor), note="",
                                                run_id=run_id, invoice_id=inv["id"], epoch=inv["epoch"]))
    rid = runner.create_reeval(run_id)
    runner.submit(rid)
    return rid


def add_receipt(po_number: str, line_no: int, qty: str, received_date: str, slip_ref: str, actor: str) -> dict:
    actor = _clean_actor(actor)
    try:
        q = D(qty)
    except (InvalidOperation, ValueError):
        raise ActionError("Quantity must be a number")
    if q <= 0 or q > Decimal("1000000"):
        raise ActionError("Quantity must be positive")
    d = from_iso(received_date) or from_iso(config.TODAY_ISO)
    with db.LEDGER_LOCK:
        with db.tx() as conn:
            epoch = db.current_epoch(conn)
            ln = conn.execute(select(db.po_lines).where(and_(db.po_lines.c.epoch == epoch, db.po_lines.c.po_number == po_number,
                                                             db.po_lines.c.line_no == int(line_no)))).mappings().first()
            if not ln:
                raise ActionError("PO line not found")
            ts = db.now()
            conn.execute(db.receipts.insert().values(
                epoch=epoch, po_number=po_number, line_no=int(line_no), qty_received=q, received_date=d.isoformat(),
                slip_ref=(slip_ref or "").strip()[:40] or f"RS-{ts.strftime('%H%M%S')}", source="user", created_by=actor,
                created_at=ts))
            conn.execute(db.actions.insert().values(at=ts, kind="receipt", actor=actor,
                                                    note=f"{po_number} line {line_no}: +{q} on {d.isoformat()}", epoch=epoch))
            held = held_on_line(conn, epoch, po_number, int(line_no))
    return {"po_number": po_number, "line_no": int(line_no), "qty": str(q), "held": held}


def held_on_line(conn, epoch: int, po_number: str, line_no: int) -> list[dict]:
    c, i = db.claims, db.invoices
    rows = conn.execute(select(i.c.id, i.c.number_raw, i.c.run_id).select_from(c.join(i, i.c.id == c.c.invoice_id)).where(and_(
        c.c.epoch == epoch, c.c.po_number == po_number, c.c.line_no == line_no, c.c.status == "pending",
        i.c.status == "on_hold"))).all()
    return [{"invoice_id": r[0], "number": r[1], "run_id": r[2]} for r in rows]


POLICY_FIELDS = {
    "price_tolerance_pct": (Decimal("0"), Decimal("50")),
    "qty_tolerance_pct": (Decimal("0"), Decimal("50")),
    "cumulative_variance_cap": (Decimal("0"), Decimal("1000000")),
    "rounding_tolerance": (Decimal("0"), Decimal("100")),
    "line_tolerance": (Decimal("0"), Decimal("10")),
    "freight_max_amount": (Decimal("0"), Decimal("100000")),
    "freight_max_pct": (Decimal("0"), Decimal("100")),
}


def save_policy(values: dict[str, str], actor: str) -> list[str]:
    actor = _clean_actor(actor)
    changed = []
    with db.tx() as conn:
        cur = {k: v for k, v in conn.execute(select(db.policy.c.key, db.policy.c.value)).all()}
        ts = db.now()
        for k, (lo, hi) in POLICY_FIELDS.items():
            if k not in values or values[k] in (None, ""):
                continue
            try:
                v = D(values[k])
            except (InvalidOperation, ValueError):
                raise ActionError(f"{k} must be a number")
            if not (lo <= v <= hi):
                raise ActionError(f"{k} must be between {lo} and {hi}")
            sv = format(v.normalize(), "f")
            if D(cur.get(k, "0")) != v:
                changed.append(f"{k}: {cur.get(k)} → {sv}")
                conn.execute(db.policy.update().where(db.policy.c.key == k).values(value=sv, updated_at=ts, updated_by=actor))
        if changed:
            version = ts.strftime("%Y-%m-%d.%H%M%S")
            conn.execute(db.policy.update().where(db.policy.c.key == "policy_version").values(value=version, updated_at=ts,
                                                                                              updated_by=actor))
            conn.execute(db.actions.insert().values(at=ts, kind="policy", actor=actor, note="; ".join(changed),
                                                    epoch=db.current_epoch(conn)))
    return changed
