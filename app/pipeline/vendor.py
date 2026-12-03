"""Stage 4: match the invoice to the vendor master.

Exact normalised name, a listed alias, or tax ID. No fuzzy matching: a
look-alike vendor name is exactly what a fraudulent invoice uses.
"""
from __future__ import annotations

import re

from .types import PInvoice

SUFFIX = {"inc", "llc", "ltd", "co", "corp", "corporation", "company", "limited", "gmbh", "plc", "the", "lp", "llp"}


def norm_name(s: str) -> str:
    t = (s or "").lower().replace("&", " and ")
    t = re.sub(r"[^a-z0-9 ]", " ", t)
    toks = [w for w in t.split() if w not in SUFFIX]
    return " ".join(toks)


def norm_tax(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def match_vendor(inv: PInvoice, vendors: list[dict], confirmed: dict | None = None) -> dict:
    res = {"vendor": None, "basis": "", "ok": False, "reason": "", "printed_name": inv.vendor_name,
           "printed_tax_id": inv.vendor_tax_id}
    if confirmed:
        v = next((v for v in vendors if v["id"] == confirmed["value"]), None)
        if v:
            res.update(vendor=v, basis=f"confirmed by {confirmed.get('by') or 'a person'}")
    if res["vendor"] is None:
        name = norm_name(inv.vendor_name)
        tax = norm_tax(inv.vendor_tax_id)
        by_tax = [v for v in vendors if tax and norm_tax(v["tax_id"]) == tax]
        by_name = []
        for v in vendors:
            names = [v["name"]] + [a for a in (v.get("aliases") or "").split("|") if a.strip()]
            if name and any(norm_name(n) == name for n in names):
                by_name.append(v)
        if by_name:
            v = by_name[0]
            res.update(vendor=v, basis="name" if norm_name(v["name"]) == name else "alias")
            if tax and norm_tax(v["tax_id"]) and norm_tax(v["tax_id"]) != tax:
                res["ok"] = False
                res["reason"] = (f"Name matches {v['name']} but the printed tax ID {inv.vendor_tax_id} differs from "
                                 f"the vendor master ({v['tax_id']})")
                return res
        elif len(by_tax) == 1:
            res.update(vendor=by_tax[0], basis="tax ID")
    v = res["vendor"]
    if v is None:
        res["reason"] = (f"“{inv.vendor_name}” is not in the vendor master" if inv.vendor_name
                         else "No vendor name on the document")
        return res
    if (v.get("status") or "").lower() != "approved":
        res["reason"] = f"{v['name']} is in the vendor master with status “{v['status']}”, not approved"
        return res
    res["ok"] = True
    return res
