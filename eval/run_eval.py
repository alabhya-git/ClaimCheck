"""Run an evaluation pack against a Claimcheck URL over HTTP. Imports nothing from app/.

    python -m eval.run_eval --pack dev --url http://127.0.0.1:8000
    python -m eval.run_eval --pack sealed --url https://your-app.example --token $CLAIMCHECK_ADMIN_TOKEN --publish

Every case starts from a reset, so cases are independent of each other and of
their order. The bar is zero false approvals: any miss must fail safe (a hold
where a pay was expected). Numbers are written as measured, misses included.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent


def _upload_and_wait(cli: httpx.Client, base: str, name: str, pdf: bytes, headers: dict) -> tuple[str, dict | None]:
    res = cli.post(f"{base}/runs", files={"file": (name, pdf, "application/pdf")}, headers={**headers, "Accept": "application/json"})
    res.raise_for_status()
    rid = res.json()["run_id"]
    t0 = time.time()
    while True:
        j = cli.get(f"{base}/runs/{rid}/events", params={"after": 10_000}).json()
        if j.get("done"):
            return rid, cli.get(f"{base}/runs/{rid}.json").json()
        if time.time() - t0 > 300:
            return rid, None
        time.sleep(1.0)


def run_case(cli: httpx.Client, base: str, pack_dir: Path, case: dict, headers: dict) -> dict:
    cli.post(f"{base}/admin/reset", data={"actor": "eval"}, headers={**headers, "Accept": "application/json"}).raise_for_status()
    for step in case.get("setup", []):
        if "receipt" in step:
            r = step["receipt"]
            cli.post(f"{base}/receipts", data={**r, "received_date": "2026-11-20", "actor": "eval"},
                     headers={**headers, "Accept": "application/json"}).raise_for_status()
        if "run" in step:  # a prior invoice that must exist first (e.g. the look-alike)
            _upload_and_wait(cli, base, step["run"], (pack_dir / step["run"]).read_bytes(), headers)
    rid, out = _upload_and_wait(cli, base, case["file"], (pack_dir / case["file"]).read_bytes(), headers)
    if out is None:
        return {"run_id": rid, "got": None, "error": "timeout"}
    return {"run_id": rid, "got": out.get("disposition"), "got_code": out.get("primary_code"), "status": out.get("status"),
            "duration_ms": out.get("duration_ms"), "cost_usd": float(out.get("cost_usd") or 0), "reader": out.get("reader"),
            "error": out.get("error"), "headline": out.get("headline")}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pack", default="dev")
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--token", default="", help="CLAIMCHECK_ADMIN_TOKEN: lifts the rate limit and allows --publish")
    ap.add_argument("--publish", action="store_true", help="POST the report to /eval/results")
    ap.add_argument("--only", default="", help="comma-separated families to run")
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    pack_dir = HERE / "packs" / a.pack
    cases = json.loads((pack_dir / "cases.json").read_text(encoding="utf-8"))
    if a.only:
        keep = set(a.only.split(","))
        cases = [c for c in cases if c["family"] in keep]
    headers = {"X-Admin-Token": a.token} if a.token else {}
    base = a.url.rstrip("/")
    results = []
    started = datetime.now(timezone.utc)
    with httpx.Client(timeout=120) as cli:
        reader = cli.get(f"{base}/healthz").json().get("reader")
        for i, c in enumerate(cases, 1):
            r = run_case(cli, base, pack_dir, c, headers)
            ok = r["got"] == c["expected"] and (c["expected_code"] is None or r.get("got_code") == c["expected_code"])
            r.update(id=c["id"], family=c["family"], form=c["form"], expected=c["expected"], expected_code=c["expected_code"],
                     ok=ok, false_approval=(r["got"] == "PAY" and c["expected"] != "PAY"),
                     false_return=(r["got"] == "RETURN" and c["expected"] != "RETURN"),
                     safe_miss=(not ok and r["got"] == "HOLD"), errored=(r["got"] is None or r.get("status") == "error"))
            results.append(r)
            mark = "ok " if ok else ("FALSE APPROVAL" if r["false_approval"] else "FALSE RETURN" if r["false_return"]
                                     else "ERROR" if r["errored"] else "miss (held)" if r["safe_miss"] else "miss")
            print(f"[{i:2}/{len(cases)}] {c['id']:34} {c['form']:4}  want {c['expected']:6} {c['expected_code'] or '':22}"
                  f" got {r['got'] or '—':6} {r.get('got_code') or '':22} {mark}")
        cli.post(f"{base}/admin/reset", data={"actor": "eval"}, headers={**headers, "Accept": "application/json"})
    durs = [r["duration_ms"] for r in results if r.get("duration_ms")]
    summary = {
        "total": len(results), "correct": sum(r["ok"] for r in results),
        "accuracy": (sum(r["ok"] for r in results) / len(results)) if results else 0,
        "false_approvals": sum(r["false_approval"] for r in results),
        "false_returns": sum(r["false_return"] for r in results),
        "unnecessary_holds": sum(1 for r in results if r["expected"] == "PAY" and r["got"] == "HOLD"),
        "safe_misses": sum(r["safe_miss"] for r in results),
        "errors": sum(r["errored"] for r in results),
        "complete": not any(r["errored"] for r in results),
        "median_ms": statistics.median(durs) if durs else None,
        "cost_usd": round(sum(r["cost_usd"] for r in results), 4),
        "by_form": {f: {"total": sum(1 for r in results if r["form"] == f), "correct": sum(1 for r in results if r["form"] == f and r["ok"]),
                        "false_approvals": sum(1 for r in results if r["form"] == f and r["false_approval"])}
                    for f in sorted({r["form"] for r in results})},
        "by_family": {f: {"total": sum(1 for r in results if r["family"] == f), "correct": sum(1 for r in results if r["family"] == f and r["ok"])}
                      for f in sorted({r["family"] for r in results})},
    }
    report = {"pack": a.pack, "target": base, "reader": reader, "started_at": started.isoformat(timespec="seconds"),
              "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "summary": summary, "cases": results}
    out = HERE / "results"
    out.mkdir(exist_ok=True)
    stamp = started.strftime("%Y%m%d-%H%M%S")
    (out / f"{a.pack}-{stamp}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    if a.pack == "sealed":
        (out / "latest.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    if a.publish:
        if not a.token:
            print("--publish needs --token", file=sys.stderr)
            return 2
        httpx.post(f"{base}/eval/results", json=report, headers=headers, timeout=60).raise_for_status()
        print("published to", f"{base}/eval")
    if not summary["complete"]:
        print(f"INCOMPLETE: {summary['errors']} case(s) did not finish; these numbers are not a result", file=sys.stderr)
        return 3
    return 0 if summary["false_approvals"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
