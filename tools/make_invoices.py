"""Invoice PDF generator: three vendor templates, a scan degrader and the demo samples.

    python -m tools.make_invoices samples      # writes data/samples/*.pdf + manifest.json

Every printed string is produced once, recorded as ground truth, and drawn, so
the ground-truth JSON is exactly what the page shows.
"""
from __future__ import annotations

import io
import json
import random
import sys
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "data" / "samples"
CENT = Decimal("0.01")
W, H = letter

BILL_TO = ["Kestrel Components", "Accounts Payable", "1400 Airway Dr", "Dayton, OH 45414"]


def q2(x) -> Decimal:
    return Decimal(x).quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass
class Party:
    name: str
    address: list[str]
    tax_id: str = ""
    email: str = ""
    phone: str = ""
    accent: str = "#2563eb"


@dataclass
class Item:
    description: str
    qty: Decimal
    unit_price: Decimal
    unit: str = ""
    item_code: str = ""
    amount: Decimal | None = None  # override the printed amount


@dataclass
class InvoiceSpec:
    vendor: Party
    number: str
    date: date
    lines: list[Item]
    po_number: str = ""
    tax_rate: Decimal = Decimal("8.25")
    freight: Decimal = Decimal("0")
    terms: str = "Net 30"
    notes: list[str] = field(default_factory=list)
    stamp: str = ""
    delivered: str = ""
    subtotal_override: Decimal | None = None
    tax_override: Decimal | None = None
    total_override: Decimal | None = None
    template: str = "classic"
    title: str = "INVOICE"
    omit_number: bool = False


VENDORS: dict[str, Party] = {
    "V001": Party("Brightline Fasteners", ["2200 Foundry Rd", "Toledo, OH 43607"], "31-4471902",
                  "ar@brightline-fasteners.example", "(419) 555-0142", "#2563eb"),
    "V002": Party("Northgate Packaging", ["18 Harbor Way", "Erie, PA 16507"], "27-8830144",
                  "billing@northgate-pack.example", "(814) 555-0190", "#0f766e"),
    "V003": Party("Calder Hydraulic Supply", ["905 Mill St", "Fort Wayne, IN 46802"], "36-1005821",
                  "ar@calder-hydraulic.example", "(260) 555-0117", "#b45309"),
    "V004": Party("Tessmer Industrial Supply", ["41 Commerce Pkwy", "Lansing, MI 48906"], "38-5587013",
                  "invoices@tessmer-supply.example", "(517) 555-0163", "#7c3aed"),
    "V005": Party("Orrin Tool & Die", ["77 Lathe Ave", "Akron, OH 44308"], "34-7718250",
                  "accounts@orrin-tool.example", "(330) 555-0108", "#374151"),
    "V006": Party("Pellham Metals", ["300 Ore Dock Rd", "Ashtabula, OH 44004"], "35-6620019",
                  "ar@pellham-metals.example", "(440) 555-0175", "#64748b"),
    "V007": Party("Larkspur Safety Co", ["9 Signal Hill Rd", "Muncie, IN 47303"], "39-2214786",
                  "billing@larkspur-safety.example", "(765) 555-0136", "#ea580c"),
}

# How each vendor words the PO lines on its own invoices (vendor codes, vendor text).
VENDOR_WORDING: dict[tuple[str, int], tuple[str, str, str]] = {
    ("PO-4471", 1): ("HEX BOLT M8X40 ZP (100)", "BF-M840Z", "BX"),
    ("PO-4502", 1): ("Carton bundle 24x18x12 (25)", "NG-CB2418", "BDL"),
    ("PO-4502", 2): ('Stretch film 18" x 1500\'', "NG-SF18", "RL"),
    ("PO-4388", 1): ('Hose assy 1/2" x 36" JIC fem', "CH-1236J", "EA"),
    ("PO-4460", 1): ("Nitrile exam gloves L 100/bx", "TS-GL-L", "BX"),
    ("PO-4495", 1): ("Nitrile exam gloves L 100/bx", "TS-GL-L", "BX"),
    ("PO-4495", 2): ("Safety glasses clear AF", "TS-SG-CAF", "EA"),
    ("PO-4510", 1): ("Safety glasses clear AF", "TS-SG-CAF", "EA"),
    ("PO-4510", 2): ("Cut sleeve 18in A4", "TS-CS18", "EA"),
    ("PO-4479", 1): ("Carbide end mill 1/2 4FL", "OT-EM-0504", "EA"),
    ("PO-4479", 2): ("Keyless drill chuck 1/2 JT33", "OT-KC-12", "EA"),
    ("PO-4530", 1): ("HEX BOLT M10X50 ZP (50)", "BF-M1050Z", "BX"),
    ("PO-4530", 2): ("FLAT WASHER M10 ZP (200)", "BF-FW10Z", "BX"),
    ("PO-4540", 1): ("Hyd cylinder 2in bore 12in stroke", "CH-CY2012", "EA"),
    ("PO-4540", 2): ("Seal kit 2in cyl", "CH-SK2", "EA"),
    ("PO-4550", 1): ("Spindle repair - Haas VF-2", "OT-SVC-SP", "JOB"),
    ("PO-4550", 2): ("CMM calibration visit", "OT-SVC-CAL", "VISIT"),
    ("PO-4560", 1): ("Kraft paper roll 36in", "NG-KP36", "RL"),
    ("PO-4560", 2): ("Packing tape 3in (24/cs)", "NG-PT3", "CS"),
    ("PO-4570", 1): ("Hi-vis vest class 2 L", "LS-HV2L", "EA"),
    ("PO-4570", 2): ("Foam ear plugs (200)", "LS-EP200", "BX"),
}


# --- printed formats per template -------------------------------------------

def _money(v: Decimal, style: str, symbol: bool = False) -> str:
    v = q2(v)
    if style == "ledger":
        s = f"{v:.2f}"
    else:
        s = f"{v:,.2f}"
    return f"${s}" if symbol else s


def _price(v: Decimal, style: str) -> str:
    v = Decimal(v)
    if style == "ledger":
        return f"{v:.3f}"
    s = f"{v.normalize():f}"
    if "." not in s or len(s.split(".")[1]) < 2:
        s = f"{v:.2f}"
    return s if style != "modern" else f"${s}"


def _qty(v: Decimal) -> str:
    v = Decimal(v)
    return f"{int(v):,}" if v == v.to_integral() else f"{v.normalize():f}"


def _date(d: date, style: str) -> str:
    if style == "modern":
        return f"{d.strftime('%b')} {d.day}, {d.year}"
    if style == "ledger":
        return d.isoformat()
    return f"{d.day} {d.strftime('%b')} {d.year}"


def _rate(r: Decimal) -> str:
    return f"{Decimal(r).normalize():f}%"


def compute(spec: InvoiceSpec) -> dict:
    amounts = [q2(it.amount if it.amount is not None else Decimal(it.qty) * Decimal(it.unit_price)) for it in spec.lines]
    subtotal = q2(spec.subtotal_override if spec.subtotal_override is not None else sum(amounts, Decimal(0)))
    tax = q2(spec.tax_override if spec.tax_override is not None else subtotal * Decimal(spec.tax_rate) / 100)
    freight = q2(spec.freight)
    total = q2(spec.total_override if spec.total_override is not None else subtotal + tax + freight)
    return {"amounts": amounts, "subtotal": subtotal, "tax": tax, "freight": freight, "total": total}


def truth(spec: InvoiceSpec) -> dict:
    """Ground truth in the read schema: strings exactly as printed."""
    st = spec.template
    c = compute(spec)
    up = (lambda s: s.upper()) if st == "ledger" else (lambda s: s)
    return {
        "doc_type": "invoice",
        "vendor_name": up(spec.vendor.name),
        "vendor_tax_id": spec.vendor.tax_id,
        "invoice_number": "" if spec.omit_number else spec.number,
        "invoice_date_printed": _date(spec.date, st),
        "invoice_date_iso": spec.date.isoformat(),
        "date_is_ambiguous": False,
        "po_reference": spec.po_number,
        "other_references": [f"Delivered {_date_short(spec.delivered)}"] if spec.delivered else [],
        "currency": "USD",
        "lines": [
            {
                "description": up(it.description), "item_code": it.item_code, "quantity": _qty(it.qty),
                "unit": up(it.unit), "unit_price": _price(it.unit_price, st), "amount": _money(a, st, st == "modern"),
            }
            for it, a in zip(spec.lines, c["amounts"])
        ],
        "subtotal": _money(c["subtotal"], st, st == "modern"),
        "tax_rate": _rate(spec.tax_rate) if spec.tax_rate else "",
        "tax_amount": _money(c["tax"], st, st == "modern"),
        "freight": _money(c["freight"], st, st == "modern") if c["freight"] else "",
        "total": _total_str(c["total"], st),
        "tax_treatment": "separate" if spec.tax_rate else "none_shown",
        "payment_terms": up(spec.terms),
        "stamps_or_notes": ([spec.stamp] if spec.stamp else []) + list(spec.notes),
        "illegible_fields": [],
    }


def _date_short(s: str) -> str:
    return s


def _total_str(v: Decimal, st: str) -> str:
    if st == "ledger":
        return f"USD {q2(v):,.2f}"
    return f"${q2(v):,.2f}"


# --- templates ----------------------------------------------------------------

def _stamp(cv: canvas.Canvas, text: str, x: float, y: float, color="#c81e1e"):
    cv.saveState()
    cv.translate(x, y)
    cv.rotate(14)
    cv.setStrokeColor(HexColor(color))
    cv.setFillColor(HexColor(color))
    cv.setLineWidth(2.2)
    w = cv.stringWidth(text, "Helvetica-Bold", 20) + 24
    cv.roundRect(-w / 2, -14, w, 34, 5, stroke=1, fill=0)
    cv.setFont("Helvetica-Bold", 20)
    cv.drawCentredString(0, -4, text)
    cv.restoreState()


def _classic(cv: canvas.Canvas, spec: InvoiceSpec, t: dict):
    v = spec.vendor
    acc = HexColor(v.accent)
    cv.setFillColor(acc)
    cv.rect(40, H - 46, 36, 6, stroke=0, fill=1)
    cv.setFillColor(HexColor("#111111"))
    cv.setFont("Helvetica-Bold", 20)
    cv.drawString(40, H - 74, v.name)
    cv.setFont("Helvetica", 9)
    y = H - 90
    for ln in v.address + [f"Tax ID: {v.tax_id}", v.email]:
        cv.drawString(40, y, ln)
        y -= 12
    cv.setFont("Helvetica-Bold", 26)
    cv.setFillColor(HexColor("#9ca3af"))
    cv.drawRightString(W - 40, H - 74, spec.title)
    cv.setFillColor(HexColor("#111111"))
    meta = []
    if t["invoice_number"]:
        meta.append(("Invoice No.", t["invoice_number"]))
    meta.append(("Invoice Date", t["invoice_date_printed"]))
    if t["po_reference"]:
        meta.append(("PO Number", t["po_reference"]))
    meta.append(("Terms", t["payment_terms"]))
    if spec.delivered:
        meta.append(("Delivery", spec.delivered))
    y = H - 104
    for label, val in meta:
        cv.setFont("Helvetica", 9)
        cv.setFillColor(HexColor("#6b7280"))
        cv.drawString(372, y, label)
        cv.setFont("Helvetica-Bold", 9.5)
        cv.setFillColor(HexColor("#111111"))
        cv.drawString(460, y, val)
        y -= 14
    y = H - 190
    cv.setFont("Helvetica-Bold", 9)
    cv.drawString(40, y, "Bill to")
    cv.setFont("Helvetica", 9)
    for i, ln in enumerate(BILL_TO):
        cv.drawString(40, y - 13 * (i + 1), ln)
    # table
    top = H - 280
    cv.setFillColor(HexColor("#f3f4f6"))
    cv.rect(36, top - 6, W - 72, 20, stroke=0, fill=1)
    cv.setFillColor(HexColor("#374151"))
    cv.setFont("Helvetica-Bold", 8.5)
    cv.drawString(42, top, "Item")
    cv.drawString(118, top, "Description")
    cv.drawRightString(388, top, "Qty")
    cv.drawString(398, top, "Unit")
    cv.drawRightString(492, top, "Unit price")
    cv.drawRightString(570, top, "Amount")
    cv.setFillColor(HexColor("#111111"))
    y = top - 22
    for ln in t["lines"]:
        cv.setFont("Helvetica", 9)
        cv.drawString(42, y, ln["item_code"])
        cv.drawString(118, y, ln["description"])
        cv.drawRightString(388, y, ln["quantity"])
        cv.drawString(398, y, ln["unit"])
        cv.drawRightString(492, y, ln["unit_price"])
        cv.drawRightString(570, y, ln["amount"])
        cv.setStrokeColor(HexColor("#e5e7eb"))
        cv.line(36, y - 6, W - 36, y - 6)
        y -= 20
    y -= 14
    rows = [("Subtotal", t["subtotal"])]
    if t["tax_rate"]:
        rows.append((f"Sales tax ({t['tax_rate']})", t["tax_amount"]))
    if t["freight"]:
        rows.append(("Freight", t["freight"]))
    for label, val in rows:
        cv.setFont("Helvetica", 9.5)
        cv.drawString(400, y, label)
        cv.drawRightString(570, y, val)
        y -= 16
    cv.setStrokeColor(HexColor("#111111"))
    cv.line(396, y + 8, W - 40, y + 8)
    cv.setFont("Helvetica-Bold", 11)
    cv.drawString(400, y - 6, "Total due")
    cv.drawRightString(570, y - 6, t["total"])
    y -= 60
    cv.setFont("Helvetica", 8.5)
    cv.setFillColor(HexColor("#4b5563"))
    for n in spec.notes:
        cv.drawString(40, y, n)
        y -= 12
    cv.drawString(40, 60, f"Remit to {v.name}, {', '.join(v.address)}. Questions: {v.email}")
    if spec.stamp:
        _stamp(cv, spec.stamp, 300, H - 210)


def _modern(cv: canvas.Canvas, spec: InvoiceSpec, t: dict):
    v = spec.vendor
    acc = HexColor(v.accent)
    cv.setFillColor(acc)
    cv.rect(0, H - 96, W, 96, stroke=0, fill=1)
    cv.setFillColor(white)
    cv.setFont("Helvetica-Bold", 22)
    cv.drawString(44, H - 52, v.name)
    cv.setFont("Helvetica", 9)
    cv.drawString(44, H - 70, "   /   ".join(v.address + [v.phone]))
    cv.drawString(44, H - 83, f"EIN {v.tax_id}   {v.email}")
    cv.setFont("Helvetica", 28)
    cv.drawRightString(W - 44, H - 60, spec.title.title())
    cv.setFillColor(HexColor("#111111"))
    # meta strip: label above value
    cols = []
    if t["invoice_number"]:
        cols.append(("Invoice #", t["invoice_number"]))
    cols.append(("Issued", t["invoice_date_printed"]))
    if t["po_reference"]:
        cols.append(("Your PO", t["po_reference"]))
    cols.append(("Terms", t["payment_terms"]))
    x = 44
    for label, val in cols:
        cv.setFont("Helvetica", 8)
        cv.setFillColor(HexColor("#6b7280"))
        cv.drawString(x, H - 128, label.upper())
        cv.setFont("Helvetica-Bold", 11)
        cv.setFillColor(HexColor("#111111"))
        cv.drawString(x, H - 144, val)
        x += 128
    y = H - 184
    cv.setFont("Helvetica", 8)
    cv.setFillColor(HexColor("#6b7280"))
    cv.drawString(44, y, "BILLED TO")
    cv.setFillColor(HexColor("#111111"))
    cv.setFont("Helvetica", 9.5)
    cv.drawString(44, y - 14, ", ".join(BILL_TO))
    if spec.delivered:
        cv.setFont("Helvetica", 9.5)
        cv.drawString(44, y - 28, f"Delivered {spec.delivered}")
    top = H - 250
    cv.setFont("Helvetica-Bold", 8.5)
    cv.setFillColor(acc)
    cv.drawString(44, top, "DESCRIPTION")
    cv.drawString(300, top, "CODE")
    cv.drawRightString(420, top, "QTY")
    cv.drawRightString(496, top, "PRICE")
    cv.drawRightString(568, top, "TOTAL")
    cv.setStrokeColor(acc)
    cv.setLineWidth(1.2)
    cv.line(44, top - 6, W - 44, top - 6)
    cv.setFillColor(HexColor("#111111"))
    y = top - 24
    for ln in t["lines"]:
        cv.setFont("Helvetica", 9.5)
        cv.drawString(44, y, ln["description"])
        cv.setFont("Helvetica", 8.5)
        cv.drawString(300, y, ln["item_code"])
        cv.setFont("Helvetica", 9.5)
        q = ln["quantity"] + (f" {ln['unit']}" if ln["unit"] else "")
        cv.drawRightString(420, y, q)
        cv.drawRightString(496, y, ln["unit_price"])
        cv.drawRightString(568, y, ln["amount"])
        y -= 22
    cv.setStrokeColor(HexColor("#e5e7eb"))
    cv.setLineWidth(0.8)
    cv.line(44, y + 10, W - 44, y + 10)
    y -= 10
    rows = [("Net", t["subtotal"])]
    if t["tax_rate"]:
        rows.append((f"Tax {t['tax_rate']}", t["tax_amount"]))
    if t["freight"]:
        rows.append(("Shipping", t["freight"]))
    for label, val in rows:
        cv.setFont("Helvetica", 9.5)
        cv.setFillColor(HexColor("#4b5563"))
        cv.drawString(410, y, label)
        cv.setFillColor(HexColor("#111111"))
        cv.drawRightString(568, y, val)
        y -= 16
    cv.setFillColor(acc)
    cv.roundRect(400, y - 16, W - 444, 28, 6, stroke=0, fill=1)
    cv.setFillColor(white)
    cv.setFont("Helvetica-Bold", 11)
    cv.drawString(410, y - 6, "Amount due")
    cv.drawRightString(560, y - 6, t["total"])
    y -= 64
    cv.setFillColor(HexColor("#4b5563"))
    cv.setFont("Helvetica", 8.5)
    for n in spec.notes:
        cv.drawString(44, y, n)
        y -= 12
    cv.drawString(44, 56, f"Pay by ACH within terms. {v.name} thanks you for your order.")
    if spec.stamp:
        _stamp(cv, spec.stamp, 420, H - 200)


def _ledger(cv: canvas.Canvas, spec: InvoiceSpec, t: dict):
    v = spec.vendor
    cv.setFillColor(HexColor("#111111"))
    cv.setFont("Courier-Bold", 15)
    cv.drawString(44, H - 60, t["vendor_name"])
    cv.setFont("Courier", 9)
    y = H - 76
    for ln in v.address + [f"FEIN {v.tax_id}", v.phone]:
        cv.drawString(44, y, ln.upper() if "@" not in ln else ln)
        y -= 11
    cv.setFont("Courier-Bold", 14)
    cv.drawRightString(W - 44, H - 60, spec.title)
    cv.setFont("Courier", 9.5)
    y = H - 82
    meta = []
    if t["invoice_number"]:
        meta.append(f"INV #: {t['invoice_number']}")
    meta.append(f"DATE: {t['invoice_date_printed']}")
    if t["po_reference"]:
        meta.append(f"CUST PO: {t['po_reference']}")
    meta.append(f"TERMS: {t['payment_terms']}")
    if spec.delivered:
        meta.append(f"SHIPPED: {spec.delivered}")
    for m in meta:
        cv.drawRightString(W - 44, y, m)
        y -= 12
    cv.setFont("Courier", 9)
    cv.drawString(44, H - 160, "SOLD TO: " + " / ".join(BILL_TO).upper())
    top = H - 200
    cv.setLineWidth(0.8)
    cv.rect(40, top - 8, W - 80, 20, stroke=1, fill=0)
    cv.setFont("Courier-Bold", 9)
    cv.drawRightString(80, top, "QTY")
    cv.drawString(90, top, "UOM")
    cv.drawString(128, top, "PART NO.")
    cv.drawString(214, top, "DESCRIPTION")
    cv.drawRightString(488, top, "UNIT")
    cv.drawRightString(566, top, "EXT")
    y = top - 24
    cv.setFont("Courier", 9)
    for ln in t["lines"]:
        cv.drawRightString(80, y, ln["quantity"])
        cv.drawString(90, y, ln["unit"])
        cv.drawString(128, y, ln["item_code"])
        cv.drawString(214, y, ln["description"])
        cv.drawRightString(488, y, ln["unit_price"])
        cv.drawRightString(566, y, ln["amount"])
        y -= 16
    cv.rect(40, y + 4, W - 80, top - y - 12, stroke=1, fill=0)
    y -= 16
    rows = [("SUB-TOTAL", t["subtotal"])]
    if t["tax_rate"]:
        rows.append((f"SALES TAX {t['tax_rate']}", t["tax_amount"]))
    if t["freight"]:
        rows.append(("FREIGHT", t["freight"]))
    rows.append(("TOTAL", t["total"]))
    for label, val in rows:
        cv.setFont("Courier-Bold" if label == "TOTAL" else "Courier", 10)
        cv.drawString(380, y, label)
        cv.drawRightString(566, y, val)
        y -= 14
    y -= 30
    cv.setFont("Courier", 8.5)
    for n in spec.notes:
        cv.drawString(44, y, n)
        y -= 11
    cv.drawString(44, 50, "PLEASE REFERENCE INVOICE NUMBER WITH PAYMENT. 1.5% PER MONTH ON PAST DUE BALANCES.")
    if spec.stamp:
        _stamp(cv, spec.stamp, 300, H - 140)


TEMPLATES = {"classic": _classic, "modern": _modern, "ledger": _ledger}


def render(spec: InvoiceSpec) -> bytes:
    t = truth(spec)
    buf = io.BytesIO()
    cv = canvas.Canvas(buf, pagesize=letter)
    cv.setTitle(f"Invoice {spec.number}")
    cv.setAuthor(spec.vendor.name)
    TEMPLATES[spec.template](cv, spec, t)
    cv.showPage()
    cv.save()
    return buf.getvalue()


def to_scan(pdf_bytes: bytes, dpi: int = 140, angle: float | None = None, blur: float = 0.55, noise: float = 9.0,
            seed: int | None = None, jpeg_quality: int = 58) -> bytes:
    """Rasterise each page and rebuild an image-only PDF: no text layer at all."""
    import fitz
    import numpy as np
    from PIL import Image, ImageFilter

    rng = random.Random(seed)
    src = fitz.open(stream=pdf_bytes, filetype="pdf")
    out = fitz.open()
    for page in src:
        pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY)
        img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
        a = angle if angle is not None else rng.uniform(-0.6, 0.6)
        img = img.rotate(a, resample=Image.BICUBIC, expand=False, fillcolor=255)
        if blur:
            img = img.filter(ImageFilter.GaussianBlur(blur))
        arr = np.asarray(img).astype("float32")
        nrng = np.random.default_rng(rng.randrange(1 << 30))
        arr += nrng.normal(0, noise, arr.shape)
        arr = arr * 0.96 + 8  # slightly grey paper
        img = Image.fromarray(arr.clip(0, 255).astype("uint8"), "L")
        b = io.BytesIO()
        img.save(b, "JPEG", quality=jpeg_quality)
        p = out.new_page(width=page.rect.width, height=page.rect.height)
        p.insert_image(p.rect, stream=b.getvalue())
    data = out.tobytes(deflate=True)
    out.close()
    src.close()
    return data


# --- the demo scenarios -------------------------------------------------------

def _item(po: str, line: int, qty, price) -> Item:
    desc, code, unit = VENDOR_WORDING[(po, line)]
    return Item(description=desc, item_code=code, unit=unit, qty=Decimal(str(qty)), unit_price=Decimal(str(price)))


def demo_specs() -> dict[str, InvoiceSpec]:
    return {
        "NP-8831": InvoiceSpec(
            vendor=VENDORS["V002"], number="NP-8831", date=date(2026, 11, 10), po_number="PO-4502",
            lines=[_item("PO-4502", 1, 80, "18.57"), _item("PO-4502", 2, 60, "9.40")], template="classic",
        ),
        "BF-20452": InvoiceSpec(
            vendor=VENDORS["V001"], number="BF-20452", date=date(2026, 11, 13), po_number="PO-4471",
            lines=[_item("PO-4471", 1, 250, "4.20")], template="modern",
        ),
        "CH-10112": InvoiceSpec(
            vendor=VENDORS["V003"], number="CH-10112", date=date(2026, 11, 11), po_number="PO-4388",
            lines=[_item("PO-4388", 1, 150, "31.00")], template="ledger",
        ),
        "CH-10058-notice": InvoiceSpec(
            vendor=VENDORS["V003"], number="10058", date=date(2026, 10, 21), po_number="PO-4388",
            lines=[_item("PO-4388", 1, 150, "31.00")], template="classic", stamp="SECOND NOTICE",
            notes=["Our records show this invoice is unpaid. Please remit at your earliest convenience."],
        ),
        "TI-55870": InvoiceSpec(
            vendor=VENDORS["V004"], number="TI-55870", date=date(2026, 11, 6), po_number="",
            lines=[_item("PO-4495", 1, 60, "12.90"), _item("PO-4495", 2, 100, "3.15")], template="modern",
            delivered="5 Nov 2026",
        ),
        "OTD-90231": InvoiceSpec(
            vendor=VENDORS["V005"], number="OTD-90231", date=date(2026, 11, 2), po_number="PO-4479", terms="Net 45",
            lines=[_item("PO-4479", 1, 24, "38.50"), _item("PO-4479", 2, 6, "142.00")], template="ledger",
            subtotal_override=Decimal("1767.00"),
        ),
    }


SAMPLE_META = [
    {"id": "happy", "spec": "NP-8831", "label": "Happy path", "scan": False,
     "title": "Northgate Packaging NP-8831", "pill": "Northgate Packaging", "accent": "#0f766e",
     "rest": "bills two lines, one priced 0.38% over the PO. Inside tolerance, and fully received.",
     "line": "Two lines, one priced 0.38% over the PO. Inside tolerance, fully received.",
     "expect": "PAY", "expect_text": "Expect: approved, $2,218.69 due 10 Dec"},
    {"id": "edge1", "spec": "BF-20452", "label": "Edge 1: the third instalment", "scan": False,
     "title": "Brightline Fasteners BF-20452", "pill": "Brightline Fasteners", "accent": "#2563eb",
     "rest": "quotes the right PO at the right price. But 800 of 1,000 boxes are billed, and it claims 250.",
     "line": "Right price, right PO. But 800 of 1,000 boxes are already billed and it claims 250.",
     "expect": "HOLD", "expect_text": "Expect: held, 50 boxes over ($210.00)"},
    {"id": "edge2a", "spec": "CH-10112", "label": "Edge 2a: the second delivery", "scan": False,
     "title": "Calder Hydraulic CH-10112", "pill": "Calder Hydraulic", "accent": "#b45309",
     "rest": "sends CH-10112 for exactly the amount of CH-10058, which is already approved. A duplicate, or the second delivery?",
     "line": "Same amount as CH-10058, already approved. Is it a duplicate or the second delivery?",
     "expect": "PAY", "expect_text": "Expect: approved, it covers the 10 Nov delivery"},
    {"id": "edge2b", "spec": "CH-10058-notice", "label": "Edge 2b: the re-send", "scan": True,
     "title": "Calder Hydraulic 10058", "pill": "Calder Hydraulic", "accent": "#b45309",
     "rest": "re-sends “10058” as a scan stamped SECOND NOTICE, with the prefix dropped from the number.",
     "line": "A scanned re-send stamped SECOND NOTICE, with the number printed without its prefix.",
     "expect": "RETURN", "expect_text": "Expect: returned as a duplicate of CH-10058"},
    {"id": "edge3", "spec": "TI-55870", "label": "Edge 3: no PO number", "scan": False,
     "title": "Tessmer Industrial TI-55870", "pill": "Tessmer Industrial", "accent": "#7c3aed",
     "rest": "quotes no PO at all. Three Tessmer POs are open, and exactly one of them can absorb it.",
     "line": "No PO quoted. Three open Tessmer POs. Exactly one of them can absorb it.",
     "expect": "PAY", "expect_text": "Expect: approved against PO-4495"},
    {"id": "edge4", "spec": "OTD-90231", "label": "Edge 4: the lines do not add up", "scan": True,
     "title": "Orrin Tool & Die OTD-90231", "pill": "Orrin Tool & Die", "accent": "#374151",
     "rest": "scans an invoice whose lines add to $1,776.00 under a printed subtotal of $1,767.00.",
     "line": "A scanned invoice whose lines add to $1,776.00 under a printed subtotal of $1,767.00.",
     "expect": "RETURN", "expect_text": "Expect: returned, the totals are $9.00 apart"},
]


def build_samples(out_dir: Path = SAMPLES) -> list[dict]:
    out_dir.mkdir(parents=True, exist_ok=True)
    specs = demo_specs()
    manifest = []
    for i, m in enumerate(SAMPLE_META):
        spec = specs[m["spec"]]
        text_pdf = render(spec)
        base = m["spec"]
        text_name = f"{base}.pdf" if not m["scan"] else f"{base}-text.pdf"
        (out_dir / text_name).write_bytes(text_pdf)
        entry = {**{k: v for k, v in m.items() if k != "spec"}, "number": spec.number, "vendor": spec.vendor.name,
                 "text_file": text_name, "scan_file": None, "truth": truth(spec)}
        if m["scan"]:
            scan_name = f"{base}-scan.pdf"
            (out_dir / scan_name).write_bytes(to_scan(text_pdf, seed=100 + i))
            entry["scan_file"] = scan_name
        manifest.append(entry)
    # contrast case for Edge 4: blurred until reads may disagree on the subtotal
    blurred = to_scan(render(specs["OTD-90231"]), dpi=72, blur=1.35, noise=16, seed=7, jpeg_quality=30)
    (out_dir / "OTD-90231-blurred-scan.pdf").write_bytes(blurred)
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    return manifest


# --- composer support -----------------------------------------------------------

def compose_spec(vendor_id: str, number: str, inv_date: date, po_number: str, items: list[dict], *,
                 show_po: bool = True, template: str | None = None, tax_rate: Decimal = Decimal("8.25"),
                 freight: Decimal = Decimal("0"), stamp: str = "", note: str = "", subtotal_delta: Decimal = Decimal("0"),
                 vendor_name_override: str = "", seed: int | None = None) -> InvoiceSpec:
    rng = random.Random(seed)
    base = VENDORS.get(vendor_id) or Party(vendor_name_override or "Unknown Vendor", ["1 Main St", "Springfield"], "", "")
    vendor = Party(**{**base.__dict__})
    if vendor_name_override:
        vendor.name = vendor_name_override
    lines = []
    for it in items:
        desc, code, unit = VENDOR_WORDING.get((po_number, int(it.get("line_no", 0) or 0)),
                                              (it.get("description", "Item"), it.get("item_code", ""), it.get("unit", "EA")))
        if it.get("description"):
            desc = it["description"]
        lines.append(Item(description=desc, item_code=code, unit=unit, qty=Decimal(str(it["qty"])),
                          unit_price=Decimal(str(it["unit_price"]))))
    spec = InvoiceSpec(vendor=vendor, number=number, date=inv_date, po_number=po_number if show_po else "",
                       lines=lines, template=template or rng.choice(list(TEMPLATES)), tax_rate=tax_rate,
                       freight=freight, stamp=stamp, notes=[note] if note else [])
    if subtotal_delta:
        spec.subtotal_override = compute(spec)["subtotal"] + subtotal_delta
    return spec


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "samples"
    if cmd == "samples":
        for m in build_samples():
            print(f"{m['id']:7} {m['text_file']:28} {m['scan_file'] or '':28} {m['expect_text']}")
    else:
        print(__doc__)
