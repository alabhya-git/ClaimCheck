"""Run one PDF through the pipeline from the command line.

    python -m app.pipeline data/samples/NP-8831.pdf
    python -m app.pipeline --reset data/samples/BF-20452.pdf
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from sqlalchemy import select

from .. import db
from ..seed import ensure_seeded, reset_demo
from .runner import create_run, run_sync


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.pipeline")
    ap.add_argument("pdf", nargs="+")
    ap.add_argument("--reset", action="store_true", help="reset demo data first")
    ap.add_argument("--json", action="store_true", help="print the full decision record")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ensure_seeded()
    if a.reset:
        print(f"reset -> epoch {reset_demo('cli')}")
    for p in a.pdf:
        data = Path(p).read_bytes()
        rid = create_run(data, Path(p).name, "upload", client="cli")
        run_sync(rid)
        with db.connect() as conn:
            run = conn.execute(select(db.runs).where(db.runs.c.id == rid)).mappings().first()
            evs = conn.execute(select(db.run_events).where(db.run_events.c.run_id == rid).order_by(db.run_events.c.seq)).mappings().all()
        print(f"\n== {Path(p).name}  run {rid}")
        for e in evs:
            if e["phase"] == "end":
                print(f"  {e['stage']:11} {e['status']:5} {float(e['duration_ms'] or 0):8.1f} ms  {e['summary']}")
        print(f"  => {run['disposition']}: {run['headline']}  ({run['duration_ms']} ms)")
        if run["error"]:
            print(f"  ERROR: {run['error']}")
        if a.json and run["decision"]:
            print(json.dumps(json.loads(run["decision"]), indent=2)[:6000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
