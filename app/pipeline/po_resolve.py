"""Stage 5: find the PO.

An explicit PO number wins. With none, the vendor's open POs are candidates and
a candidate fits when every invoice line maps to one of its lines, at a price
inside tolerance, with enough received and unbilled balance. Exactly one fit is
accepted and badged "inferred"; none or several is a hold. Posting to the wrong
PO would corrupt the ledger for every later invoice, so the process never guesses.
"""
from __future__ import annotations

from ..seed import Policy
from .ledger import availability
from .line_map import map_lines_code
from .types import PInvoice, POInfo


def resolve(inv: PInvoice, vendor: dict | None, book: dict[str, POInfo], policy: Policy,
            confirmed_po: dict | None = None, person_maps: dict[int, int] | None = None) -> dict:
    res: dict = {"po_number": None, "basis": None, "reason": "", "quoted": list(inv.po_refs), "candidates": []}
    if confirmed_po and confirmed_po.get("value") in book:
        res.update(po_number=confirmed_po["value"], basis="person",
                   reason=f"chosen by {confirmed_po.get('by') or 'a person'}")
        return res
    if inv.po_refs:
        found = [p for p in inv.po_refs if p in book]
        if found:
            res.update(po_number=found[0], basis="explicit", reason=f"quoted on the invoice as “{inv.po_raw or found[0]}”")
            return res
        res["reason"] = f"{', '.join(inv.po_refs)} quoted on the invoice is not in the PO book"
    vendor_id = vendor["id"] if vendor else None
    cands = [po for po in book.values() if vendor_id and po.vendor_id == vendor_id and po.status == "open"]
    fits = []
    for po in sorted(cands, key=lambda p: p.po_number):
        maps = map_lines_code(inv, po, policy, person_maps)
        reasons = availability(inv, po, maps, policy)
        mapped = [f"“{inv.lines[i].description[:28]}” → line {m.po_line_no}" for i, m in maps.items() if m.po_line_no]
        entry = {"po": po.po_number, "fits": not reasons, "reasons": reasons, "mapped": mapped,
                 "order_date": po.order_date, "lines": len(po.lines)}
        res["candidates"].append(entry)
        if not reasons:
            fits.append(po.po_number)
    if inv.po_refs:  # quoted but unknown: show candidates, still hold
        return res
    if not vendor_id:
        res["reason"] = "no PO quoted and the vendor is unknown, so there are no candidate POs"
        return res
    if len(fits) == 1:
        res.update(po_number=fits[0], basis="inferred",
                   reason=f"no PO quoted; {fits[0]} is the only one of {len(cands)} open POs that can absorb it")
    elif not fits:
        res["reason"] = f"no PO quoted and none of the vendor's {len(cands)} open POs can absorb it"
    else:
        res["reason"] = f"no PO quoted and {len(fits)} open POs fit ({', '.join(fits)}); the process does not guess"
        res["ambiguous"] = fits
    return res
