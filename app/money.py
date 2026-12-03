"""Numbers, money, dates and invoice-number normalisation.

The reader returns every value as the string printed on the page. All parsing
happens here, in one tested place, so formats such as "1.234,56", "(12.00)" or
"USD 1,050.00" are handled the same way everywhere.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CENT = Decimal("0.01")
ZERO = Decimal("0")

_CURRENCY_TOKENS = re.compile(
    r"(USD|US\$|EUR|GBP|INR|CAD|AUD|Rs\.?|[$€£¥₹])", re.IGNORECASE
)


def D(x) -> Decimal:
    if x is None:
        return ZERO
    if isinstance(x, Decimal):
        return x
    if isinstance(x, float):
        return Decimal(repr(x))
    return Decimal(str(x))


def q2(x) -> Decimal:
    return D(x).quantize(CENT, rounding=ROUND_HALF_UP)


def parse_amount(s) -> Decimal | None:
    """Parse a printed money or number string. Returns None when it is not a number."""
    if s is None:
        return None
    if isinstance(s, (int, Decimal)):
        return D(s)
    t = str(s).strip()
    if not t:
        return None
    neg = False
    if t.startswith("(") and t.endswith(")"):
        neg, t = True, t[1:-1]
    t = _CURRENCY_TOKENS.sub("", t).strip()
    if t.upper().endswith("CR"):
        neg, t = True, t[:-2].strip()
    if t.endswith("-"):
        neg, t = True, t[:-1].strip()
    if t.startswith("-") or t.startswith("−"):
        neg, t = True, t[1:].strip()
    if t.startswith("+"):
        t = t[1:].strip()
    # thousands separators that are never decimal points
    t = t.replace(" ", " ").replace("'", "").replace("’", "")
    t = re.sub(r"(?<=\d) (?=\d{3}\b)", "", t)
    if not re.fullmatch(r"[0-9.,]+", t or "x"):
        return None
    if "," in t and "." in t:
        if t.rfind(",") > t.rfind("."):  # 1.234,56
            t = t.replace(".", "").replace(",", ".")
        else:  # 1,234.56
            t = t.replace(",", "")
    elif "," in t:
        if re.fullmatch(r"\d{1,3}(,\d{3})+", t):
            t = t.replace(",", "")  # 1,050
        elif re.fullmatch(r"\d+,\d{1,2}", t):
            t = t.replace(",", ".")  # 12,50
        else:
            t = t.replace(",", "")
    elif t.count(".") > 1:
        if re.fullmatch(r"\d{1,3}(\.\d{3})+", t):
            t = t.replace(".", "")  # 1.234.567
        else:
            return None
    try:
        v = Decimal(t)
    except InvalidOperation:
        return None
    return -v if neg else v


_QTY_UNIT = re.compile(r"^\s*([-+(]?[0-9][0-9.,\s']*\)?)\s*([A-Za-z\"'/ ]*)$")


def parse_qty(s) -> Decimal | None:
    if s is None:
        return None
    t = str(s).strip()
    if not t:
        return None
    m = _QTY_UNIT.match(t)
    if m:
        return parse_amount(m.group(1))
    return parse_amount(t)


def parse_pct(s) -> Decimal | None:
    if s is None:
        return None
    t = str(s).strip().replace("%", "").strip()
    if not t:
        return None
    v = parse_amount(t)
    if v is None:
        return None
    # "0.0825" written as a fraction
    if v < 1 and "%" not in str(s) and v > 0:
        v = v * 100
    return v


def fmt_money(x, currency: str = "USD", cents: bool = True) -> str:
    if x is None or x == "":
        return "—"
    v = D(x)
    sym = {"USD": "$", "EUR": "€", "GBP": "£", "INR": "₹"}.get((currency or "USD").upper(), "$")
    s = f"{abs(q2(v)):,.2f}" if cents else f"{abs(v):,.0f}"
    return f"-{sym}{s}" if v < 0 else f"{sym}{s}"


def fmt_num(x) -> str:
    """Plain number with thousands separators and no trailing zeros: 1,000 / 4.2 / 18.57."""
    if x is None or x == "":
        return "—"
    v = D(x)
    if v == v.to_integral():
        return f"{int(v):,}"
    s = f"{v.normalize():f}"
    whole, _, frac = s.partition(".")
    return f"{int(whole):,}.{frac}" if whole not in ("", "-") else s


def sentence(s: str | None) -> str:
    """First letter upper-case, the rest untouched (str.capitalize() would lower 'PO-4495')."""
    s = (s or "").strip()
    return s[:1].upper() + s[1:]


def plural(n, word: str, many: str | None = None) -> str:
    """'1 invoice', '3 invoices', '2 boxes'."""
    try:
        one = D(n) == 1
    except Exception:
        one = False
    if one:
        return f"{fmt_num(n)} {word}"
    if many is None:
        many = word + ("es" if word.endswith(("s", "x", "ch", "sh")) else "s")
    return f"{fmt_num(n)} {many}"


def fmt_price(x) -> str:
    """Unit prices keep at least two decimals: 4.20, 18.57, 4.284."""
    if x is None or x == "":
        return "—"
    v = D(x).normalize()
    s = f"{v:f}"
    if "." not in s:
        return f"{int(v):,}.00"
    whole, frac = s.split(".")
    if len(frac) < 2:
        frac = frac.ljust(2, "0")
    return f"{int(whole):,}.{frac}"


def fmt_pct(x, places: int = 2) -> str:
    if x is None:
        return "—"
    return f"{D(x):.{places}f}%"


# --- dates ------------------------------------------------------------------

_MONTHS = {
    m: i + 1
    for i, names in enumerate(
        [
            ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"),
            ("may",), ("jun", "june"), ("jul", "july"), ("aug", "august"),
            ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"), ("dec", "december"),
        ]
    )
    for m in names
}


def parse_date(s) -> tuple[date | None, bool]:
    """Returns (date, ambiguous). Ambiguous means day and month could be swapped."""
    if not s:
        return None, False
    t = str(s).strip().replace(",", " ").replace(".", " ").strip()
    t = re.sub(r"\s+", " ", t)
    # ISO 2026-11-13 / 2026/11/13
    m = re.fullmatch(r"(\d{4})[-/ ](\d{1,2})[-/ ](\d{1,2})", t)
    if m:
        try:
            return date(int(m[1]), int(m[2]), int(m[3])), False
        except ValueError:
            return None, False
    # 13 Nov 2026 / 13-Nov-2026 / 13th November 2026
    m = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?[ -]([A-Za-z]{3,9})[ -](\d{2,4})", t)
    if m and m[2].lower() in _MONTHS:
        y = int(m[3]) + (2000 if len(m[3]) == 2 else 0)
        try:
            return date(y, _MONTHS[m[2].lower()], int(m[1])), False
        except ValueError:
            return None, False
    # Nov 13 2026 / November 13th 2026
    m = re.fullmatch(r"([A-Za-z]{3,9})[ -](\d{1,2})(?:st|nd|rd|th)?[ -](\d{2,4})", t)
    if m and m[1].lower() in _MONTHS:
        y = int(m[3]) + (2000 if len(m[3]) == 2 else 0)
        try:
            return date(y, _MONTHS[m[1].lower()], int(m[2])), False
        except ValueError:
            return None, False
    # 13/11/2026 or 11/13/2026
    m = re.fullmatch(r"(\d{1,2})[/ -](\d{1,2})[/ -](\d{2,4})", t)
    if m:
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        y += 2000 if y < 100 else 0
        if a > 12 and b <= 12:
            return _safe_date(y, b, a), False
        if b > 12 and a <= 12:
            return _safe_date(y, a, b), False
        if a == b:
            return _safe_date(y, a, b), False
        # both <= 12: default to US month/day but flag it
        return _safe_date(y, a, b), True
    return None, False


def _safe_date(y, mo, d):
    try:
        return date(y, mo, d)
    except ValueError:
        return None


def iso(d: date | None) -> str | None:
    return d.isoformat() if d else None


def from_iso(s: str | None) -> date | None:
    if not s:
        return None
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def fmt_date(d) -> str:
    if isinstance(d, str):
        d = from_iso(d)
    if not d:
        return "—"
    return f"{d.day} {d.strftime('%b')} {d.year}"


def add_days(d: date, n: int) -> date:
    return d + timedelta(days=int(n))


# --- invoice numbers ------------------------------------------------------------

def norm_invoice_number(s: str | None) -> str:
    """Upper-case, punctuation removed, leading zeros of each digit run stripped."""
    if not s:
        return ""
    t = re.sub(r"[^A-Z0-9]", "", str(s).upper())
    t = re.sub(r"(?<![0-9])0+(?=[0-9])", "", t)
    return t


def digit_core(s: str | None) -> str:
    if not s:
        return ""
    d = re.sub(r"\D", "", str(s))
    return d.lstrip("0") or ("0" if d else "")


def levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


_PO_RE = re.compile(r"(?:\bP\.?\s?O\.?|purchase\s+order|order)\s*(?:no\.?|number|num|#|ref\.?)?\s*[:#\-]?\s*([A-Z]{0,4}[-\s]?\d{3,})", re.IGNORECASE)


def extract_po_numbers(*texts: str) -> list[str]:
    """Find PO references like 'PO-4471', 'P.O. 4471', 'Purchase order: 4471'. Normalised to 'PO-4471'."""
    out: list[str] = []
    for t in texts:
        if not t:
            continue
        s = str(t)
        cands = [m.group(1) for m in _PO_RE.finditer(s)]
        if not cands and re.fullmatch(r"\s*[A-Z]{0,3}-?\d{3,}\s*", s, re.IGNORECASE):
            cands = [s]
        for c in cands:
            digits = re.sub(r"\D", "", c)
            if len(digits) >= 3:
                po = f"PO-{digits}"
                if po not in out:
                    out.append(po)
    return out
