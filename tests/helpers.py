"""Helpers: render an invoice, run it through the real pipeline, read the decision."""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select

from app import config, db
from app.pipeline import runner
from tools.make_invoices import compose_spec, demo_specs, render, to_scan

SAMPLES = config.SAMPLES_DIR


def run_bytes(data: bytes, name: str = "test.pdf", source: str = "upload") -> dict:
    rid = runner.create_run(data, name, source)
    runner.run_sync(rid)
    return load(rid)


def load(rid: str) -> dict:
    with db.connect() as conn:
        r = dict(conn.execute(select(db.runs).where(db.runs.c.id == rid)).mappings().first())
        ev = conn.execute(select(db.run_events).where(db.run_events.c.run_id == rid).order_by(db.run_events.c.seq)).mappings().all()
        inv = None
        if r["invoice_id"]:
            inv = dict(conn.execute(select(db.invoices).where(db.invoices.c.id == r["invoice_id"])).mappings().first())
    r["d"] = json.loads(r["decision"]) if r["decision"] else {}
    r["events"] = [dict(e) for e in ev]
    r["inv"] = inv
    assert r["status"] == "done", r.get("error")
    return r


def codes(r: dict) -> list[str]:
    return [x["code"] for x in r["d"].get("reasons", [])]


def sample(name: str) -> dict:
    return run_bytes((SAMPLES / name).read_bytes(), name, "sample")


def demo(key: str, **overrides) -> bytes:
    spec = demo_specs()[key]
    for k, v in overrides.items():
        setattr(spec, k, v)
    return render(spec)


def compose(vendor_id: str, number: str, po: str, items: list[dict], show_po: bool = True, **kw) -> dict:
    spec = compose_spec(vendor_id, number, kw.pop("inv_date", date(2026, 11, 30)), po, items, show_po=show_po,
                        template=kw.pop("template", "classic"), seed=1, **kw)
    return run_bytes(render(spec), f"{number}.pdf", "compose")


def ledger_line(po: str, line_no: int) -> dict:
    from app.pipeline import book
    with db.connect() as conn:
        pos = book.load_pos(conn, db.current_epoch(conn), [po])
    ln = pos[po].lines[line_no]
    return {"ordered": ln.qty_ordered, "received": ln.received, "billed": ln.billed, "pending": ln.pending, "open": ln.open}


D = Decimal
