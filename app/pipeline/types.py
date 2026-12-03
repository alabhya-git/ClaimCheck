"""Plain data passed between stages. No database handles live in here."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from ..money import ZERO


@dataclass
class PLine:
    index: int
    description: str
    item_code: str
    qty: Decimal | None
    unit: str
    unit_price: Decimal | None
    amount: Decimal | None
    is_freight: bool = False
    # net values used for matching (differ from printed values only when tax is included)
    net_unit_price: Decimal | None = None
    net_amount: Decimal | None = None


@dataclass
class PInvoice:
    doc_type: str
    vendor_name: str
    vendor_tax_id: str
    number: str
    number_norm: str
    date: date | None
    date_printed: str
    date_ambiguous: bool
    po_refs: list[str]
    po_raw: str
    currency: str
    lines: list[PLine]
    subtotal: Decimal | None
    tax_rate: Decimal | None
    tax: Decimal | None
    freight: Decimal | None
    total: Decimal | None
    tax_treatment: str
    terms: str
    notes: list[str]
    illegible: list[str]

    @property
    def freight_total(self) -> Decimal:
        lines = sum((ln.amount or ZERO) for ln in self.lines if ln.is_freight)
        return (self.freight or ZERO) + lines

    @property
    def goods_lines(self) -> list[PLine]:
        return [ln for ln in self.lines if not ln.is_freight]


@dataclass
class POLineInfo:
    po_number: str
    line_no: int
    item_code: str
    description: str
    uom: str
    qty_ordered: Decimal
    unit_price: Decimal
    match_policy: str
    received: Decimal = ZERO
    billed: Decimal = ZERO
    pending: Decimal = ZERO
    variance_used: Decimal = ZERO
    receipts: list[dict] = field(default_factory=list)
    claims: list[dict] = field(default_factory=list)

    @property
    def three_way(self) -> bool:
        return self.match_policy != "two_way"

    @property
    def cap(self) -> Decimal:
        """What may be billed in total: min(ordered, received) for goods, ordered for services."""
        return min(self.qty_ordered, self.received) if self.three_way else self.qty_ordered

    @property
    def open(self) -> Decimal:
        return self.cap - self.billed - self.pending

    @property
    def open_vs_order(self) -> Decimal:
        return self.qty_ordered - self.billed - self.pending

    def snapshot(self) -> dict:
        return {
            "ordered": self.qty_ordered, "received": self.received if self.three_way else None,
            "billed": self.billed, "pending": self.pending, "open": self.open,
            "variance_used": self.variance_used,
        }


@dataclass
class POInfo:
    po_number: str
    vendor_id: str
    vendor_name: str
    order_date: str
    buyer_name: str
    buyer_email: str
    status: str
    lines: dict[int, POLineInfo]


@dataclass
class LineMap:
    index: int                    # invoice line index
    po_line_no: int | None
    basis: str                    # item code | description | price + description | ai | person | bundle | freight | none
    score: float = 0.0
    note: str = ""
    qty: Decimal | None = None    # claim quantity (bundle lines claim per PO line)
    unit_price: Decimal | None = None


@dataclass
class Claim:
    po_number: str
    line_no: int
    qty: Decimal
    unit_price: Decimal
    amount: Decimal
    invoice_lines: list[int]
