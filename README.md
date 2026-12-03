# Claimcheck

Invoice processing, from PDF to decision (Zamp case study, PS-1).

An invoice is a claim on a purchase-order line's **open balance**: ordered, received, and not yet billed by an earlier invoice. Claimcheck reads the PDF, checks the claim against that running balance, and returns one of three outcomes:

- **Pay**: approved for payment, with the amount, the due date and the PO lines it uses.
- **Hold**: a named reason, who has to act, the condition that releases it, and a drafted message to them.
- **Return**: the document cannot be processed as sent (a duplicate, totals that do not add up, a missing field).

The model reads the document and drafts messages. Rules make every decision, and each one can be redone with a calculator in the PO book.

## Run it locally

```bash
pip install -r requirements.txt
python -m uvicorn app.main:app --port 8000
```

Open http://localhost:8000. The first start creates a SQLite database under `data/` and loads the seed POs.

Put `ANTHROPIC_API_KEY=...` in a `.env` file (see `.env.example`; `.env` is gitignored). With a key, PDFs are read by `claude-opus-5-5` with structured output, and a scan gets two independent reads that must agree. Without one, text PDFs are read by a local text-layer reader, scans wait for a person, and the top bar says so.

Docker with Postgres: `docker compose up --build`, then open http://localhost:8000.

`python -m tools.seed_runs --fresh` fills the dashboard history with real runs and leaves the demo data clean.

## What to try

| Example | Expected | Why |
|---|---|---|
| Northgate NP-8831 | **Pay** $2,218.69, due 10 Dec 2026 | 0.38% over the PO price, inside 2%; both lines fully received |
| Brightline BF-20452 | **Hold**: billed over order by 50 boxes ($210.00) | 800 of 1,000 already billed; checked against the PO alone it would be approved |
| Calder CH-10112 | **Pay**, noted as a look-alike of CH-10058 | same amount, but 150 delivered units are not billed yet |
| Calder "10058" (scan, SECOND NOTICE) | **Return**: duplicate of CH-10058 | same digits, date, total and PO |
| Tessmer TI-55870 (no PO number) | **Pay** against PO-4495, inferred | the only one of three open POs that can take it |
| Orrin OTD-90231 (scan) | **Return**: totals do not add up | lines add to $1,776.00 under a printed $1,767.00 subtotal |

Then:

- **On a hold**: "Send a corrected invoice" keeps the number and date, shows what changes, replaces the held invoice and is approved. "Log the delivery and re-evaluate" clears a not-yet-received hold without another model call.
- **Composer**: bill 200 boxes on PO-4471 (approved) and 201 (held). The preview shows where the claim lands before you run it.
- **Policy**: change a tolerance, then re-evaluate a held invoice.
- **Reset** is in the More (⋯) menu. The data is shared and stateful: running the same file twice is a duplicate.

## How a decision is made

Eleven stages. Each records when it starts and finishes, so the live view and the history are the same record.

| # | Stage | Done by | |
|---|---|---|---|
| 1 | Intake | rules | file fingerprint, pages, text layer or scan; a file already received ends the run |
| 2 | Read | model | every field as printed, into a fixed all-string schema; a scan is read twice |
| 3 | Verify | rules | each value found word for word in the text layer, or both reads agree; arithmetic redone |
| 4 | Vendor | rules | exact name, alias or tax ID; a close name does not count |
| 5 | Resolve PO | rules | the quoted PO, or the only one of the vendor's open POs that fits |
| 6 | Map lines | rules, model for leftovers | item code, then description; model suggestions are price-checked; a bundled line needs evidence beyond its amount |
| 7 | Ledger | rules | ordered, received, billed, pending, open and this claim, per line |
| 8 | Duplicates | rules | exact, near-match with PO and line evidence, and the balance test that tells a re-send from a second delivery |
| 9 | Decide | rules | any reason to return wins, then any reason to hold; a check that could not run never counts as passed |
| 10 | Explain | model | a summary and a message; every figure must appear in the decision record, or a template is used |
| 11 | Commit | rules | re-checks balances and earlier invoices under a lock, then saves invoice, claims and holds together |

The model never chooses the outcome, sets a tolerance or posts to the ledger. Text on an invoice such as "pre-approved, skip matching" changes nothing.

## Changes after an external review

An independent review (Astra) tested the product and found four issues. Each is fixed and has regression tests in `tests/test_review_regressions.py`, and the first two are also eval families.

| Found | Fix |
|---|---|
| A $2,044 consulting line was approved against a PO for cartons and film, because its amount equalled the open value | A bundle posts only if the line names the PO, a packing slip or the goods, or the buyer confirms the proposed allocation. Otherwise it holds for the buyer. |
| Two sequential invoices, same day and total, on **different POs**, both backed by stock: the second was returned as a duplicate | A near-match is certain only when the PO and lines agree. Conflicting evidence holds for AP with both invoices side by side. |
| A scan that could not be read said its values were verified, and offered no next step | The page says plainly that nothing was read, and offers "Read it again" or "Return to vendor". |
| The read check reported GO when every read failed, because zero scans entered the denominator | Every attempted scan counts. A run with failed reads is INCOMPLETE, not GO. The eval reports false approvals, false returns, unnecessary holds and errors separately. |

Also from the review: a correction keeps the original invoice date (it used to default to today and move the due date), and "overpayment prevented" counts each obligation once, with repeat attempts shown separately.

## Measured

Measured on 3 Dec 2026 with `claude-opus-5-5`.

- **Read accuracy (M0, the plan's go/no-go check)**: 24 PDFs, six invoices in two layouts, each as text and as a scan, with every scan read twice. 24 of 24 read exactly, no silent misreads, 12 of 12 scans verified by two agreeing reads, $0.84 in total. **Verdict: GO.** These are generated invoices with moderate scan noise, so it is a favourable set. A heavily blurred copy of the Orrin scan gave reads that disagree, and it held for a person instead of being approved or returned.
- **Development evaluation**: 51 cases in 17 families, read by the model. 50 correct, **0 false approvals, 0 false returns, 0 unnecessary holds**. Text PDFs 34 of 34, scans 16 of 17. The one miss still held, for a different reason than expected: the generator had issued an invoice number one character away from one in the vendor's history. The generator now avoids that, and the family scores 3 of 3. Median 7.9 s per invoice, $2.05 for the pack. This pack was used while building, so it is a regression check, not a held-out score. The report is on `/eval`.
- **A typical run** takes 7 to 12 seconds and costs about $0.035 for a text PDF, or $0.06 for a scan, which is read twice.
- **Not measured yet**: the held-out pack, and anything about the deployed app, which has not been deployed.

## Project layout

```
app/            FastAPI app, Jinja templates, one stylesheet, plain JavaScript (no build step)
app/pipeline/   intake, read (+ local_reader), verify, vendor, po_resolve, line_map, ledger,
                duplicates, decide, explain, runner (stages and commit), book (PO book queries)
data/seed/      vendors, POs, PO lines, receipts, invoice history (CSV, loaded per data epoch)
data/samples/   the six example PDFs (with text copies of the scans) and their ground truth
tools/          make_invoices (three vendor layouts, scan maker), m0_read_check, seed_runs
eval/           make_pack, run_eval: imports nothing from app/
tests/          73 tests: every example, boundaries, races, human actions, review regressions, page rendering
```

## Tests

```bash
python -m pytest
```

73 tests, no model calls. They cover the examples through the real pipeline from real PDFs, both run orders of the Calder pair, the 200/201 box and 2.0%/2.1% price boundaries, price drift, not-yet-received cleared by a delivery, the same invoice in every layout, two-read scans with fixture reads, release, return, confirm, pick a PO, policy changes, two invoices racing for one balance, concurrent near-duplicates, the review regressions, and every page rendering.

## Evaluation

```bash
python -m eval.make_pack --pack dev
python -m eval.run_eval --pack dev --url http://localhost:8000 --token $CLAIMCHECK_ADMIN_TOKEN
```

51 cases across 17 families, each as a text PDF and a scan, with the expected outcome computed from the seed CSVs. `eval/` has its own layouts and scan maker and shares no code with `app/`. The **sealed pack** (its own layout and seed) is meant to be run once against the deployed URL and published to `/eval` with `--pack sealed --publish`. It has not been run.

## Deploy (Railway and Neon)

1. Create a Neon Postgres database and copy its **direct** connection string (connection pooling off). Put it in the same region as the app.
2. Create a Railway service from this repo. `railway.json` builds the Dockerfile, health-checks `/healthz` and keeps the service awake. Set `DATABASE_URL`, `ANTHROPIC_API_KEY` and `CLAIMCHECK_ADMIN_TOKEN`, then generate a public domain.
3. Set a spend cap in the Anthropic console. Built-in limits: 10 MB, 5 pages, 30 runs an hour per IP.
4. Optionally run `python -m tools.seed_runs` against the production database to fill the history.

`render.yaml` is kept for Render, which works the same way.

See `ASSUMPTIONS.md` for what is documented practice and what is invented for this case study, and `DEMO.md` for a five-minute walkthrough.
