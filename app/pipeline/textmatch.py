"""Description similarity for deterministic line mapping.

"HEX BOLT M8X40 ZP (100)" must meet "M8×40 hex bolt, zinc, box of 100".
Tokens that carry digits and letters together (m8x40, 24x18x12) are the most
specific and weigh double; bare numbers weigh half.
"""
from __future__ import annotations

import re

STOP = {
    "of", "the", "and", "per", "box", "boxes", "bx", "case", "cs", "in", "inch", "ft", "feet", "x",
    "for", "with", "pcs", "pc", "ea", "each", "pack", "pk", "roll", "bundle", "set", "qty", "unit",
    "no", "item", "a", "an", "to", "w", "bag", "lot", "count", "ct",
}

SYN = {
    "zp": "zinc", "zn": "zinc", "zinc": "zinc", "galv": "galvanized",
    "assy": "assembly", "asm": "assembly", "assem": "assembly",
    "fem": "female", "f": "female",
    "l": "large", "lg": "large", "lrg": "large", "m": "medium", "med": "medium", "s": "small", "sm": "small",
    "af": "antifog", "4fl": "4flute", "4flt": "4flute",
    "clr": "clear", "blk": "black", "wht": "white", "ss": "stainless",
    "hyd": "hydraulic", "cyl": "cylinder", "svc": "service", "serv": "service", "calib": "calibration",
    "hv": "hivis", "hiviz": "hivis", "kft": "kraft", "wshr": "washer", "wash": "washer",
    "corr": "corrugated", "ctn": "carton", "stch": "stretch", "glov": "glove",
}


def tokens(s: str) -> set[str]:
    if not s:
        return set()
    t = s.lower().replace("×", "x").replace("″", "").replace("′", "")
    t = t.replace('"', " ").replace("'", " ")
    t = re.sub(r"(?<=[a-z])-(?=[a-z])", "", t)   # anti-fog -> antifog, hi-vis -> hivis
    t = re.sub(r"(?<=\d)-(?=[a-z])", "", t)      # 4-flute -> 4flute
    t = re.sub(r"(?<=\d) x (?=\d)", "x", t)       # 24 x 18 -> 24x18
    out = set()
    for w in re.findall(r"[a-z0-9]+", t):
        w = SYN.get(w, w)
        if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        w = SYN.get(w, w)
        if w in STOP:
            continue
        out.add(w)
    return out


def _weight(tok: str) -> float:
    has_d = any(c.isdigit() for c in tok)
    has_a = any(c.isalpha() for c in tok)
    if has_d and has_a:
        return 2.0
    if has_d:
        return 0.5
    return 1.0


def similarity(a: str, b: str) -> tuple[float, float]:
    """(score, ratio). score is the weighted overlap; ratio is overlap over the smaller side."""
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return 0.0, 0.0
    inter = ta & tb
    score = sum(_weight(t) for t in inter)
    small = min(sum(_weight(t) for t in ta), sum(_weight(t) for t in tb)) or 1.0
    return score, score / small


def norm_code(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


FREIGHT_WORDS = re.compile(r"\b(freight|shipping|carriage|postage|s\s*&\s*h)\b", re.IGNORECASE)
FREIGHT_PHRASE = re.compile(r"\b(delivery|handling|transport)\s+(charges?|fees?|costs?)\b|^\s*(delivery|handling)\s*$", re.IGNORECASE)


def looks_like_freight(desc: str) -> bool:
    """A freight charge, not goods: "Freight", "Shipping & handling", "Delivery charge".
    A bare mention of a delivery ("Delivery RS-9020 complete") is not freight."""
    d = desc or ""
    return bool(FREIGHT_WORDS.search(d) or FREIGHT_PHRASE.search(d))
