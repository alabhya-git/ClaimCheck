"""Every page renders, for every kind of decision, and the run view's endpoints answer."""
import re
import time

from fastapi.testclient import TestClient

from app.main import app

PAGES = ["/", "/dashboard", "/pos", "/compose", "/policy", "/eval", "/assumptions", "/healthz", "/api/pos",
         "/compose?vendor=V001&po=PO-4471&line=1&qty=200&number=BF-20452&date=2026-11-13&replaces=BF-20452&orig_qty=250&orig_price=4.20&orig_total=1136.63&show_po=1"]


def _wait(c, rid):
    for _ in range(300):
        j = c.get(f"/runs/{rid}/events?after=0").json()
        if j["done"]:
            return j
        time.sleep(0.05)
    raise AssertionError("run did not finish")


def test_pages_render(fresh):
    with TestClient(app) as c:
        for p in PAGES:
            r = c.get(p)
            assert r.status_code == 200, (p, r.text[:500])


def test_every_sample_renders_its_run_page(fresh):
    with TestClient(app) as c:
        for s in ["happy", "edge1", "edge2a", "edge2b", "edge3", "edge4"]:
            rid = c.post("/runs", data={"sample": s, "variant": "text"}, headers={"Accept": "application/json"}).json()["run_id"]
            j = _wait(c, rid)
            assert j["status"] == "done", j
            for path in (f"/runs/{rid}", f"/runs/{rid}/panel", f"/runs/{rid}.json"):
                r = c.get(path)
                assert r.status_code == 200, (s, path, r.text[:800])
        page = c.get("/dashboard").text
        assert "Approved with no one touching them" in page
        for p in ("/", "/dashboard", "/pos"):
            assert c.get(p).status_code == 200


def test_upload_rejects_non_pdf(fresh):
    with TestClient(app) as c:
        r = c.post("/runs", files={"file": ("x.pdf", b"hello", "application/pdf")}, headers={"Accept": "application/json"})
        assert r.status_code == 415 and "not a PDF" in r.json()["error"]


def test_no_template_markers_in_pages(fresh):
    """Copy rules: no middle-dot separators, no '(s)' plurals, no version badge next to the logo."""
    with TestClient(app) as c:
        for p in ["/", "/dashboard", "/pos", "/compose", "/policy", "/eval"]:
            html = c.get(p).text
            body = re.sub(r"<script.*?</script>", "", html[html.index("<body"):], flags=re.S)
            assert " · " not in body, p
            assert "(s)" not in body, p
            assert "PS-1</small>" not in body, p
