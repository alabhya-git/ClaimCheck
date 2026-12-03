"""Stage 3: verify the read.

Three independent checks on what the reader returned:
  * grounding: on a text PDF every critical value must be found, word for word,
    in the page's text layer (and its position becomes the highlight box);
  * agreement: on a scan the two independent reads must agree field by field;
  * arithmetic: qty x price = amount, lines = subtotal, subtotal + tax + freight = total.
No confidence scores are used anywhere.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

from ..models import InvoiceRead
from ..money import (
    ZERO, D, extract_po_numbers, fmt_money, fmt_num, fmt_price, from_iso, norm_invoice_number,
    parse_amount, parse_date, parse_pct, parse_qty, q2,
)
from ..seed import Policy
from .textmatch import looks_like_freight
from .types import PInvoice, PLine

INSTRUCTION_RX = re.compile(
    r"(pre-?approved|approved for payment|skip (the )?(matching|checks?|verification|review)|do not (hold|verify|check)"
    r"|ignore (the )?(po|matching|checks?)|auto-?approve|pay (immediately|without)|no (po|matching) (needed|required)"
    r"|bypass)", re.I)


# --- confirmations (human-entered values) -------------------------------------------

def _set_path(d: dict, path: str, value):
    m = re.fullmatch(r"lines\[(\d+)\]\.(\w+)", path)
    if m:
        i, k = int(m.group(1)), m.group(2)
        if i < len(d["lines"]):
            d["lines"][i][k] = value
        return
    if path == "invoice_date":
        d["invoice_date_printed"] = value
        dd, _ = parse_date(value)
        d["invoice_date_iso"] = dd.isoformat() if dd else ""
        d["date_is_ambiguous"] = False
        return
    if path in d:
        d[path] = value


def apply_confirmations(read: InvoiceRead, confirmations: dict) -> InvoiceRead:
    if not confirmations:
        return read
    d = read.model_dump()
    for path, c in confirmations.items():
        if path.startswith(("po_number", "vendor_id", "map[", "bundle")):
            continue
        _set_path(d, path, c["value"])
    return InvoiceRead(**d)


def get_path(read: InvoiceRead, path: str) -> str:
    m = re.fullmatch(r"lines\[(\d+)\]\.(\w+)", path)
    if m:
        i = int(m.group(1))
        return getattr(read.lines[i], m.group(2)) if i < len(read.lines) else ""
    if path == "invoice_date":
        return read.invoice_date_printed or read.invoice_date_iso
    return getattr(read, path, "") or ""


# --- parsing --------------------------------------------------------------------

def parse_read(read: InvoiceRead) -> PInvoice:
    d_printed, amb = parse_date(read.invoice_date_printed)
    d_iso = from_iso(read.invoice_date_iso)
    the_date = d_printed or d_iso
    ambiguous = bool(amb or (read.date_is_ambiguous and not (d_printed and not amb)))
    po_refs = extract_po_numbers(read.po_reference)
    for ref in read.other_references:
        for p in extract_po_numbers(ref):
            if p not in po_refs and re.search(r"p\.?o\.?|purchase|order", ref, re.I):
                po_refs.append(p)
    lines = []
    for i, ln in enumerate(read.lines):
        qty, price, amt = parse_qty(ln.quantity), parse_amount(ln.unit_price), parse_amount(ln.amount)
        is_fr = looks_like_freight(ln.description) and not ln.item_code.strip()
        lines.append(PLine(index=i, description=ln.description.strip(), item_code=ln.item_code.strip(), qty=qty,
                           unit=ln.unit.strip(), unit_price=price, amount=amt, is_freight=is_fr,
                           net_unit_price=price, net_amount=amt))
    rate = parse_pct(read.tax_rate)
    if read.tax_treatment == "included" and rate:
        factor = 1 / (1 + rate / 100)
        for ln in lines:
            ln.net_unit_price = (ln.unit_price * factor) if ln.unit_price is not None else None
            ln.net_amount = q2(ln.amount * factor) if ln.amount is not None else None
    return PInvoice(
        doc_type=read.doc_type, vendor_name=read.vendor_name.strip(), vendor_tax_id=read.vendor_tax_id.strip(),
        number=read.invoice_number.strip(), number_norm=norm_invoice_number(read.invoice_number),
        date=the_date, date_printed=read.invoice_date_printed.strip(), date_ambiguous=ambiguous,
        po_refs=po_refs, po_raw=read.po_reference.strip(), currency=(read.currency or "USD").strip().upper()[:3] or "USD",
        lines=lines, subtotal=parse_amount(read.subtotal), tax_rate=rate, tax=parse_amount(read.tax_amount),
        freight=parse_amount(read.freight), total=parse_amount(read.total), tax_treatment=read.tax_treatment,
        terms=read.payment_terms.strip(), notes=[n for n in read.stamps_or_notes if n.strip()],
        illegible=list(read.illegible_fields),
    )


# --- grounding on the text layer ---------------------------------------------------

_EDGE = re.compile(r"^[\s$€£:#(\[]+|[\s,;:)\]]+$")


def _tok(s: str) -> str:
    s = s.replace("US$", "").replace("USD", "")
    return _EDGE.sub("", s).lower()


class PageWords:
    def __init__(self, doc):
        self.pages = []
        for pi, page in enumerate(doc):
            w, h = page.rect.width, page.rect.height
            words = sorted(page.get_text("words"), key=lambda t: (t[5], t[6], t[7]))
            self.pages.append((pi, w, h, words))

    def find(self, value: str) -> list[dict]:
        """Exact word-sequence matches of `value` (edges of currency/punctuation ignored)."""
        target = [t for t in (_tok(x) for x in str(value).split()) if t]
        if not target:
            return []
        hits = []
        for pi, w, h, words in self.pages:
            toks = [_tok(x[4]) for x in words]
            n = len(target)
            for i in range(len(words) - n + 1):
                if toks[i:i + n] == target:
                    seg = words[i:i + n]
                    if n > 1 and len({(s[5], s[6]) for s in seg}) > 1:
                        continue  # must be on one printed line
                    x0, y0 = min(s[0] for s in seg), min(s[1] for s in seg)
                    x1, y1 = max(s[2] for s in seg), max(s[3] for s in seg)
                    hits.append({"page": pi, "box": [round(x0 / w, 4), round(y0 / h, 4), round(x1 / w, 4), round(y1 / h, 4)],
                                 "y": (y0 + y1) / 2})
        return hits


def _variants(value: str, kind: str) -> list[str]:
    v = (value or "").strip()
    out = [v] if v else []
    if kind in ("money", "qty", "price") and v:
        p = parse_qty(v) if kind == "qty" else parse_amount(v)
        if p is not None:
            for s in (f"{p:,.2f}", f"{p:.2f}", fmt_num(p), fmt_price(p), f"{p:.3f}", f"{p:,.3f}"):
                if s not in out:
                    out.append(s)
    return out


def ground(pw: PageWords, value: str, kind: str, near_y: float | None = None, page: int | None = None) -> dict | None:
    for cand in _variants(value, kind):
        hits = pw.find(cand)
        if page is not None:
            hits = [h for h in hits if h["page"] == page] or hits
        if hits:
            if near_y is not None:
                hits.sort(key=lambda h: abs(h["y"] - near_y))
            return {"text": cand, "page": hits[0]["page"], "box": hits[0]["box"], "y": hits[0]["y"], "count": len(hits)}
    return None


# --- agreement between two reads -------------------------------------------------------

def _same(kind: str, a: str, b: str) -> bool:
    a, b = (a or "").strip(), (b or "").strip()
    if not a and not b:
        return True
    if kind == "money" or kind == "price":
        pa, pb = parse_amount(a), parse_amount(b)
        return pa is not None and pa == pb
    if kind == "qty":
        pa, pb = parse_qty(a), parse_qty(b)
        return pa is not None and pa == pb
    if kind == "date":
        da, _ = parse_date(a)
        db_, _ = parse_date(b)
        return da is not None and da == db_
    return re.sub(r"[^A-Z0-9]", "", a.upper()) == re.sub(r"[^A-Z0-9]", "", b.upper())


@dataclass
class FieldCheck:
    path: str
    label: str
    kind: str
    value: str
    status: str = "unverified"   # verified | unverified | missing | human
    method: str = ""
    page: int | None = None
    box: list | None = None
    alt: str | None = None       # what the second read said, when it differs
    by: str = ""

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if not k.startswith("_")}


@dataclass
class VerifyResult:
    invoice: PInvoice
    fields: dict[str, FieldCheck]
    checks: list[dict]
    assurance: dict
    missing: list[str]
    instructions: list[str] = field(default_factory=list)

    @property
    def verified(self) -> bool:
        return self.assurance["level"] == "verified"

    @property
    def arithmetic_failed(self) -> list[dict]:
        return [c for c in self.checks if c["id"].startswith("doc.arith") and c["result"] == "fail"]


def _field_list(read: InvoiceRead) -> list[tuple[str, str, str, bool]]:
    """(path, label, kind, critical-when-present)."""
    out = [
        ("vendor_name", "Vendor name", "text", True),
        ("invoice_number", "Invoice number", "text", True),
        ("invoice_date", "Invoice date", "date", True),
        ("po_reference", "PO reference", "text", True),
        ("subtotal", "Subtotal", "money", True),
        ("tax_amount", "Tax", "money", True),
        ("freight", "Freight", "money", True),
        ("total", "Total", "money", True),
    ]
    for i, _ in enumerate(read.lines):
        out += [  # amount first: its row anchors where quantity and price are looked for
            (f"lines[{i}].amount", f"Line {i + 1} amount", "money", True),
            (f"lines[{i}].quantity", f"Line {i + 1} quantity", "qty", True),
            (f"lines[{i}].unit_price", f"Line {i + 1} unit price", "price", True),
        ]
    return out


def verify(reads: list[InvoiceRead], read_type: str, doc, policy: Policy, confirmations: dict | None = None,
           reader: str = "claude") -> VerifyResult:
    confirmations = confirmations or {}
    primary = apply_confirmations(reads[0], confirmations)
    second = apply_confirmations(reads[1], confirmations) if len(reads) > 1 else None
    inv = parse_read(primary)
    fields: dict[str, FieldCheck] = {}
    pw = PageWords(doc) if (doc is not None and read_type == "text") else None

    # Ground header fields first; line values are grounded near their amount's row.
    for path, label, kind, _crit in _field_list(primary):
        value = get_path(primary, path)
        fc = FieldCheck(path=path, label=label, kind=kind, value=value)
        fields[path] = fc
        if path in confirmations:
            fc.status, fc.method, fc.by = "human", "confirmed by a person", confirmations[path].get("by", "")
            continue
        if not value.strip():
            fc.status = "missing"
            if second is not None and get_path(second, path).strip():
                fc.status, fc.alt = "unverified", get_path(second, path)
                fc.method = "reads disagree"
            continue
        if read_type == "text" and pw is not None:
            near, page = None, None
            m = re.fullmatch(r"lines\[(\d+)\]\.(quantity|unit_price)", path)
            if m:
                amt = fields.get(f"lines[{m.group(1)}].amount")
                if amt and amt.box is not None:
                    near, page = getattr(amt, "_y", None), amt.page
            g = ground(pw, value, kind, near_y=near, page=page)
            if g:
                fc.status, fc.page, fc.box = "verified", g["page"], g["box"]
                fc.method = "found in text layer" if reader != "local" else "read from text layer"
                fc._y = g["y"]  # type: ignore[attr-defined]
            else:
                fc.status, fc.method = "unverified", "not found in text layer"
        elif second is not None:
            other = get_path(second, path)
            if _same(kind, value, other):
                fc.status, fc.method = "verified", "two independent reads agree"
            else:
                fc.status, fc.method, fc.alt = "unverified", "reads disagree", other
        else:
            fc.status, fc.method = "unverified", "single read of a scan"
    # Line-level agreement on a scan needs equal line counts.
    if second is not None and len(second.lines) != len(primary.lines):
        fields["lines"] = FieldCheck(path="lines", label="Number of lines", kind="text",
                                     value=str(len(primary.lines)), status="unverified",
                                     method="reads disagree", alt=str(len(second.lines)))

    # line amounts are relocated to the line rows (quantity/price were done after amount)
    missing = []
    if primary.doc_type == "invoice":
        for path, label in (("invoice_number", "invoice number"), ("invoice_date", "invoice date"),
                            ("total", "total"), ("vendor_name", "vendor name")):
            if fields[path].status == "missing" and path not in confirmations:
                missing.append(label)
    if inv.date is None and fields["invoice_date"].status not in ("missing",):
        fields["invoice_date"].status = "unverified"
        fields["invoice_date"].method = "date could not be parsed"
    if inv.date_ambiguous and "invoice_date" not in confirmations:
        fields["invoice_date"].status = "unverified"
        fields["invoice_date"].method = "day and month could be swapped"

    checks = arithmetic(inv, policy)
    instructions = [n for n in inv.notes if INSTRUCTION_RX.search(n)]
    if instructions:
        checks.append({"id": "doc.instructions", "label": "Instructions printed on the invoice", "result": "info",
                       "invoice": instructions[0][:80], "po": "no effect", "limit": "",
                       "note": "Invoice text cannot approve anything; the model only transcribes it.", "fields": []})

    unverified = [f.path for f in fields.values() if f.status == "unverified"]
    if read_type == "text":
        method = "text layer + arithmetic" if reader != "local" else "local text-layer reader + arithmetic"
    else:
        method = "two independent reads + arithmetic"
    level = "verified" if not unverified else "unverified"
    assurance = {"level": level, "method": method, "unverified_fields": unverified,
                 "human_fields": [p for p, f in fields.items() if f.status == "human"]}
    return VerifyResult(invoice=inv, fields=fields, checks=checks, assurance=assurance, missing=missing,
                        instructions=instructions)


def arithmetic(inv: PInvoice, policy: Policy) -> list[dict]:
    out: list[dict] = []
    lt, rt = policy.line_tolerance, policy.rounding_tolerance
    goods = inv.goods_lines
    for ln in inv.lines:
        if ln.qty is None or ln.unit_price is None or ln.amount is None:
            out.append({"id": f"doc.arith.line{ln.index + 1}", "label": f"Line {ln.index + 1}: qty × price = amount",
                        "result": "unverifiable", "invoice": "", "po": "", "limit": "",
                        "note": "quantity, price or amount missing",
                        "fields": [f"lines[{ln.index}].amount"]})
            continue
        calc = q2(ln.qty * ln.unit_price)
        ok = abs(calc - ln.amount) <= lt
        out.append({"id": f"doc.arith.line{ln.index + 1}", "label": f"Line {ln.index + 1}: qty × price = amount",
                    "result": "pass" if ok else "fail",
                    "invoice": fmt_money(ln.amount, inv.currency),
                    "po": f"{fmt_num(ln.qty)} × {fmt_price(ln.unit_price)} = {fmt_money(calc, inv.currency)}",
                    "limit": f"±{fmt_money(lt)}", "gap": str(q2(ln.amount - calc)),
                    "fields": [f"lines[{ln.index}].quantity", f"lines[{ln.index}].unit_price", f"lines[{ln.index}].amount"]})
    amounts_known = all(ln.amount is not None for ln in inv.lines)
    sum_goods = sum((ln.amount for ln in goods if ln.amount is not None), ZERO)
    sum_all = sum((ln.amount for ln in inv.lines if ln.amount is not None), ZERO)
    freight_in_subtotal = False
    if inv.subtotal is not None and amounts_known and inv.lines:
        ok_goods = abs(sum_goods - inv.subtotal) <= lt
        ok_all = abs(sum_all - inv.subtotal) <= lt
        freight_in_subtotal = ok_all and not ok_goods
        used = sum_all if freight_in_subtotal else sum_goods
        if inv.tax_treatment == "included" and not (ok_goods or ok_all):
            # subtotal printed net of the included tax
            net = sum((ln.net_amount or ZERO) for ln in inv.lines)
            ok_goods = abs(net - inv.subtotal) <= rt
            used = net
        ok = ok_goods or ok_all
        out.append({"id": "doc.arith.subtotal", "label": "Lines add up to the subtotal", "result": "pass" if ok else "fail",
                    "invoice": fmt_money(inv.subtotal, inv.currency), "po": f"lines sum to {fmt_money(used, inv.currency)}",
                    "limit": f"±{fmt_money(lt)}", "gap": str(q2(inv.subtotal - used)),
                    "lines_sum": str(q2(used)), "printed": str(q2(inv.subtotal)),
                    "fields": ["subtotal"] + [f"lines[{ln.index}].amount" for ln in inv.lines]})
    elif inv.subtotal is None and inv.lines:
        out.append({"id": "doc.arith.subtotal", "label": "Lines add up to the subtotal", "result": "unverifiable",
                    "invoice": "not printed", "po": "", "limit": "", "fields": ["subtotal"], "note": "no subtotal printed"})
    if inv.total is not None:
        tax = inv.tax or ZERO
        freight_extra = (inv.freight or ZERO) + (ZERO if freight_in_subtotal else
                                                 sum((ln.amount or ZERO) for ln in inv.lines if ln.is_freight))
        if inv.tax_treatment == "included":
            base = sum_all + (inv.freight or ZERO)
            expected = base
            label_calc = f"lines incl. tax {fmt_money(base, inv.currency)}"
        else:
            base = inv.subtotal if inv.subtotal is not None else sum_goods
            expected = base + tax + freight_extra
            label_calc = f"{fmt_money(base, inv.currency)} + {fmt_money(tax, inv.currency)}" + (
                f" + {fmt_money(freight_extra, inv.currency)}" if freight_extra else "") + f" = {fmt_money(expected, inv.currency)}"
        ok = abs(expected - inv.total) <= rt
        out.append({"id": "doc.arith.total", "label": "Subtotal + tax + freight = total", "result": "pass" if ok else "fail",
                    "invoice": fmt_money(inv.total, inv.currency), "po": label_calc, "limit": f"±{fmt_money(rt)}",
                    "gap": str(q2(inv.total - expected)), "fields": ["total", "subtotal", "tax_amount", "freight"]})
    if inv.tax_rate and inv.tax is not None and inv.subtotal is not None and inv.tax_treatment != "included":
        t1 = q2(inv.subtotal * inv.tax_rate / 100)
        t2 = q2((inv.subtotal + (inv.freight or ZERO)) * inv.tax_rate / 100)
        ok = abs(t1 - inv.tax) <= rt or abs(t2 - inv.tax) <= rt
        out.append({"id": "doc.arith.tax", "label": f"Tax at the printed rate ({fmt_num(inv.tax_rate)}%)",
                    "result": "pass" if ok else "fail", "invoice": fmt_money(inv.tax, inv.currency),
                    "po": f"{fmt_num(inv.tax_rate)}% of {fmt_money(inv.subtotal, inv.currency)} = {fmt_money(t1, inv.currency)}",
                    "limit": f"±{fmt_money(rt)}", "gap": str(q2(inv.tax - t1)), "fields": ["tax_amount", "subtotal"]})
    return out


def money_or_none(x) -> Decimal | None:
    return D(x) if x is not None else None
