"""Read-side queries for the pages. Every number on the dashboard is computed
from the runs, invoices, claims and holds tables, never kept separately."""
from __future__ import annotations

import json
import statistics
from datetime import datetime
from decimal import Decimal

from sqlalchemy import and_, desc, func, select

from . import config, db
from .money import ZERO, D
from .pipeline import book
from .pipeline.runner import STAGES

PRIMARY_SOURCES = ("upload", "sample", "compose", "retry", "eval", "seed")


def _dec(rec: str | None) -> dict:
    return db.loads(rec, {}) or {}


def stats() -> dict:
    with db.connect() as conn:
        runs = conn.execute(select(db.runs.c.id, db.runs.c.source, db.runs.c.disposition, db.runs.c.duration_ms,
                                   db.runs.c.primary_code, db.runs.c.decision, db.runs.c.total, db.runs.c.cost_usd)
                            .where(db.runs.c.status == "done")).mappings().all()
        epoch = db.current_epoch(conn)
        held = conn.execute(select(func.count(), func.coalesce(func.sum(db.invoices.c.total), 0)).where(and_(
            db.invoices.c.epoch == epoch, db.invoices.c.status == "on_hold"))).first()
    primary = [r for r in runs if r["source"] in PRIMARY_SOURCES]
    paid = [r for r in primary if r["disposition"] == "PAY"]
    stopped = ZERO
    stopped_n = 0
    # Overpayment prevented: each obligation counts once. A duplicate stops one extra payment
    # of the original invoice; re-sending it again stops nothing new, so later attempts are
    # counted as blocked attempts, not as more money.
    seen_originals: set = set()
    blocked_attempts = 0
    for r in primary:
        d = _dec(r["decision"])
        codes = {x["code"]: x.get("evidence", {}) for x in d.get("reasons", [])}
        amount = ZERO
        if "DUPLICATE" in codes:
            e = codes["DUPLICATE"]
            o = e.get("original") or {}
            key = o.get("invoice_id") or o.get("number") or r["id"]
            if key in seen_originals:
                blocked_attempts += 1
                continue
            seen_originals.add(key)
            amount = D(o.get("total") or (d.get("invoice") or {}).get("total") or 0)
        else:
            if "QTY_OVER_ORDERED" in codes:
                amount += D(codes["QTY_OVER_ORDERED"].get("over_gross") or codes["QTY_OVER_ORDERED"].get("over_net") or 0)
            if "PRICE_OVER_TOLERANCE" in codes:
                amount += D(codes["PRICE_OVER_TOLERANCE"].get("variance") or 0)
        if amount:
            stopped += amount
            stopped_n += 1
    durations = [r["duration_ms"] for r in primary if r["duration_ms"] is not None]
    costs = [float(r["cost_usd"] or 0) for r in primary]
    return {
        "processed": len(primary),
        "paid": len(paid),
        "paid_share": (len(paid) / len(primary) * 100) if primary else 0,
        "on_hold": int(held[0] or 0),
        "on_hold_value": D(held[1] or 0),
        "stopped_value": stopped,
        "stopped_n": stopped_n,
        "median_ms": statistics.median(durations) if durations else None,
        "avg_cost": (sum(costs) / len(costs)) if costs else 0,
        "returned": len([r for r in primary if r["disposition"] == "RETURN"]),
        "blocked_attempts": blocked_attempts,
        "held_runs": len([r for r in primary if r["disposition"] == "HOLD"]),
    }


def history(limit: int = 200) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute(select(db.runs).order_by(desc(db.runs.c.created_at)).limit(limit)).mappings().all()
        epoch = db.current_epoch(conn)
        inv_status = {r[0]: r[1] for r in conn.execute(select(db.invoices.c.id, db.invoices.c.status)).all()}
    out = []
    for r in rows:
        d = dict(r)
        d["decision"] = None
        d["current_epoch"] = r["data_epoch"] == epoch
        d["invoice_status"] = inv_status.get(r["invoice_id"])
        out.append(d)
    return out


def hold_queue() -> dict[str, list[dict]]:
    owners = {"vendor": [], "buyer": [], "receiving": [], "ap": []}
    with db.connect() as conn:
        epoch = db.current_epoch(conn)
        h, i = db.holds, db.invoices
        rows = conn.execute(select(h, i.c.number_raw, i.c.total, i.c.run_id.label("inv_run"), i.c.vendor_id,
                                   i.c.vendor_name_raw, i.c.po_number)
                            .select_from(h.join(i, i.c.id == h.c.invoice_id))
                            .where(and_(h.c.epoch == epoch, h.c.status == "open", i.c.status == "on_hold"))
                            .order_by(h.c.created_at)).mappings().all()
        vend = {v["id"]: v["name"] for v in book.vendor_rows(conn, epoch)}
    now = db.now()
    for r in rows:
        age = now - r["created_at"] if r["created_at"] else None
        owners.setdefault(r["owner"], []).append({
            "code": r["code"], "detail": r["detail"], "release_when": r["release_when"], "number": r["number_raw"],
            "total": r["total"], "run_id": r["inv_run"], "vendor": vend.get(r["vendor_id"], r["vendor_name_raw"] or "Unknown"),
            "po": r["po_number"], "age_s": age.total_seconds() if age else 0, "risk": r["amount_at_risk"],
        })
    return owners


def po_book(vendor_id: str | None = None) -> list[dict]:
    with db.connect() as conn:
        epoch = db.current_epoch(conn)
        pos = book.load_pos(conn, epoch)
    out = []
    for po in pos.values():
        if vendor_id and po.vendor_id != vendor_id:
            continue
        lines = []
        for ln in po.lines.values():
            lines.append({
                "line_no": ln.line_no, "item_code": ln.item_code, "description": ln.description, "uom": ln.uom,
                "ordered": ln.qty_ordered, "received": ln.received if ln.three_way else None, "billed": ln.billed,
                "pending": ln.pending, "open": ln.open, "cap": ln.cap, "unit_price": ln.unit_price, "three_way": ln.three_way,
                "receipts": ln.receipts, "claims": ln.claims, "variance_used": ln.variance_used,
                "value": ln.qty_ordered * ln.unit_price,
            })
        total_open = sum((max(ZERO, l["open"]) * l["unit_price"] for l in lines), ZERO)
        out.append({"po": po, "lines": lines, "open_value": total_open,
                    "billed_value": sum((l["billed"] * l["unit_price"] for l in lines), ZERO),
                    "value": sum((l["value"] for l in lines), ZERO)})
    return out


def run_view(run_id: str) -> dict | None:
    with db.connect() as conn:
        run = conn.execute(select(db.runs).where(db.runs.c.id == run_id)).mappings().first()
        if not run:
            return None
        run = dict(run)
        events = conn.execute(select(db.run_events).where(db.run_events.c.run_id == run_id)
                              .order_by(db.run_events.c.seq)).mappings().all()
        inv = None
        holds, acts, claims = [], [], []
        if run["invoice_id"]:
            inv = conn.execute(select(db.invoices).where(db.invoices.c.id == run["invoice_id"])).mappings().first()
            inv = dict(inv) if inv else None
            holds = [dict(h) for h in conn.execute(select(db.holds).where(db.holds.c.invoice_id == run["invoice_id"])
                                                   .order_by(db.holds.c.id)).mappings().all()]
            acts = [dict(a) for a in conn.execute(select(db.actions).where(db.actions.c.invoice_id == run["invoice_id"])
                                                  .order_by(db.actions.c.at)).mappings().all()]
            claims = [dict(c) for c in conn.execute(select(db.claims).where(db.claims.c.invoice_id == run["invoice_id"])
                                                    .order_by(db.claims.c.id)).mappings().all()]
        children = [dict(r) for r in conn.execute(select(db.runs.c.id, db.runs.c.source, db.runs.c.created_at,
                                                         db.runs.c.disposition)
                                                  .where(db.runs.c.parent_run_id == run_id)).mappings().all()]
        epoch = db.current_epoch(conn)
        from .actions import can_release
        rel = can_release(conn, inv["id"]) if inv and inv["status"] == "on_hold" else (False, "")
    decision = _dec(run["decision"])
    return {
        "run": run, "events": [ev_json(e) for e in events], "decision": decision, "invoice": inv, "holds": holds,
        "actions": acts, "claims": claims, "children": children, "current_epoch": run["data_epoch"] == epoch,
        "is_latest": bool(inv and inv["run_id"] == run_id), "can_release": rel[0], "release_block": rel[1],
        "read": db.loads(run["read_json"], {}) or {},
    }


def ev_json(e) -> dict:
    return {
        "seq": e["seq"], "stage": e["stage"], "phase": e["phase"], "status": e["status"],
        "at": e["at"].isoformat(timespec="milliseconds") if isinstance(e["at"], datetime) else str(e["at"]),
        "duration_ms": float(e["duration_ms"]) if e["duration_ms"] is not None else None,
        "summary": e["summary"], "detail": db.loads(e["detail"], {}),
    }


def events_after(run_id: str, after: int) -> dict:
    with db.connect() as conn:
        run = conn.execute(select(db.runs.c.status, db.runs.c.disposition, db.runs.c.headline, db.runs.c.duration_ms,
                                  db.runs.c.error).where(db.runs.c.id == run_id)).mappings().first()
        if not run:
            return {"error": "not found"}
        evs = conn.execute(select(db.run_events).where(and_(db.run_events.c.run_id == run_id, db.run_events.c.seq > after))
                           .order_by(db.run_events.c.seq)).mappings().all()
    return {"events": [ev_json(e) for e in evs], "status": run["status"], "disposition": run["disposition"],
            "headline": run["headline"], "duration_ms": run["duration_ms"], "error": run["error"],
            "done": run["status"] in ("done", "error")}


def recent_lines(limit: int = 6) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute(select(db.runs.c.id, db.runs.c.disposition, db.runs.c.headline, db.runs.c.vendor_name,
                                   db.runs.c.invoice_number, db.runs.c.primary_code, db.runs.c.created_at,
                                   db.runs.c.duration_ms)
                            .where(and_(db.runs.c.status == "done", db.runs.c.source.in_(PRIMARY_SOURCES)))
                            .order_by(desc(db.runs.c.created_at)).limit(limit)).mappings().all()
    return [dict(r) for r in rows]


def stage_meta() -> list[dict]:
    desc_ = {
        "intake": "Fingerprints the file, counts its pages and checks for a text layer. A file already received ends the run here.",
        "read": "Copies every field exactly as printed into a fixed form. A scan is read twice, independently.",
        "verify": "Finds each value word for word in the PDF's text, or checks that both reads of a scan agree, and redoes the arithmetic.",
        "vendor": "Looks the vendor up by exact name, known alias or tax ID. A name that is merely close does not count.",
        "resolve_po": "Uses the PO quoted on the invoice. If there is none, it accepts a PO only when exactly one of the vendor's open POs fits.",
        "map_lines": "Matches invoice lines to PO lines by item code, then by description. The model suggests matches only for lines left over, and their prices are checked.",
        "ledger": "Works out ordered, received, billed, pending and still open for each PO line the invoice touches.",
        "duplicates": "Compares the invoice with every earlier one from the vendor, and uses the open balance to tell a re-send from a second delivery.",
        "decide": "Applies the checks in a fixed order. Any reason to return wins, then any reason to hold. A check that could not be done never counts as passed.",
        "explain": "Writes a short summary and a message to whoever has to act. Every figure in it must appear in the decision record.",
        "commit": "Checks the balance and the earlier invoices again under a lock, then saves the invoice, its claim and any holds together.",
    }
    return [{"key": k, "name": n, "kind": kind, "desc": desc_[k]} for k, n, kind in STAGES]


def samples() -> list[dict]:
    p = config.SAMPLES_DIR / "manifest.json"
    if not p.exists():
        return []
    return json.loads(p.read_text(encoding="utf-8"))


def policy_rows() -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute(select(db.policy)).mappings().all()
        acts = conn.execute(select(db.actions).where(db.actions.c.kind == "policy").order_by(desc(db.actions.c.at)).limit(8)).mappings().all()
    return [dict(r) for r in rows], [dict(a) for a in acts]


def eval_report() -> dict | None:
    with db.connect() as conn:
        r = conn.execute(select(db.eval_reports).order_by(desc(db.eval_reports.c.created_at)).limit(1)).mappings().first()
    if r:
        return {"created_at": r["created_at"], "pack": r["pack"], **json.loads(r["report"])}
    p = config.ROOT / "eval" / "results" / "latest.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return None


def vendor_list() -> list[dict]:
    with db.connect() as conn:
        return book.vendor_rows(conn, db.current_epoch(conn))
