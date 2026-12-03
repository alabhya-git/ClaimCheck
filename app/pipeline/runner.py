"""Runs the eleven stages and records every one of them.

Each stage writes an event row when it starts and when it ends; the live run
view and the history view read the same rows. The commit re-reads the ledger
under a lock and, if another run changed a balance this decision depended on,
recomputes the decision before writing anything.
"""
from __future__ import annotations

import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import and_, select

from .. import config, db
from ..models import InvoiceRead
from ..money import ZERO, fmt_money, fmt_num, plural, q2, sentence
from ..seed import load_policy
from . import ai, book, decide as decide_mod, duplicates, explain as explain_mod, intake, ledger, line_map, po_resolve, verify, vendor as vendor_mod
from .read import read_document

STAGES = [
    ("intake", "Intake", "code"),
    ("read", "Read", "ai"),
    ("verify", "Verify read", "code"),
    ("vendor", "Vendor", "code"),
    ("resolve_po", "Resolve PO", "code"),
    ("map_lines", "Map lines", "code + ai"),
    ("ledger", "Ledger", "code"),
    ("duplicates", "Duplicates", "code"),
    ("decide", "Decide", "code"),
    ("explain", "Explain", "ai"),
    ("commit", "Commit", "code"),
]
STAGE_INDEX = {s[0]: i for i, s in enumerate(STAGES)}
LIVE = ("approved", "paid", "on_hold", "released")

_executor = ThreadPoolExecutor(max_workers=config.WORKERS, thread_name_prefix="run")


# --- event recording ------------------------------------------------------------------

class Recorder:
    def __init__(self, run_id: str):
        self.run_id = run_id
        self.seq = 0
        self._starts: dict[str, float] = {}
        with db.connect() as conn:
            last = conn.execute(select(db.run_events.c.seq).where(db.run_events.c.run_id == run_id)
                                .order_by(db.run_events.c.seq.desc()).limit(1)).scalar()
        self.seq = int(last or 0)

    def _write(self, stage: str, phase: str, status: str, summary: str = "", detail: dict | None = None,
               duration_ms: float | None = None):
        self.seq += 1
        with db.tx() as conn:
            conn.execute(db.run_events.insert().values(
                run_id=self.run_id, seq=self.seq, stage=stage, phase=phase, status=status, at=db.now(),
                duration_ms=duration_ms, summary=summary, detail=db.dumps(detail or {}),
            ))

    def start(self, stage: str, summary: str = ""):
        self._starts[stage] = time.perf_counter()
        self._write(stage, "start", "running", summary)

    def end(self, stage: str, status: str, summary: str, detail: dict | None = None):
        t0 = self._starts.pop(stage, None)
        ms = round((time.perf_counter() - t0) * 1000, 2) if t0 else 0.0
        self._write(stage, "end", status, summary, detail, ms)

    def skip(self, stage: str, summary: str, detail: dict | None = None):
        self._write(stage, "end", "skip", summary, detail, 0.0)


# --- run creation -------------------------------------------------------------------------

def new_run_id() -> str:
    return uuid.uuid4().hex[:12]


def store_file(data: bytes, page_count: int | None = None) -> str:
    sha = intake.sha256(data)
    with db.tx() as conn:
        if not conn.execute(select(db.files.c.sha256).where(db.files.c.sha256 == sha)).first():
            conn.execute(db.files.insert().values(sha256=sha, content=data, size=len(data), page_count=page_count,
                                                  created_at=db.now()))
    return sha


def create_run(data: bytes, file_name: str, source: str, sample_id: str | None = None, client: str | None = None,
               parent_run_id: str | None = None) -> str:
    sha = store_file(data)
    rid = new_run_id()
    try:
        pages = len(intake.open_pdf(data))
    except intake.IntakeError:
        pages = None
    with db.tx() as conn:
        conn.execute(db.runs.insert().values(
            id=rid, created_at=db.now(), source=source, sample_id=sample_id, file_name=file_name[:255],
            file_sha256=sha, status="queued", data_epoch=db.current_epoch(conn), reader=config.reader_mode(),
            parent_run_id=parent_run_id, client=client, page_count=min(pages, config.MAX_PAGES) if pages else None,
        ))
    return rid


def create_reeval(parent_id: str, source: str = "reevaluate") -> str:
    with db.tx() as conn:
        p = conn.execute(select(db.runs).where(db.runs.c.id == parent_id)).mappings().first()
        if not p:
            raise ValueError("run not found")
        rid = new_run_id()
        conn.execute(db.runs.insert().values(
            id=rid, created_at=db.now(), source=source, sample_id=p["sample_id"], file_name=p["file_name"],
            file_sha256=p["file_sha256"], status="queued", data_epoch=db.current_epoch(conn), reader=p["reader"],
            parent_run_id=parent_id, read_type=p["read_type"], page_count=p["page_count"], invoice_id=p["invoice_id"],
        ))
    return rid


def submit(run_id: str) -> None:
    _executor.submit(execute, run_id)


def run_sync(run_id: str) -> None:
    execute(run_id)


# --- the pipeline ------------------------------------------------------------------------

@dataclass
class Ctx:
    run_id: str
    epoch: int
    source: str
    file_sha: str
    parent: dict | None = None
    reeval_invoice_id: int | None = None
    confirmations: dict = field(default_factory=dict)
    cost: float = 0.0


def _update_run(run_id: str, **values):
    with db.tx() as conn:
        conn.execute(db.runs.update().where(db.runs.c.id == run_id).values(**values))


def _load_file(sha: str) -> bytes:
    with db.connect() as conn:
        return conn.execute(select(db.files.c.content).where(db.files.c.sha256 == sha)).scalar_one()


def _registry(conn, epoch: int, vendor_id: str | None, exclude: set[int]) -> list[dict]:
    if not vendor_id:
        return []
    inv = db.invoices
    rows = conn.execute(select(inv).where(and_(inv.c.epoch == epoch, inv.c.vendor_id == vendor_id,
                                               inv.c.status.in_(LIVE)))).mappings().all()
    out = []
    keep = [r for r in rows if r["id"] not in exclude]
    lines: dict[int, list] = {}
    if keep:
        cl = db.claims
        for c in conn.execute(select(cl).where(and_(cl.c.invoice_id.in_([r["id"] for r in keep]),
                                                    cl.c.status.in_(["posted", "pending"])))).mappings():
            lines.setdefault(c["invoice_id"], []).append({"po": c["po_number"], "line_no": c["line_no"],
                                                          "qty": Decimal(str(c["qty"])).normalize(),
                                                          "unit_price": Decimal(str(c["unit_price"])).normalize()})
    for r in keep:
        d = dict(r)
        d["total"] = Decimal(str(r["total"])).quantize(Decimal("0.01")) if r["total"] is not None else None
        d["lines"] = sorted(lines.get(r["id"], []), key=lambda x: (x["po"], x["line_no"]))
        out.append(d)
    return out


def _claim_lines(led) -> list[dict]:
    if not led:
        return []
    return [{"po": c.po_number, "line_no": c.line_no, "qty": Decimal(str(c.qty)).normalize(),
             "unit_price": Decimal(str(c.unit_price)).normalize()} for c in led["claims"]]


def _correction_diff(conn, old: dict, inv) -> list[dict]:
    """What a corrected invoice changes against the held one it replaces."""
    from ..money import fmt_date as fd, fmt_money as fm
    out = []
    if old.get("invoice_date") != (inv.date.isoformat() if inv.date else None):
        out.append({"field": "invoice date", "before": fd(old.get("invoice_date")), "after": fd(inv.date), "terms": True})
    ol = conn.execute(select(db.invoice_lines).where(db.invoice_lines.c.invoice_id == old["id"])
                      .order_by(db.invoice_lines.c.line_index)).mappings().all()
    for i, ln in enumerate(inv.lines):
        prev = ol[i] if i < len(ol) else None
        if prev is None:
            out.append({"field": f"line {i + 1}", "before": "—", "after": f"{fmt_num(ln.qty)} × {ln.unit_price}"})
            continue
        if prev["qty"] is not None and ln.qty is not None and Decimal(str(prev["qty"])) != ln.qty:
            out.append({"field": f"line {i + 1} quantity", "before": fmt_num(Decimal(str(prev["qty"]))), "after": fmt_num(ln.qty)})
        if prev["unit_price"] is not None and ln.unit_price is not None and Decimal(str(prev["unit_price"])) != ln.unit_price:
            out.append({"field": f"line {i + 1} unit price", "before": str(Decimal(str(prev["unit_price"])).normalize()),
                        "after": str(ln.unit_price.normalize())})
    if old.get("total") is not None and inv.total is not None and Decimal(str(old["total"])) != inv.total:
        out.append({"field": "total", "before": fm(Decimal(str(old["total"]))), "after": fm(inv.total)})
    if (old.get("po_number") or "") and old.get("po_number") != (inv.po_refs[0] if inv.po_refs else old.get("po_number")):
        out.append({"field": "PO", "before": old.get("po_number"), "after": inv.po_refs[0] if inv.po_refs else "—", "terms": True})
    return out


def execute(run_id: str) -> None:
    t_run = time.perf_counter()
    rec = Recorder(run_id)
    try:
        _execute(run_id, rec, t_run)
    except Exception as e:  # the run fails loudly, with its trace kept
        tb = traceback.format_exc(limit=6)
        try:
            rec.end("error", "error", f"{type(e).__name__}: {e}", {"traceback": tb})
        except Exception:
            pass
        _update_run(run_id, status="error", error=f"{type(e).__name__}: {e}", finished_at=db.now(),
                    duration_ms=int((time.perf_counter() - t_run) * 1000))


def _execute(run_id: str, rec: Recorder, t_run: float) -> None:
    with db.connect() as conn:
        run = conn.execute(select(db.runs).where(db.runs.c.id == run_id)).mappings().first()
        if run is None:
            return
        epoch = db.current_epoch(conn)
        policy = load_policy(conn)
        vendors = book.vendor_rows(conn, epoch)
        parent = None
        if run["parent_run_id"]:
            parent = dict(conn.execute(select(db.runs).where(db.runs.c.id == run["parent_run_id"])).mappings().first() or {})
    _update_run(run_id, status="running", data_epoch=epoch)
    ctx = Ctx(run_id=run_id, epoch=epoch, source=run["source"], file_sha=run["file_sha256"], parent=parent)
    is_reeval = run["source"] in ("reevaluate", "confirm")
    use_ai = config.reader_mode() == "claude" and not is_reeval
    if is_reeval and run["invoice_id"]:
        ctx.reeval_invoice_id = run["invoice_id"]
        with db.connect() as conn:
            row = conn.execute(select(db.invoices.c.confirmations).where(db.invoices.c.id == run["invoice_id"])).first()
        ctx.confirmations = db.loads(row[0], {}) if row else {}
    exclude = {ctx.reeval_invoice_id} if ctx.reeval_invoice_id else set()

    data = _load_file(ctx.file_sha)
    doc = None
    intake_dup = None
    reads: list[InvoiceRead] = []
    read_metas: list[dict] = []
    read_ok, read_error, read_type, reader = True, "", run["read_type"] or "text", run["reader"] or config.reader_mode()

    # 1 Intake -------------------------------------------------------------------------
    if is_reeval:
        doc = intake.open_pdf(data)
        rec.skip("intake", f"Reused from run {parent['id']}: a {read_type} PDF of {plural(len(doc), 'page')}.",
                 {"reused_from": parent["id"], "sha256": ctx.file_sha})
    else:
        rec.start("intake")
        try:
            info = intake.inspect(data)
        except intake.IntakeError as e:
            rec.end("intake", "fail", str(e), {"sha256": ctx.file_sha})
            _update_run(run_id, status="error", error=str(e), finished_at=db.now(),
                        duration_ms=int((time.perf_counter() - t_run) * 1000))
            for s, _, _ in STAGES[1:]:
                rec.skip(s, "Not run, because the file was rejected.")
            return
        doc = info.pop("doc")
        read_type = info["read_type"]
        with db.connect() as conn:
            inv = db.invoices
            hit = conn.execute(select(inv).where(and_(
                inv.c.epoch == ctx.epoch, inv.c.file_sha256 == ctx.file_sha, inv.c.status.in_(LIVE),
                inv.c.number_norm != ""))).mappings().first()
        if hit:
            intake_dup = duplicates.describe_match(dict(hit))
            with db.connect() as conn:
                vr = book.vendor_by_id(conn, ctx.epoch, hit["vendor_id"])
            intake_dup["vendor_name"] = vr["name"] if vr else ""
        _update_run(run_id, read_type=read_type, page_count=info["page_count"])
        summ = (f"{'Scanned' if read_type == 'scanned' else 'Text'} PDF, {plural(info['page_count'], 'page')}, "
                f"{info['size_bytes'] / 1024:.0f} KB. Fingerprint {ctx.file_sha[:10]}.")
        if intake_dup:
            rec.end("intake", "fail", f"This exact file was already received as {intake_dup['number']}.",
                    {**info, "duplicate_of": intake_dup})
        else:
            rec.end("intake", "ok", summ, info)

    # 2 Read ---------------------------------------------------------------------------------
    if intake_dup:
        for s in ("read", "verify", "vendor", "resolve_po", "map_lines", "ledger", "duplicates"):
            rec.skip(s, "Not run, because the file is an exact copy of one already received.")
    elif is_reeval:
        pr = db.loads(parent.get("read_json"), {}) or {}
        reads = [InvoiceRead(**r) for r in pr.get("reads", [])]
        read_metas = pr.get("metas", [])
        if not reads:
            read_ok, read_error = False, pr.get("error") or "No stored read to re-evaluate"
        rec.skip("read", f"Reused the read stored with run {parent['id']}, so no new model call.",
                 {"reused_from": parent["id"], "reads": len(reads)})
    else:
        mode = "Two independent reads of the scan" if (read_type == "scanned" and reader == "claude") else (
            "One read" if reader == "claude" else "Local text-layer reader")
        rec.start("read", mode)
        outcome = read_document(data, doc, read_type, reader)
        reads, read_metas = outcome.reads, outcome.metas
        ctx.cost += outcome.cost
        read_ok, read_error = outcome.ok, outcome.error
        stored = {"reads": [r.model_dump() for r in reads], "metas": [{k: v for k, v in m.items() if k != "raw"} for m in read_metas],
                  "reader": outcome.reader, "error": read_error}
        _update_run(run_id, read_json=db.dumps(stored), reader=outcome.reader)
        if read_ok:
            r0 = reads[0]
            toks = sum((m.get("input_tokens") or 0) + (m.get("output_tokens") or 0) for m in read_metas)
            who = (f"{config.MODEL}, twice" if len(reads) > 1 else config.MODEL) if outcome.reader == "claude" else "the local reader"
            rec.end("read", "ok",
                    f"Read by {who}: {r0.vendor_name or 'no vendor name'}, invoice {r0.invoice_number or 'with no number'}, "
                    f"{plural(len(r0.lines), 'line')}." + (f" {toks:,} tokens." if toks else ""),
                    {"reader": outcome.reader, "reads": [r.model_dump() for r in reads], "metas": read_metas,
                     "cost_usd": outcome.cost})
        else:
            rec.end("read", "fail", read_error, {"reader": outcome.reader, "metas": read_metas})

    # 3..8 only with a usable read
    vres = vend = po_res = led = dres = None
    poi = None
    maps: list = []
    map_detail: dict = {}
    terms_days = None
    replaces = None
    if not intake_dup and not read_ok:
        for s in ("verify", "vendor", "resolve_po", "map_lines", "ledger", "duplicates"):
            rec.skip(s, "Not run, because the document could not be read.")
    elif not intake_dup:
        # 3 Verify
        rec.start("verify")
        vres = verify.verify(reads, read_type, doc, policy, ctx.confirmations, reader)
        inv = vres.invoice
        arith = [c for c in vres.checks if c["id"].startswith("doc.arith")]
        a_fail = [c for c in arith if c["result"] == "fail"]
        status = "ok" if vres.verified and not a_fail else "warn"
        s = ((f"Every value verified ({vres.assurance['method']})." if vres.verified else
              f"Not verified yet: {', '.join(vres.fields[f].label.lower() if f in vres.fields else f for f in vres.assurance['unverified_fields'][:3])}.")
             + (f" The arithmetic does not add up: {a_fail[0]['label'].lower()}." if a_fail else " The arithmetic adds up."))
        rec.end("verify", status, s, {"fields": {k: f.as_dict() for k, f in vres.fields.items()}, "checks": vres.checks,
                                       "assurance": vres.assurance, "missing": vres.missing,
                                       "parsed": {"number": inv.number, "date": inv.date, "po_refs": inv.po_refs,
                                                  "subtotal": inv.subtotal, "tax": inv.tax, "freight": inv.freight,
                                                  "total": inv.total, "lines": len(inv.lines)}})
        # 4 Vendor
        rec.start("vendor")
        vend = vendor_mod.match_vendor(inv, vendors, ctx.confirmations.get("vendor_id"))
        vrow = vend["vendor"]
        terms_days = vrow["terms_days"] if vrow else None
        rec.end("vendor", "ok" if vend["ok"] else "warn",
                f"Matched {vrow['name']} ({vrow['id']}) by {vend['basis']}. Approved vendor, paid at {vrow['terms_days']} days." if vend["ok"]
                else vend["reason"], {k: v for k, v in vend.items()})
        # 5 Resolve PO
        rec.start("resolve_po")
        person_maps = {int(k[4:-1]): int(v["value"]) for k, v in ctx.confirmations.items() if k.startswith("map[")}
        with db.connect() as conn:
            wanted = set(inv.po_refs)
            if ctx.confirmations.get("po_number"):
                wanted.add(ctx.confirmations["po_number"]["value"])
            if vrow:
                wanted |= set(book.po_numbers(conn, epoch, vrow["id"]))
            pbook = book.load_pos(conn, epoch, sorted(wanted), exclude_invoice_ids=exclude)
        po_res = po_resolve.resolve(inv, vrow, pbook, policy, ctx.confirmations.get("po_number"), person_maps)
        poi = pbook.get(po_res["po_number"]) if po_res["po_number"] else None
        if poi:
            how = {"explicit": "quoted on the invoice", "inferred": "inferred", "person": "picked by a person"}.get(po_res["basis"], po_res["basis"])
            s = f"{poi.po_number}, {how}. {poi.vendor_name}, {plural(len(poi.lines), 'line')}."
            if po_res["basis"] == "inferred":
                others = len(po_res["candidates"]) - 1
                s += f" The {plural(others, 'other open PO')} could not take it." if others != 1 else " The other open PO could not take it."
            rec.end("resolve_po", "ok", s, po_res)
        else:
            rec.end("resolve_po", "warn", sentence(po_res["reason"] or "No PO found") + ".", po_res)
        # 6 Map lines
        if poi:
            rec.start("map_lines")
            reuse = (db.loads(parent.get("read_json"), {}) or {}).get("ai_map") if is_reeval and parent else None
            bc = ctx.confirmations.get("bundle")
            maps, map_detail = line_map.map_lines(inv, poi, policy, person_maps, use_ai=use_ai and ai.available(),
                                                  reuse_ai=reuse,
                                                  bundle_confirmed_by=(bc.get("by") or "a person") if bc and bc.get("value") == poi.po_number else None)
            if map_detail.get("ai") and not is_reeval:
                ctx.cost += float(map_detail["ai"].get("cost_usd") or 0)
                props = map_detail["ai"].get("proposals")
                if props:
                    with db.connect() as conn:
                        rj = db.loads(conn.execute(select(db.runs.c.read_json).where(db.runs.c.id == run_id)).scalar(), {}) or {}
                    rj["ai_map"] = props
                    _update_run(run_id, read_json=db.dumps(rj))
            unm = [m for m in maps if m.po_line_no is None and m.basis != "freight"]
            bases = sorted({m.basis for m in maps})
            rec.end("map_lines", "warn" if unm else "ok",
                    f"{len(maps) - len(unm)} of {plural(len(maps), 'line')} matched by {', '.join(b for b in bases if b != 'none') or 'nothing'}."
                    + (f" {len(unm)} not matched." if unm else ""),
                    {"mappings": [line_map.describe(m, inv, poi) for m in maps], **map_detail})
        else:
            rec.skip("map_lines", "Not run, because no PO was found.")
        # 7 Ledger
        if poi:
            rec.start("ledger")
            # A corrected invoice with the same number replaces a held one: its pending claim stops counting.
            if vrow and inv.number_norm:
                with db.connect() as conn:
                    i_t = db.invoices
                    hr = conn.execute(select(i_t).where(and_(
                        i_t.c.epoch == epoch, i_t.c.vendor_id == vrow["id"], i_t.c.number_norm == inv.number_norm,
                        i_t.c.status == "on_hold"))).mappings().first()
                if hr and hr["id"] not in exclude and hr["file_sha256"] != ctx.file_sha:
                    replaces = dict(hr)
                    with db.connect() as conn:
                        replaces["diff"] = _correction_diff(conn, replaces, inv)
            if replaces:
                with db.connect() as conn:
                    pbook = book.load_pos(conn, epoch, [poi.po_number], exclude_invoice_ids=exclude | {replaces["id"]})
                poi = pbook[poi.po_number]
            led = ledger.evaluate(inv, poi, maps, policy)
            led["signature"] = book.ledger_signature({poi.po_number: poi}, [(poi.po_number, c.line_no) for c in led["claims"]])
            parts = []
            for ev in led["lines"]:
                p = f"Line {ev['line_no']}: open {fmt_num(ev['open'])}, claimed {fmt_num(ev['claim'])}"
                if ev["over_qty"] > 0:
                    p += f", over by {fmt_num(ev['over_qty'])} ({fmt_money(ev['over_net'])})"
                elif ev["ahead_qty"] > 0:
                    p += f", ahead of receipt by {fmt_num(ev['ahead_qty'])}"
                parts.append(p)
            failing = [c for c in led["checks"] if c["result"] == "fail"]
            rec.end("ledger", "warn" if failing else "ok", ". ".join(parts) + "." if parts else "No claims",
                    {"lines": led["lines"], "checks": led["checks"], "replaces": replaces and replaces["number_raw"],
                     "claims": [c.__dict__ for c in led["claims"]]})
        else:
            rec.skip("ledger", "Not run, because no PO was found.")
        # 8 Duplicates
        rec.start("duplicates")
        with db.connect() as conn:
            reg = _registry(conn, epoch, vrow["id"] if vrow else None, exclude)
        fits = ledger.fits_received(led["lines"]) if led else False
        dres = duplicates.check(inv, reg, fits, replaces, poi.po_number if poi else None, _claim_lines(led))
        verdict_txt = {
            "none": f"No look-alikes among {plural(len(reg), 'invoice')} from this vendor",
            "exact": "Same invoice number as one already received", "certain": "A re-send of an invoice already received",
            "twin": "Looks like an earlier invoice, but it fills received stock that is not billed yet",
            "conflict": "Looks like an earlier invoice, but the PO or lines differ, so a person compares them",
            "suspected": "Looks like an earlier invoice, and there is no unbilled delivery for it to cover",
        }[dres["verdict"]]
        if dres.get("match"):
            verdict_txt += f". Closest is {dres['match']['number_raw']} ({', '.join(dres['signals'])})"
        if not vrow:
            verdict_txt = "The vendor is unknown, so there are no earlier invoices to compare against"
        rec.end("duplicates", "fail" if dres["verdict"] in ("exact", "certain") else ("warn" if dres["verdict"] == "suspected" else "ok"),
                verdict_txt + ".", {**dres, "match": duplicates.describe_match(dres.get("match"))})

    # 9 Decide ---------------------------------------------------------------------------------
    rec.start("decide")
    dinp = decide_mod.DecisionInput(policy=policy, read_ok=read_ok, read_error=read_error, intake_dup=intake_dup,
                                    verify=vres, vendor=vend, po=po_res, po_info=poi, maps=maps, ledger=led, dups=dres,
                                    terms_days=terms_days, read_type=read_type, map_detail=map_detail)
    decision = decide_mod.decide(dinp)
    decision["mapping"] = [line_map.describe(m, vres.invoice, poi) for m in maps] if (vres and maps) else []
    decision["read_type"], decision["reader"] = read_type, reader
    if vres:
        decision["fields"] = {k: f.as_dict() for k, f in vres.fields.items()}
    if vend and vend.get("vendor"):
        v = vend["vendor"]
        decision["vendor"] = {"id": v["id"], "name": v["name"], "terms_days": v["terms_days"], "status": v["status"],
                              "basis": vend["basis"], "email": v.get("email")}
    if poi:
        decision["po"] = {"po_number": poi.po_number, "buyer": poi.buyer_name, "buyer_email": poi.buyer_email,
                          "vendor_name": poi.vendor_name, "order_date": poi.order_date,
                          "lines": [{"line_no": pl.line_no, "description": pl.description, "unit_price": pl.unit_price,
                                     "uom": pl.uom} for pl in poi.lines.values()]}
    rec.end("decide", {"PAY": "ok", "HOLD": "warn", "RETURN": "fail"}[decision["disposition"]],
            f"{ {'PAY': 'Pay', 'HOLD': 'Hold', 'RETURN': 'Return'}[decision['disposition']] }. {decision['headline']}",
            {"disposition": decision["disposition"], "reasons": [{k: r[k] for k in ("code", "owner", "title", "detail")}
                                                                 for r in decision["reasons"]],
             "baseline": decision["baseline_verdict"], "checks": len(decision["checks"])})

    # 10 Explain -------------------------------------------------------------------------------
    rec.start("explain")
    ectx = {"vendor_name": (decision.get("vendor") or {}).get("name"), "reeval": is_reeval}
    exp = explain_mod.explain(decision, ectx, use_ai=use_ai and ai.available())
    if exp.get("ai"):
        ctx.cost += float(exp["ai"].get("cost_usd") or 0)
    decision["explanation"] = exp
    rec.end("explain", "ok", f"{'The model' if exp['method'] == 'ai' else 'A template'} drafted the message for {exp['owner_label']}. "
            + ("Every figure in it appears in the decision record." if not exp['guard']['offending']
               else "A figure in the model's draft was not in the decision record, so the template was used."), exp)

    # 11 Commit -------------------------------------------------------------------------------
    rec.start("commit")
    result = commit(ctx, decision, vres, dinp, led, maps, poi, replaces, intake_dup, policy)
    if result.get("recomputed"):
        decision = result["decision"]
    rec.end("commit", "ok", result["summary"], {k: v for k, v in result.items() if k != "decision"})

    inv_d = decision.get("invoice", {})
    _update_run(run_id, status="done", finished_at=db.now(), disposition=decision["disposition"],
                primary_code=decision.get("primary_code"), headline=decision["headline"],
                vendor_name=(decision.get("vendor") or {}).get("name") or inv_d.get("vendor_name") or (intake_dup or {}).get("vendor_name"),
                invoice_number=inv_d.get("number") or (intake_dup or {}).get("number"),
                po_number=inv_d.get("po_number") or (intake_dup or {}).get("po_number"),
                total=Decimal(inv_d["total"]) if inv_d.get("total") else ((intake_dup or {}).get("total") and Decimal(intake_dup["total"])),
                decision=db.dumps(decision), cost_usd=round(ctx.cost, 5),
                duration_ms=int((time.perf_counter() - t_run) * 1000), invoice_id=result.get("invoice_id"))


# --- commit -------------------------------------------------------------------------------------

def commit(ctx: Ctx, decision: dict, vres, dinp, led, maps, poi, replaces, intake_dup, policy) -> dict:
    out: dict = {"recomputed": False}
    with db.LEDGER_LOCK:
        with db.tx() as conn:
            exclude = {ctx.reeval_invoice_id} if ctx.reeval_invoice_id else set()
            if replaces:
                exclude.add(replaces["id"])
            # Re-check, under the lock, everything another run could have changed since stages 7-8:
            # the balances on the touched lines, and the registry of invoices (duplicates, same file).
            changed: list[str] = []
            if led and poi and led["claims"]:
                keys = [(poi.po_number, c.line_no) for c in led["claims"]]
                fresh = book.load_pos(conn, ctx.epoch, [poi.po_number], exclude_invoice_ids=exclude, lock=True)
                if book.ledger_signature(fresh, keys) != led["signature"]:
                    poi2 = fresh[poi.po_number]
                    led2 = ledger.evaluate(vres.invoice, poi2, maps, policy)
                    led2["signature"] = book.ledger_signature(fresh, keys)
                    dinp.ledger, dinp.po_info, led = led2, poi2, led2
                    changed.append("ledger")
            if not intake_dup:
                hit = conn.execute(select(db.invoices).where(and_(
                    db.invoices.c.epoch == ctx.epoch, db.invoices.c.file_sha256 == ctx.file_sha,
                    db.invoices.c.status.in_(LIVE), db.invoices.c.number_norm != "",
                    ~db.invoices.c.id.in_(exclude or {-1})))).mappings().first()
                if hit:
                    intake_dup = duplicates.describe_match(dict(hit))
                    dinp.intake_dup = intake_dup
                    changed.append("identical file")
            if vres and dinp.dups is not None and not intake_dup:
                vid = (dinp.vendor or {}).get("vendor", {}) or {}
                reg = _registry(conn, ctx.epoch, vid.get("id"), exclude)
                fits = ledger.fits_received(led["lines"]) if led else False
                d2 = duplicates.check(vres.invoice, reg, fits, replaces, dinp.po_info.po_number if dinp.po_info else None,
                                      _claim_lines(led))
                m1, m2 = (dinp.dups.get("match") or {}).get("id"), (d2.get("match") or {}).get("id")
                if d2["verdict"] != dinp.dups["verdict"] or m1 != m2:
                    dinp.dups = d2
                    changed.append("duplicates")
            if changed:
                new = decide_mod.decide(dinp)
                for k in ("mapping", "read_type", "reader", "fields", "vendor", "po", "explanation"):
                    if k in decision:
                        new[k] = decision[k]
                if new["disposition"] != decision["disposition"] or new["headline"] != decision["headline"]:
                    new["explanation"] = {**explain_mod.explain(new, {"vendor_name": (new.get("vendor") or {}).get("name")}, False),
                                          "reason": f"{' and '.join(changed)} changed during the run; decision recomputed under lock"}
                new["recomputed_under_lock"] = True
                new["recomputed_because"] = changed
                decision = new
                out.update(recomputed=True, decision=decision, changed=changed)
            disp = decision["disposition"]
            inv = vres.invoice if vres else None
            status = {"PAY": "approved", "HOLD": "on_hold", "RETURN": "returned"}[disp]
            ts = db.now()
            values = dict(
                epoch=ctx.epoch, run_id=ctx.run_id, source="run",
                vendor_id=(decision.get("vendor") or {}).get("id"),
                vendor_name_raw=(inv.vendor_name if inv else "")[:200],
                number_raw=(inv.number if inv else (intake_dup or {}).get("number", ""))[:64],
                number_norm=(inv.number_norm if inv else ""),
                invoice_date=inv.date.isoformat() if inv and inv.date else None,
                due_date=decision.get("invoice", {}).get("due_date"),
                po_number=decision.get("invoice", {}).get("po_number"),
                po_inferred=decision.get("invoice", {}).get("po_basis") == "inferred",
                currency=inv.currency if inv else "USD",
                subtotal=inv.subtotal if inv else None, tax=inv.tax if inv else None,
                freight=inv.freight if inv else None, total=inv.total if inv else None,
                file_sha256=ctx.file_sha, disposition=disp, status=status,
                confirmations=db.dumps(ctx.confirmations), updated_at=ts,
            )
            if intake_dup:
                values["number_norm"] = ""  # a byte-identical copy never enters the registry
            if ctx.reeval_invoice_id:
                inv_id = ctx.reeval_invoice_id
                conn.execute(db.invoices.update().where(db.invoices.c.id == inv_id).values(**values))
                conn.execute(db.claims.update().where(and_(db.claims.c.invoice_id == inv_id,
                                                           db.claims.c.status.in_(["posted", "pending"])))
                             .values(status="void", updated_at=ts))
                conn.execute(db.holds.update().where(and_(db.holds.c.invoice_id == inv_id, db.holds.c.status == "open"))
                             .values(status="reevaluated", released_at=ts, release_note=f"re-evaluated in run {ctx.run_id}"))
                conn.execute(db.invoice_lines.delete().where(db.invoice_lines.c.invoice_id == inv_id))
                if ctx.parent:
                    conn.execute(db.runs.update().where(db.runs.c.id == ctx.parent["id"]).values(superseded_by=ctx.run_id))
            else:
                values["created_at"] = ts
                inv_id = conn.execute(db.invoices.insert().values(**values)).inserted_primary_key[0]
            mp = {m.index: m for m in maps}
            if inv:
                for ln in inv.lines:
                    m = mp.get(ln.index)
                    conn.execute(db.invoice_lines.insert().values(
                        invoice_id=inv_id, line_index=ln.index, description=ln.description[:500], item_code=ln.item_code[:60],
                        qty=ln.qty, unit_price=ln.unit_price, amount=ln.amount,
                        po_line_no=m.po_line_no if m else None, mapping_basis=m.basis if m else "",
                    ))
            claim_rows = []
            if disp in ("PAY", "HOLD") and led:
                cstatus = "posted" if disp == "PAY" else "pending"
                for c in led["claims"]:
                    conn.execute(db.claims.insert().values(
                        epoch=ctx.epoch, invoice_id=inv_id, po_number=c.po_number, line_no=c.line_no, qty=c.qty,
                        unit_price=c.unit_price, amount=q2(c.amount), status=cstatus, created_at=ts, updated_at=ts))
                    claim_rows.append({"po": c.po_number, "line_no": c.line_no, "qty": c.qty, "status": cstatus})
            hold_rows = []
            if disp == "HOLD":
                for r in decision["reasons"]:
                    e = r["evidence"]
                    risk = e.get("over_net") or e.get("ahead_net") or e.get("variance") or None
                    conn.execute(db.holds.insert().values(
                        epoch=ctx.epoch, invoice_id=inv_id, run_id=ctx.run_id, code=r["code"], owner=r["owner"],
                        detail=r["detail"], release_when=r["release_when"],
                        amount_at_risk=Decimal(str(risk)) if risk is not None else None, status="open", created_at=ts))
                    hold_rows.append(r["code"])
            if replaces:
                rid = replaces["id"]
                conn.execute(db.invoices.update().where(db.invoices.c.id == rid).values(status="superseded", updated_at=ts))
                conn.execute(db.claims.update().where(and_(db.claims.c.invoice_id == rid, db.claims.c.status.in_(["pending"])))
                             .values(status="void", updated_at=ts))
                conn.execute(db.holds.update().where(and_(db.holds.c.invoice_id == rid, db.holds.c.status == "open"))
                             .values(status="superseded", released_at=ts, release_note=f"replaced by corrected invoice in run {ctx.run_id}"))
                if replaces.get("run_id"):
                    conn.execute(db.runs.update().where(db.runs.c.id == replaces["run_id"]).values(superseded_by=ctx.run_id))
            saved = {"approved": "approved for payment", "on_hold": "on hold", "returned": "returned"}.get(status, status)
            parts = [f"Saved invoice #{inv_id} as {saved}."]
            if claim_rows:
                parts.append(f"{plural(len(claim_rows), claim_rows[0]['status'] + ' claim')} on the ledger.")
            elif disp == "RETURN":
                parts.append("Nothing was claimed against the PO.")
            if hold_rows:
                parts.append(f"{plural(len(hold_rows), 'hold')} opened.")
            if replaces:
                parts.append(f"{replaces['number_raw']} is replaced.")
            if out["recomputed"]:
                parts.append(f"The {' and '.join(out.get('changed', ['ledger']))} changed while this ran, so the decision was worked out again before saving.")
            else:
                parts.append("The ledger and the registry were checked again under the lock and had not changed.")
            out.update(invoice_id=inv_id, claims=claim_rows, holds=hold_rows, summary=" ".join(parts))
    return out
