"""Seed the dashboard history with real runs, then leave the demo data clean.

    python -m tools.seed_runs            # the six samples + a few composed variants
    python -m tools.seed_runs --fresh    # also delete the local SQLite database first

Every history row is a real pipeline run with its full trace. The demo data is
reset at the end, so the reviewer starts from the seeded state with history
already on the dashboard (earlier runs are marked as an earlier epoch).
"""
from __future__ import annotations

import argparse
import sys
from datetime import date

from app import config
from app.actions import add_receipt
from app.pipeline.runner import create_run, run_sync
from app.seed import ensure_seeded, reset_demo
from tools.make_invoices import build_samples, compose_spec, render


def _run(data: bytes, name: str, source: str, sample_id: str | None = None) -> None:
    rid = create_run(data, name, source, sample_id=sample_id, client="seed")
    run_sync(rid)
    print(f"  {name:32} run {rid}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fresh", action="store_true")
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if a.fresh:
        # Empty every table in place. Deleting the file would fail while a server has it open.
        from app import db
        db.init_db()
        with db.tx() as conn:
            for t in reversed(db.meta.sorted_tables):
                conn.execute(t.delete())
        print("cleared all tables")
    ensure_seeded()
    manifest = build_samples()
    use_scans = config.reader_mode() == "claude"
    print(f"reader: {config.reader_mode()}")
    reset_demo("seed")
    for m in manifest:
        f = m["scan_file"] if (use_scans and m["scan_file"]) else m["text_file"]
        _run((config.SAMPLES_DIR / f).read_bytes(), f, "sample", m["id"])
    reset_demo("seed")
    d = date(2026, 11, 24)
    extra = [
        ("V001", "BF-20455", "PO-4471", [{"line_no": 1, "qty": "200", "unit_price": "4.20"}], "modern", True),
        ("V001", "BF-20471", "PO-4530", [{"line_no": 1, "qty": "420", "unit_price": "6.80"}], "classic", True),
        ("V002", "NP-8840", "PO-4560", [{"line_no": 1, "qty": "60", "unit_price": "44.10"}], "ledger", True),
        ("V007", "LS-40112", "PO-4570", [{"line_no": 1, "qty": "150", "unit_price": "9.75"},
                                         {"line_no": 2, "qty": "30", "unit_price": "21.40"}], "classic", False),
        ("V003", "CH-10230", "PO-4540", [{"line_no": 1, "qty": "40", "unit_price": "494.20"}], "modern", True),
    ]
    for vid, num, po, items, tpl, show in extra:
        spec = compose_spec(vid, num, d, po, items, template=tpl, show_po=show)
        _run(render(spec), f"{num}.pdf", "compose")
    add_receipt("PO-4530", 1, "20", "2026-11-25", "RS-9101", "seed")
    epoch = reset_demo("seed")
    print(f"done; demo data reset to epoch {epoch}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
