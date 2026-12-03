"""Local text-layer reader: the fallback when no AI credentials are configured.

It reads only PDFs with a text layer, by geometry: words are grouped into rows
and cells, labels are matched to the cell beside or below them, and the line
table is found from its header row. It produces the same InvoiceRead schema
as the model, as printed strings, so verification treats both the same way.
Runs it produces are labelled "local reader" everywhere they appear.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from ..models import InvoiceRead, LineRead
from ..money import parse_amount, parse_date, parse_qty

ROW_TOL = 2.6
CELL_GAP = 7.0


@dataclass
class Cell:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str
    words: list = field(default_factory=list)  # (x0, x1, text)

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2


@dataclass
class Row:
    y: float
    cells: list[Cell] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(c.text for c in self.cells)


def _rows(page) -> list[Row]:
    words = page.get_text("words")
    items = sorted(((w[0], w[1], w[2], w[3], w[4]) for w in words), key=lambda w: ((w[1] + w[3]) / 2, w[0]))
    rows: list[list[tuple]] = []
    for w in items:
        yc = (w[1] + w[3]) / 2
        if rows and abs(((rows[-1][0][1] + rows[-1][0][3]) / 2) - yc) <= ROW_TOL:
            rows[-1].append(w)
        else:
            rows.append([w])
    out: list[Row] = []
    for r in rows:
        r.sort(key=lambda w: w[0])
        row = Row(y=(r[0][1] + r[0][3]) / 2)
        cur = None
        for w in r:
            if cur and w[0] - cur.x1 <= CELL_GAP:
                cur.x1, cur.y1 = w[2], max(cur.y1, w[3])
                cur.text += " " + w[4]
                cur.words.append((w[0], w[2], w[4]))
            else:
                cur = Cell(w[0], w[1], w[2], w[3], w[4], [(w[0], w[2], w[4])])
                row.cells.append(cur)
        out.append(row)
    return out


def _norm_label(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip().rstrip(":").strip()).lower()


LABELS = [
    ("date", re.compile(r"(invoice\s*)?date|date\s*of\s*issue|issued?(\s*date)?|inv\.?\s*date|invoice\s*dt")),
    ("number", re.compile(r"(invoice|inv)\.?\s*(no\.?|number|num|#)|invoice\s*id|bill\s*(no\.?|#)|document\s*(no\.?|#)")),
    ("po", re.compile(r"p\.?\s?o\.?(\s*(no\.?|number|#))?|purchase\s*order(\s*(no\.?|number|#))?|your\s*(po|order(\s*(no\.?|#))?|ref(erence)?)"
                      r"|cust(omer)?\.?\s*po|order\s*(ref|no\.?|#)|buyer\s*po")),
    ("terms", re.compile(r"(payment\s*)?terms")),
    ("delivery", re.compile(r"deliver(y|ed)(\s*date)?|ship(ped)?(\s*date)?|date\s*shipped|despatch(ed)?")),
    ("due", re.compile(r"due\s*date|payment\s*due|due")),
]


def _label_kind(text: str) -> str | None:
    t = _norm_label(text)
    for kind, rx in LABELS:
        if rx.fullmatch(t):
            return kind
    return None


HDR = {
    "price": re.compile(r"(unit\s*)?(price|rate|cost)|price\s*each|each"),
    "amount": re.compile(r"amount|(line\s*)?total|ext(ension|ended|\.)?(\s*price)?|net\s*amount|value"),
    "qty": re.compile(r"qty|quantity|qty\s*shipped|units|count"),
    "uom": re.compile(r"uom|u/m|unit"),
    "code": re.compile(r"item(\s*(code|no\.?|#))?|code|sku|part(\s*(no\.?|number|#))?|product\s*code|item\s*no"),
    "desc": re.compile(r"(item\s*)?description|details|product|particulars|service|goods"),
}

TOTALS = [
    ("subtotal", re.compile(r"^(sub[\s-]?total|net(\s*(total|amount))?|total\s*(before\s*tax|net|excl\.?\s*tax)|goods\s*total)\b", re.I)),
    ("tax", re.compile(r"^(sales\s*tax|tax|vat|gst|hst|use\s*tax)\b", re.I)),
    ("freight", re.compile(r"^(freight|shipping|delivery(\s*charge)?|carriage|s\s*&\s*h|postage|handling)\b", re.I)),
    ("total", re.compile(r"^(total(\s*(due|amount|usd|payable|invoice))?|amount\s*due|balance\s*due|invoice\s*total|grand\s*total|total\s*due)\b", re.I)),
]

STAMP_WORDS = re.compile(r"\b(second notice|final notice|reminder|past due|duplicate|copy|paid|re-?sent|overdue)\b", re.I)
TITLE_WORDS = re.compile(r"^(tax\s+)?invoice(\s*/\s*bill)?$|^credit\s*(note|memo)$|^statement$|^bill$", re.I)


def _vendor_name(page) -> str:
    try:
        d = page.get_text("dict")
    except Exception:
        return ""
    h = page.rect.height
    best = None
    for b in d.get("blocks", []):
        for ln in b.get("lines", []):
            for sp in ln.get("spans", []):
                t = sp.get("text", "").strip()
                if not t or sp["bbox"][1] > h * 0.32:
                    continue
                if TITLE_WORDS.match(t) or _label_kind(t) or parse_amount(t) is not None:
                    continue
                if len(t) < 3 or "@" in t:
                    continue
                key = (round(sp.get("size", 0), 1), -sp["bbox"][1])
                if best is None or key > best[0]:
                    best = (key, t)
    return best[1] if best else ""


def _classify_header(row: Row) -> dict[int, str] | None:
    kinds: dict[int, str] = {}
    for i, c in enumerate(row.cells):
        t = _norm_label(c.text)
        for k in ("price", "amount", "qty", "desc", "code", "uom"):
            if HDR[k].fullmatch(t):
                kinds[i] = k
                break
    vals = set(kinds.values())
    if len(kinds) < 3 or not ({"qty", "amount"} & vals) or not ({"desc", "code"} & vals):
        return None
    if "price" not in vals:
        # No price column: a column headed exactly "Unit" is the unit price (and if
        # there are several unit-ish columns, the rightmost one is the price).
        uoms = [i for i, k in kinds.items() if k == "uom"]
        exact = [i for i in uoms if _norm_label(row.cells[i].text) == "unit"]
        pick = (exact or uoms)
        if pick:
            kinds[max(pick, key=lambda i: row.cells[i].x0)] = "price"
    return kinds


def _zones(row: Row, kinds: dict[int, str]) -> list[tuple[float, float, str]]:
    cols = sorted(((row.cells[i].cx, kinds[i], row.cells[i]) for i in kinds), key=lambda t: t[0])
    zones = []
    for j, (cx, k, _c) in enumerate(cols):
        lo = -1e9 if j == 0 else (cols[j - 1][0] + cx) / 2
        hi = 1e9 if j == len(cols) - 1 else (cx + cols[j + 1][0]) / 2
        zones.append((lo, hi, k))
    return zones


NUMERIC_ZONES = ("qty", "price", "amount")


def _split_cells(cells: list[Cell], zones) -> list[Cell]:
    """A text cell whose trailing word is a number sitting under a numeric column is two
    cells that were printed too close together: split the number off."""
    out: list[Cell] = []
    # columns that already have a cell of their own in this row never take a split-off number
    occupied = {_zone_of(c, zones) for c in cells} & set(NUMERIC_ZONES)
    for c in cells:
        words = list(c.words)
        tail: list[Cell] = []
        taken: set[str] = set(occupied)
        while len(words) > 1:
            x0, x1, t = words[-1]
            wc = Cell(x0, c.y0, x1, c.y1, t, [words[-1]])
            z = _zone_of(wc, zones)
            head = Cell(words[0][0], c.y0, words[-2][1], c.y1, " ".join(w[2] for w in words[:-1]), words[:-1])
            # one number per numeric column; anything further left stays with the text ("box of 50")
            if parse_amount(t) is not None and z in NUMERIC_ZONES and z not in taken and _zone_of(head, zones) not in NUMERIC_ZONES:
                tail.insert(0, wc)
                taken.add(z)
                words = words[:-1]
            else:
                break
        if tail:
            out.append(Cell(words[0][0], c.y0, words[-1][1], c.y1, " ".join(w[2] for w in words), words))
            out.extend(tail)
        else:
            out.append(c)
    return out


def _zone_of(cell: Cell, zones) -> str:
    best, best_ov = zones[0][2], -1e9
    for lo, hi, k in zones:
        ov = min(cell.x1, hi) - max(cell.x0, lo)
        if ov > best_ov:
            best, best_ov = k, ov
    return best


def read_local(doc) -> tuple[InvoiceRead | None, dict]:
    t0 = time.perf_counter()
    meta: dict = {"reader": "local", "method": "text-layer geometry parser", "model": None}
    if doc is None or len(doc) == 0:
        meta["error"] = "Empty document"
        return None, meta
    all_rows: list[tuple[int, Row]] = []
    for pi, page in enumerate(doc):
        for r in _rows(page):
            all_rows.append((pi, r))
    full_text = "\n".join(r.text for _, r in all_rows)
    if len(full_text.split()) < 10:
        meta["error"] = "No usable text layer"
        return None, meta

    fields = {"number": "", "date": "", "po": "", "terms": "", "delivery": ""}
    others: list[str] = []
    rows_only = [r for _, r in all_rows]

    # --- labelled header fields: value to the right, after a colon, or directly below
    for ri, row in enumerate(rows_only):
        for ci, cell in enumerate(row.cells):
            text = cell.text
            kind, value = None, ""
            if ":" in text:
                left, _, right = text.partition(":")
                k = _label_kind(left)
                if k and right.strip():
                    kind, value = k, right.strip()
            if not kind:
                k = _label_kind(text)
                if k:
                    kind = k
                    nxt = row.cells[ci + 1] if ci + 1 < len(row.cells) else None
                    if nxt is not None and not _label_kind(nxt.text):
                        value = nxt.text.strip()
                    else:  # stacked: value under the label
                        for below in rows_only[ri + 1: ri + 3]:
                            cand = [c for c in below.cells if abs(c.x0 - cell.x0) <= 6]
                            if cand:
                                value = cand[0].text.strip()
                                break
            if kind and value and kind in fields and not fields[kind]:
                fields[kind] = value
            if kind == "delivery" and value:
                others.append(f"Delivered {value}")

    # --- line table
    header_idx, kinds = None, None
    for ri, row in enumerate(rows_only):
        k = _classify_header(row)
        if k:
            header_idx, kinds = ri, k
            break
    lines: list[LineRead] = []
    totals: dict[str, str] = {}
    tax_rate = ""
    after_table_start = 0
    if header_idx is not None:
        zones = _zones(rows_only[header_idx], kinds)
        last_y = rows_only[header_idx].y
        ri = header_idx + 1
        while ri < len(rows_only):
            row = rows_only[ri]
            first = row.cells[0].text if row.cells else ""
            if row.y - last_y > 70:
                break
            got: dict[str, list[str]] = {}
            for c in _split_cells(row.cells, zones):
                got.setdefault(_zone_of(c, zones), []).append(c.text)
            # A totals row is a label and one amount. An item row also has a quantity and a
            # price, even when its description starts with a word like "Delivery".
            numeric = sum(parse_qty(" ".join(got.get(k, []))) is not None for k in ("qty", "price", "amount"))
            if any(rx.match(first.strip()) for _, rx in TOTALS) and numeric < 2:
                break
            qty_s = " ".join(got.get("qty", []))
            amt_s = " ".join(got.get("amount", []))
            has_numbers = parse_amount(amt_s) is not None
            if has_numbers:
                unit = " ".join(got.get("uom", []))
                m = re.match(r"^\s*([0-9][0-9.,]*)\s*([A-Za-z]+)?\s*$", qty_s)
                if m and m.group(2) and not unit:
                    qty_s, unit = m.group(1), m.group(2)
                lines.append(LineRead(
                    description=" ".join(got.get("desc", [])), item_code=" ".join(got.get("code", [])),
                    quantity=qty_s, unit=unit, unit_price=" ".join(got.get("price", [])), amount=amt_s,
                ))
                last_y = row.y
            elif lines and row.y - last_y < 14 and got.get("desc"):
                lines[-1].description = (lines[-1].description + " " + " ".join(got["desc"])).strip()
                last_y = row.y
            ri += 1
        after_table_start = ri

    # --- totals block
    total_row_idx = None
    for ri in range(after_table_start, len(rows_only)):
        row = rows_only[ri]
        if not row.cells:
            continue
        label = row.cells[0].text.strip()
        val = row.cells[-1].text.strip() if len(row.cells) > 1 else ""
        for name, rx in TOTALS:
            if rx.match(label) and parse_amount(val) is not None and name not in totals:
                if name == "total" and re.match(r"^sub", label, re.I):
                    continue
                totals[name] = val
                if name == "tax":
                    m = re.search(r"(\d+(?:\.\d+)?)\s*%", label)
                    if m:
                        tax_rate = m.group(1) + "%"
                if name == "total":
                    total_row_idx = ri
                break

    # --- notes: stamps anywhere, footer rows after the total
    notes: list[str] = []
    # A stamp is a short line that is nothing but the stamp phrase. Use the PDF's own
    # line objects so rotated stamps stay in one piece.
    for page in doc:
        for ln in page.get_text().splitlines():
            s = ln.strip()
            if s and STAMP_WORDS.fullmatch(s) and s.upper() not in notes:
                notes.append(s.upper())
    if total_row_idx is not None:
        for row in rows_only[total_row_idx + 1:]:
            t = row.text.strip()
            if t and not STAMP_WORDS.fullmatch(t) and t.upper() not in notes:
                notes.append(t)

    tax_id = ""
    m = re.search(r"\b(?:tax\s*id|f?ein|vat\s*(?:no|reg(?:istration)?)?|tin|gstin?)\b\.?\s*[:#]?\s*([0-9A-Z][0-9A-Z\-]{5,})",
                  full_text, re.I)
    if m:
        tax_id = m.group(1)
    if not fields["po"]:
        m = re.search(r"\bP\.?O\.?[-\s#:]*(\d{3,})\b", full_text)
        if m:
            fields["po"] = m.group(0).strip()
    low = full_text.lower()
    if "credit note" in low or "credit memo" in low:
        doc_type = "credit_note"
    elif "statement of account" in low or ("statement" in low and "invoice" not in low):
        doc_type = "statement"
    elif "invoice" in low or "inv #" in low:
        doc_type = "invoice"
    else:
        doc_type = "other"
    d, amb = parse_date(fields["date"])
    currency = "USD" if ("$" in full_text or "USD" in full_text) else ""
    terms = fields["terms"]
    if not terms:
        m = re.search(r"\bnet\s*\d{1,3}\b", full_text, re.I)
        terms = m.group(0) if m else ""
    included = bool(re.search(r"(incl\.?|including|includes)\s*(sales\s*)?(tax|vat|gst)", full_text, re.I))
    read = InvoiceRead(
        doc_type=doc_type,
        vendor_name=_vendor_name(doc[0]),
        vendor_tax_id=tax_id,
        invoice_number=fields["number"],
        invoice_date_printed=fields["date"],
        invoice_date_iso=d.isoformat() if d else "",
        date_is_ambiguous=amb,
        po_reference=fields["po"],
        other_references=others,
        currency=currency,
        lines=lines,
        subtotal=totals.get("subtotal", ""),
        tax_rate=tax_rate,
        tax_amount=totals.get("tax", ""),
        freight=totals.get("freight", ""),
        total=totals.get("total", ""),
        tax_treatment="included" if included else ("separate" if totals.get("tax") else "none_shown"),
        payment_terms=terms,
        stamps_or_notes=notes,
        illegible_fields=[],
    )
    meta.update({"duration_ms": round((time.perf_counter() - t0) * 1000, 1), "rows": len(rows_only),
                 "table_rows": len(lines), "raw": read.model_dump()})
    return read, meta
