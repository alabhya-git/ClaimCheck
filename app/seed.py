"""Seed import and "Reset demo data".

The CSVs in data/seed are the input format (the purchasing spreadsheet and the
receiving log). They are not the system of record: each reset imports them into
a fresh `data_epoch`, and the ledger and the invoice registry only ever read the
current epoch. Runs from earlier epochs stay visible in history.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select

from . import config, db
from .money import D, norm_invoice_number


def _rows(name: str) -> list[dict]:
    with open(config.SEED_DIR / name, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def load_epoch(conn, epoch: int) -> None:
    ts = db.now()
    for r in _rows("vendors.csv"):
        conn.execute(db.vendors.insert().values(
            epoch=epoch, id=r["id"], name=r["name"], aliases=r["aliases"], tax_id=r["tax_id"],
            terms_days=int(r["terms_days"]), status=r["status"], email=r["email"],
            address=r["address"], prefix=r.get("prefix", ""),
        ))
    for r in _rows("purchase_orders.csv"):
        conn.execute(db.purchase_orders.insert().values(epoch=epoch, **r))
    for r in _rows("po_lines.csv"):
        conn.execute(db.po_lines.insert().values(
            epoch=epoch, po_number=r["po_number"], line_no=int(r["line_no"]), item_code=r["item_code"],
            description=r["description"], uom=r["uom"], qty_ordered=D(r["qty_ordered"]),
            unit_price=D(r["unit_price"]), match_policy=r["match_policy"],
        ))
    for r in _rows("receipts.csv"):
        conn.execute(db.receipts.insert().values(
            epoch=epoch, po_number=r["po_number"], line_no=int(r["line_no"]),
            qty_received=D(r["qty_received"]), received_date=r["received_date"],
            slip_ref=r["slip_ref"], source="seed", created_by="receiving log", created_at=ts,
        ))
    # Invoice history: one CSV row per invoice line.
    by_number: dict[str, list[dict]] = {}
    for r in _rows("invoice_history.csv"):
        by_number.setdefault(r["number"], []).append(r)
    for number, lines in by_number.items():
        h = lines[0]
        res = conn.execute(db.invoices.insert().values(
            epoch=epoch, run_id=None, source="history", vendor_id=h["vendor_id"],
            vendor_name_raw="", number_raw=number, number_norm=norm_invoice_number(number),
            invoice_date=h["invoice_date"], due_date=h["due_date"], po_number=h["po_number"],
            po_inferred=False, currency="USD", subtotal=D(h["subtotal"]), tax=D(h["tax"]),
            freight=D(h["freight"]), total=D(h["total"]), file_sha256=None, disposition="PAY",
            status=h["status"], confirmations="{}", created_at=ts, updated_at=ts,
        ))
        inv_id = res.inserted_primary_key[0]
        for i, ln in enumerate(lines):
            qty, price = D(ln["qty"]), D(ln["unit_price"])
            conn.execute(db.invoice_lines.insert().values(
                invoice_id=inv_id, line_index=i, description=ln["description"], item_code="",
                qty=qty, unit_price=price, amount=(qty * price).quantize(Decimal("0.01")),
                po_line_no=int(ln["line_no"]), mapping_basis="history",
            ))
            conn.execute(db.claims.insert().values(
                epoch=epoch, invoice_id=inv_id, po_number=ln["po_number"], line_no=int(ln["line_no"]),
                qty=qty, unit_price=price, amount=(qty * price).quantize(Decimal("0.01")),
                status="posted", created_at=ts, updated_at=ts,
            ))


def reset_policy(conn, actor: str = "reset") -> None:
    conn.execute(db.policy.delete())
    for k, v in config.POLICY_DEFAULTS.items():
        conn.execute(db.policy.insert().values(key=k, value=v, updated_at=db.now(), updated_by=actor))


def reset_demo(actor: str = "reviewer") -> int:
    """Start a new data epoch with the seed data. Returns the new epoch."""
    with db.tx() as conn:
        with db.LEDGER_LOCK:
            epoch = db.current_epoch(conn) + 1
            load_epoch(conn, epoch)
            db.set_state(conn, "epoch", str(epoch))
            reset_policy(conn, actor)
            conn.execute(db.actions.insert().values(
                at=db.now(), kind="reset", actor=actor, note=f"Demo data reset to epoch {epoch}", epoch=epoch,
            ))
    return epoch


def ensure_seeded() -> None:
    db.init_db()
    with db.connect() as conn:
        epoch = db.current_epoch(conn)
    if epoch == 0:
        reset_demo("first start")


# --- policy --------------------------------------------------------------------

@dataclass(frozen=True)
class Policy:
    price_tolerance_pct: Decimal
    qty_tolerance_pct: Decimal
    cumulative_variance_cap: Decimal
    rounding_tolerance: Decimal
    line_tolerance: Decimal
    freight_max_amount: Decimal
    freight_max_pct: Decimal
    policy_version: str

    @classmethod
    def from_map(cls, m: dict[str, str]) -> "Policy":
        d = {**config.POLICY_DEFAULTS, **m}
        return cls(
            price_tolerance_pct=D(d["price_tolerance_pct"]),
            qty_tolerance_pct=D(d["qty_tolerance_pct"]),
            cumulative_variance_cap=D(d["cumulative_variance_cap"]),
            rounding_tolerance=D(d["rounding_tolerance"]),
            line_tolerance=D(d["line_tolerance"]),
            freight_max_amount=D(d["freight_max_amount"]),
            freight_max_pct=D(d["freight_max_pct"]),
            policy_version=d["policy_version"],
        )

    def as_dict(self) -> dict:
        return {k: (str(v) if isinstance(v, Decimal) else v) for k, v in self.__dict__.items()}

    @property
    def price_factor(self) -> Decimal:
        return 1 + self.price_tolerance_pct / 100

    @property
    def qty_factor(self) -> Decimal:
        return 1 + self.qty_tolerance_pct / 100


def load_policy(conn) -> Policy:
    rows = conn.execute(select(db.policy.c.key, db.policy.c.value)).all()
    return Policy.from_map({k: v for k, v in rows})


DEFAULT_POLICY = Policy.from_map({})
