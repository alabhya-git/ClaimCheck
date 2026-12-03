# Claimcheck — PS-1 plan: invoice processing, from PDF to decision

Working name: **Claimcheck**. Setting, company, vendors and all policy numbers are invented for the case study unless a source is linked. Section 1.5 lists which is which.

---

## 0. Recommendation

**Build a matcher that judges every invoice against the purchase order's running balance, not against the purchase order.**

An invoice is a claim on a PO line. What decides whether it is payable is how much of that line is still *open*: ordered, received, and not yet billed by an earlier invoice. Claimcheck keeps that balance as a ledger, checks each new invoice against it, and returns one of three outcomes: **Pay**, **Hold** (with a named reason, an owner and the condition that releases it), or **Return to vendor**.

Why this one:

- **It is the part of PS-1 a simple build gets wrong by construction.** The problem statement says "a vendor might split a single PO into multiple invoices." A process that compares one invoice to one PO approves the third instalment that overbills the order, and it cannot tell a re-sent duplicate from a legitimate second delivery of the same amount. Microsoft's own documentation shows three invoices that each pass the price check while the PO ends up overbilled by 1,880 (section 1.2).
- **A reviewer can verify every decision by arithmetic.** Ordered 1,000, received 1,000, billed 800, this invoice 250, so 50 over. Nobody has to trust a model's confidence score.
- **It puts the AI where it is checkable.** The model reads the PDF, maps line descriptions and drafts messages. Code decides. A model output that cannot be verified never reaches the ledger.

The strongest rival, an agent that chases exceptions by email until they are resolved, lost because its value depends on the hold reason being right in the first place, and its result cannot be verified inside one live run (section 2).

---

## 1. Research: the decision before the software

### 1.1 What an AP professional is determining

When an invoice arrives, the question is "may we pay this, how much, and if not, who has to do what?" It breaks into five checks, each with its own evidence:

| Question | Evidence | Where it lives |
|---|---|---|
| Is this a valid invoice from a vendor we buy from? | Vendor master, invoice number, date, total | Vendor list, the PDF |
| Did we order this, at this price? | PO line: quantity, unit price | PO spreadsheet |
| Did we receive it? | Goods receipt quantity | Receiving log |
| Have we already been billed for it? | Earlier invoices against the same PO line | AP history |
| Does the document agree with itself? | Line amounts, subtotal, tax, total | The PDF |

Documented practice behind this:

- **Two-way and three-way matching are the standard forms.** Microsoft Dynamics 365 Finance defines two-way matching as invoice price against PO price, and three-way as also matching "the quantity information on the invoice to the quantity information on the product receipts." The policy can be set per vendor, item or PO. ([Microsoft Learn](https://learn.microsoft.com/en-us/dynamics365/finance/accounts-payable/accounts-payable-invoice-matching))
- **Quantities are checked against ordered and received, each with its own tolerance.** Oracle Payables defines tolerances for "Ordered Percentage" and "Received Percentage" as how far "more than the ordered/received quantity on a purchase order schedule line that you allow suppliers to invoice", plus a price percentage and amount caps. ([Oracle invoice tolerances](https://docs.oracle.com/en/cloud/saas/financials/25d/faipp/invoice-tolerances.html))
- **SAP checks invoice quantity against the *open* quantity.** "There is a quantity variance if the invoice quantity does not match with the open quantity." ([SAP Learning](https://learning.sap.com/courses/invoice-verification-in-sap-s-4hana/entering-invoices-with-variances-1))

### 1.2 The finding that most changed what I would build

Before the research I would have built the obvious pipeline: extract fields, find the PO, compare within a tolerance, approve or flag, with a model confidence score deciding when to ask a human.

Two things in the ERP documentation changed that.

**First, the unit of analysis is the PO line's running balance.** Microsoft's invoice-matching page contains this example: a PO for 1,000 USB drives at 10.00, a 10% unit-price tolerance, and three invoices at 10.80 for 800, 100 and 200 units. Every invoice passes the price match. The third fails only because "the invoice net amount includes all previously posted invoices in addition to the invoice that you are currently working with", and the total has reached 11,880 against 10,000. The same page adds that for a partially invoiced line "the validation of price-total matching occurs on the last invoice for that line." ([Microsoft Learn](https://learn.microsoft.com/en-us/dynamics365/finance/accounts-payable/accounts-payable-invoice-matching))

So a vendor that splits a PO across invoices can pass every per-invoice check and still overbill, and even a major ERP catches it late. A stateless "invoice versus PO" comparison is the wrong design for exactly the case PS-1 names.

**Second, real systems do not approve or reject. They hold, and each hold has a release path.** In SAP, when a tolerance is exceeded "the invoice can be posted" but "is then automatically blocked for payment", and "you must release a blocked invoice in a separate step." ([SAP Learning](https://learning.sap.com/courses/invoice-verification-in-sap-s-4hana/entering-invoices-with-variances-1)) Oracle names each hold and lists how it clears. "Qty Rec" (billed more than received) clears by "Enter receipt in Purchasing and resubmit Invoice Validation". "Qty Ord" clears by "Correct PO or invoice". ([Oracle E-Business Suite holds summary](https://docs.oracle.com/cd/E18727-01/doc.121/e12797/T295436T367250.htm)) Oracle's tolerance page says of a held invoice: "You can't pay the invoice until the hold is released."

So the output worth producing is a hold with a reason, the person who can clear it, and the evidence that would clear it. That is also the answer to "what does the person receiving the result need to do next."

### 1.3 Where reasonable people and systems make the wrong call

| Wrong call | Why it happens | Source |
|---|---|---|
| Approving a split invoice that overbills the PO | Each invoice is inside tolerance on its own | Microsoft example above |
| Missing a duplicate whose number or date differs slightly | SAP's standard check "flags a duplicate only when all configured fields match at once"; invoices posted through automated interfaces "are not duplicate-checked" | [SAP KBA 3784142](https://userapps.support.sap.com/sap/support/knowledge/en/3784142) |
| Flagging a legitimate second delivery as a duplicate | Same vendor, same PO, same amount looks identical without receipt data | Follows from the row above. My inference, not a cited statistic |
| Treating "invoice before goods receipt" as a mismatch | The goods are in transit. Oracle's fix is to enter the receipt and re-validate, not reject | Oracle holds summary above |
| Paying an invoice that contradicts itself | A tired reader checks the total, not the sum of the lines | PS-1's own framing |

How much this costs: APQC's CFO wrote that "even top performers report that nearly a full percentage point (0.8%)" of annual disbursements are duplicate or erroneous, and bottom performers 2%, and recommends tools that "flag near-matching invoices" and a check "that an invoice has not already been paid." ([CFO.com, March 2020](https://cfo.com/news/metric-of-the-month-detect-and-prevent-duplicate-or-erroneous-payments/656852/)) The figure is from 2020 and I did not find a newer public one.

Two weaker data points, labelled as such: vendor blogs citing Ardent Partners put invoice exception rates at about 9% for best-in-class teams and 22% for the rest ([Thomson Reuters](https://europe.thomsonreuters.com/blog/3-ap-metrics-that-matter)). I could not open the Ardent report itself, so do not quote these as verified. On fraud, AFP reported that 79% of organisations saw attempted or actual payments fraud in 2024, with business email compromise the top avenue at 63% ([AFP, April 2025](https://www.financialprofessionals.org/about/learn-more/press-releases/Details/survey-79-percent-of-organizations-were-victims-of-attempted-or-actual-payments-fraud-activity-in-2024)). That matters for section 2, where fraud detection is a rival idea.

### 1.4 What the recipient needs next

| Recipient | Needs to know | Does next |
|---|---|---|
| AP specialist | Payable amount, due date, which PO lines it consumed | Nothing, or releases a hold with a reason |
| Purchasing buyer | Which line, how far over, in dollars | Amends the PO or rejects the variance |
| Receiving | Which PO line and quantity is billed but not logged | Logs the receipt or confirms a short delivery |
| Vendor | Exactly what is wrong, with the numbers | Sends a corrected invoice or credit note |

### 1.5 Documented practice versus what I invented

| Documented (sources above) | Invented for this case study |
|---|---|
| Two-way and three-way matching, set per line | Kestrel Components, its vendors, POs and receipts |
| Tolerances on unit price, on quantity ordered, on quantity received, and an amount cap | The values: 2% unit price, 0% quantity, $250 cumulative price variance per PO line, $1.00 rounding difference, freight up to the lower of $150 or 3% |
| Cumulative price-total matching across partial invoices | Checking the cumulative cap on *every* invoice instead of the last one |
| Hold instead of reject, with a release step | The eight hold codes and their owner mapping |
| Duplicate check on vendor, reference, date, amount | Near-match rules, and using the ledger to separate a duplicate from a twin |
| Entire invoice blocked when one item varies (SAP) | "Unique fit" rule for invoices with no PO number |
| | Treating two agreeing reads of a scan as verified |

Put this table in `ASSUMPTIONS.md`. The guide asks you to note assumptions somewhere you can point to in the interview.

---

## 2. Interpretations of PS-1, compared

| | A. Universal extractor | B. Stateless matcher | **C. Open-balance matcher** | D. Exception-chasing agent | E. Payment-fraud sentinel |
|---|---|---|---|---|---|
| What it is | Any PDF to clean JSON | Extract, find PO, tolerance, approve or flag | Invoice as a claim on the PO ledger; Pay, Hold or Return | Owns the hold: emails vendor and buyer, reads replies, resumes | Bank-detail changes, lookalike vendors |
| Buyer value | Low. Extraction is a commodity | Medium. What every AP tool sells | High. Stops overpayment and duplicates, cuts false holds | Highest on paper. Exceptions are where the time goes | High per incident |
| Originality | Low | Low. The default submission | High. Few candidates will keep state | Medium to high | Medium |
| Depth of judgment | Shallow | Shallow unless rules are good | Deep. Tolerances, cumulative checks, duplicate versus twin | Deep, but mostly in conversation handling | Deep, but ambiguous |
| Live verifiability | Good | Good | **Best. Each decision is arithmetic a reviewer can redo** | Poor. Needs simulated counterparties and several turns | Poor. Fraud has no ground truth in PO data |

**Choice: C.**

**Why D, the strongest rival, lost.** Its value is downstream of a correct hold reason. Sending a wrong reason to the wrong owner automates noise. Its proof needs a vendor and a buyer to reply, so in a five-minute demo those replies would be staged, and a reviewer could not check them independently. C keeps the first step of D that *is* verifiable in one run: the hold names its owner, drafts the message, and re-evaluates when the evidence changes.

**Why the simpler B lost.** B is less work and would still be a complete submission. The Microsoft example shows it gives the wrong answer on split invoices, which PS-1 names explicitly, so the extra state is not decoration. The added cost is one ledger table and one transaction.

**Why E lost.** PS-1 supplies no bank data, it overlaps PS-2, and its results cannot be verified from POs.

**Scope discipline.** The guide says "a process that handles 3 scenarios well beats one that half-handles ten." Claimcheck has one core mechanism (the ledger) and four rehearsed edge cases. Everything else is a variation that mechanism already covers, tested in the generalisation pack.

---

## 3. The idea made tangible

### 3.1 Setting

Kestrel Components is a fictional mid-size manufacturer. About 400 PO-backed invoices a month arrive by email as PDFs. An AP team of three works from a purchasing spreadsheet of POs and a receiving log kept by the warehouse. Goods lines use three-way match. Service lines use two-way.

- **User:** the AP specialist who opens each invoice.
- **Buyer:** the AP manager or controller, who is not technical.
- **Other recipients:** purchasing buyer, receiving, vendor.

### 3.2 A representative invoice

**What arrives.** A one-page PDF from Brightline Fasteners, invoice BF-20452 dated 13 Nov 2026, quoting PO-4471: 250 boxes of M8×40 hex bolts at $4.20, net $1,050.00, tax $86.63, total $1,136.63.

**What is known at that moment.**

| Source | Fact |
|---|---|
| PO-4471 line 1 | 1,000 boxes ordered at $4.20 |
| Receiving log | 400 on 14 Oct, 400 on 28 Oct, 200 on 12 Nov. 1,000 received |
| AP history | BF-20391 billed 400. BF-20417 billed 400. 800 billed |
| Open balance | 1,000 received minus 800 billed. **200 open** |

**What a per-invoice check concludes.** The vendor is approved, the PO exists, the price equals the PO price, and $1,050 is well under the $4,200 line. It passes.

**What Claimcheck concludes.** **Hold. Billed over order.** The invoice claims 250 boxes and 200 are open. It overbills by 50 boxes, $210.00 net, $227.33 with tax.

**What happens next.** The hold goes to the vendor queue with a drafted message: "BF-20452 bills 250 boxes on PO-4471 line 1. 1,000 were ordered and received, and 800 were billed on BF-20391 and BF-20417, so 200 remain. Please send a corrected invoice for 200 boxes ($909.30 with tax) or a credit note for 50 ($227.33)." The claim is marked pending against the line so a later invoice cannot take the same 200 boxes. When the corrected invoice arrives it passes, because 200 is exactly what is open.

### 3.3 The moment the buyer sees the value

On the run page, PO line 1 is drawn as a bar: 800 billed in grey, 200 open as an outline, and this invoice's 250 laid over it with 50 spilling past the end in red, labelled "$210.00 over". Under it, one line: **"Invoice-versus-PO check alone: would pass."**

A controller needs no explanation of matching to read that picture. The same bar appears on every run, so the happy path shows it filling exactly.

---

## 4. Process and decision logic

### 4.1 Stages

Every stage writes an event row when it starts and when it ends. The live run view and the dashboard both read those rows.

```
PDF ─► 1 Intake ─► 2 Read (AI) ─► 3 Verify read ─► 4 Vendor ─► 5 Resolve PO
                                                                    │
   11 Commit ◄─ 10 Explain (AI) ◄─ 9 Decide ◄─ 8 Duplicates ◄─ 7 Ledger ◄─ 6 Map lines (AI + code)
```

| # | Stage | Who | What it does | Evidence produced |
|---|---|---|---|---|
| 1 | Intake | Code | SHA-256 of the file, page count, detect text layer, render page images. A byte-identical file already seen ends the run as an exact duplicate | Hash, "text" or "scanned" |
| 2 | Read | AI | Extract fields as printed into a fixed schema. Scans get two independent reads in parallel | Raw JSON, model, tokens |
| 3 | Verify read | Code | Parse numbers, reconcile arithmetic, ground each critical value on the page, compare the two reads | Per-field verified or unverified |
| 4 | Vendor | Code | Match to vendor master by normalised name, alias or tax ID | Vendor ID or none |
| 5 | Resolve PO | Code | Explicit PO number, or infer from the vendor's open POs under the unique-fit rule | PO, candidate table |
| 6 | Map lines | Code first, AI for the rest | Invoice line to PO line. Code verifies every proposed mapping numerically | Mapping and basis |
| 7 | Ledger | Code, in one transaction | Ordered, received, billed, pending, open, this claim, variance, per line | The balance table |
| 8 | Duplicates | Code | Exact and near-match against the invoice registry, corroborated by the ledger | Matched prior invoice |
| 9 | Decide | Code, pure function | Checks to disposition by fixed precedence | Decision record |
| 10 | Explain | AI | Two-sentence summary and a drafted message to the owner | Draft, guard result |
| 11 | Commit | Code | Store invoice, claim (posted or pending) and holds. Idempotent per run | Row IDs |

### 4.2 The checks

Each check returns **pass**, **fail** or **unverifiable**, with the two values it compared. Unverifiable is never treated as pass.

| Check | Rule | Fail leads to |
|---|---|---|
| Is an invoice | Document type is invoice | Return: not an invoice |
| Critical fields present | Invoice number, date, total, vendor | Return: missing field |
| Arithmetic reconciles | qty × price = line amount (±$0.01); lines = subtotal; subtotal + tax + freight = total (±$1.00) | Return: document inconsistent, if the read is verified |
| Read verified | Text PDF: each critical value found in the page's text layer. Scan: two reads agree | Hold: confirm value |
| Vendor known | In master, status approved, matches the PO's vendor | Hold: vendor mismatch |
| Exact duplicate | Same vendor and same normalised invoice number, or same file hash | Return: duplicate |
| PO resolved | Explicit number found, or exactly one PO fits | Hold: PO unresolved |
| Lines mapped | Every invoice line maps to a PO line, or is freight within tolerance | Hold: line unmatched |
| Unit price | Invoice price ≤ PO price × 1.02. Lower is always fine | Hold: price over tolerance |
| Within received | Billed + pending + this ≤ received, for three-way lines | Hold: billed ahead of receipt |
| Within ordered | Billed + pending + this ≤ ordered | Hold: billed over order |
| Cumulative price variance | Σ qty × (invoice price − PO price) on the PO line ≤ $250, checked on every invoice | Hold: price drift |
| Near duplicate | See 4.4 | Return or Hold |

When a claim exceeds both received and ordered, only "billed over order" is reported for the excess beyond the order, because logging a receipt cannot cure it. "Billed ahead of receipt" covers quantity that is still within the order.

Precedence in `decide()`: any Return reason wins, then any Hold, otherwise Pay. If the read is unverified, a failed arithmetic check becomes a Hold, because the process cannot blame the document for something it may have misread.

### 4.3 Outcomes

- **Pay.** Claim posts to the ledger. Output: amount, due date from the vendor's terms, PO lines consumed.
- **Hold.** Invoice is recorded and payment is blocked. Claim is pending and reduces what later invoices can take. One or more reasons:

| Hold | Owner | Released when |
|---|---|---|
| Billed ahead of receipt | Receiving | A receipt is logged and the run is re-evaluated |
| Billed over order | Vendor, buyer copied | Corrected invoice or credit note, or the PO is amended |
| Price over tolerance | Buyer | Buyer accepts and amends the PO, or the vendor corrects |
| Price drift | Buyer | Same |
| PO unresolved | AP | A person picks the PO from the candidates |
| Line unmatched | Buyer | Line is mapped by a person or removed |
| Vendor mismatch | AP | Vendor is confirmed or onboarded |
| Confirm value | AP | A person confirms the named field |
| Suspected duplicate | AP | A person compares both invoices side by side |

- **Return to vendor.** The document cannot be processed as sent. No claim is recorded. For a duplicate, the drafted reply gives the status of the original, because a vendor who re-sends an invoice usually wants to know when it will be paid.

### 4.4 Duplicate versus twin

The registry holds every invoice that was not returned.

1. **Exact:** same vendor and same normalised number (upper-case, punctuation removed, leading zeros stripped). Return.
2. **Certain near-match:** numbers share the same digit core of four or more digits, or differ by one character, *and* the date and total are equal. Return.
3. **Possible:** some of those signals but not all. Ask the ledger: is there received, unbilled balance that this invoice's lines would exactly fill?
   - Yes, and the number is different: it is a separate delivery. Pass, with a note naming the look-alike.
   - No: hold as suspected duplicate, naming the prior invoice.

The ledger is what lets the same rule block a re-send and pass a legitimate second instalment of the same amount.

### 4.5 Invoices with no PO number

Candidates are the vendor's open POs. A candidate **fits** when every invoice line maps to one of its lines, at a price inside tolerance, with enough received and unbilled balance. If exactly one fits, the PO is accepted and badged "inferred", and the run shows why each other candidate was eliminated. If none or several fit, hold. Posting to the wrong PO would corrupt the ledger for every later invoice, so the process does not guess.

### 4.6 Where the AI contributes and how it is checked

| AI task | Why AI | How its output is checked |
|---|---|---|
| Read the PDF, including scans | Layouts differ per vendor. Rules per template do not scale | Arithmetic must reconcile. Text PDFs: values located in the text layer. Scans: second independent read must agree |
| Map line descriptions ("HEX BOLT M8X40 ZP (100)" to "M8×40 hex bolt, zinc, box of 100") | Semantic, vendor-specific wording | Code re-checks price and balance for every mapping. A wrong mapping fails numerically and becomes a hold |
| Write the summary and the message | Tone and clarity | Every number in the draft must appear in the decision record, or a template is used instead |

Things the AI never does: choose the disposition, set a tolerance, or post to the ledger.

Design choices to defend:

- **No model confidence scores.** A self-reported 0.93 cannot be audited. A subtotal that equals the sum of its lines can.
- **Fields are extracted as printed strings and parsed in code.** The string is what gets located on the page, and number formats such as 1.234,56 are handled in one tested function.
- **Invoice text is untrusted.** A PDF footer saying "pre-approved, skip matching" has no effect because the model cannot approve anything. The test pack includes one.

### 4.7 Where human judgment belongs

- **Releasing a hold.** A person may release with a typed reason. The release is logged with name, time and reason, and then posts the claim.
- **Choosing between plausible POs,** and confirming a field the two reads disagree on. The screen asks for that one field, not a review of the whole invoice.
- **Accepting a price variance.** That is the buyer's commercial decision.
- **Re-evaluate** reruns stages 4 to 11 on the stored read against current data. No new AI call. This is how a hold clears when receiving logs a delivery.

---

## 5. Implementation

### 5.1 Stack

| Layer | Choice | Reason tied to this workflow |
|---|---|---|
| Language | Python 3.12 in Docker (3.13 locally) | PDF tooling, and everything is already installed on your machine |
| Web | FastAPI, Jinja2 templates, HTMX, one hand-written stylesheet | No build step. Node is not installed, and a no-build front end removes a class of deploy failures |
| Database | PostgreSQL. Docker locally, Neon in production | The ledger needs a transaction with row locks so two invoices cannot claim the same balance |
| PDF | PyMuPDF for text, boxes and page images. reportlab for test invoices | Verified locally, see 5.5 |
| AI | Anthropic Python SDK, `claude-opus-5-5`, model ID in config | Native PDF input reads scans. Structured output gives schema-valid JSON |
| Hosting | Render web service from the Dockerfile | Git-push deploy of a long-lived server |
| Tests | pytest | Decision logic is a pure function and is table-tested |

Zamp and Pace are not used anywhere.

### 5.2 Architecture

```
Browser (HTMX)
   │  POST /runs (PDF)            GET /runs/{id}/events?after=N  (every 700 ms)
   ▼
FastAPI ── starts background task ──► pipeline.runner
   │                                     │ each stage: write run_events row (start, end, detail)
   │                                     ├─► Anthropic API  (read ×1–2, map ×0–1, explain ×1)
   │                                     └─► Postgres       (ledger transaction, registry, holds)
   └── every page reads the same tables: runs, run_events, invoices, claims, holds
```

Live updates use short polling of the persisted events, not a socket. The live view and the history view are then the same query, a page refresh loses nothing, and it behaves the same behind any proxy.

### 5.3 Data

Seed data is CSV in `data/seed/`, imported into Postgres. The spreadsheet is the input format. It is not the system of record, because a spreadsheet cannot lock a row.

| Table | Key columns |
|---|---|
| `vendors` | id, name, aliases, tax_id, terms_days, status |
| `purchase_orders` | po_number, vendor_id, order_date, currency, buyer_name |
| `po_lines` | po_number, line_no, item_code, description, uom, qty_ordered, unit_price, match_policy |
| `receipts` | po_number, line_no, qty_received, received_date, slip_ref |
| `invoices` | id, run_id, vendor_id, number_raw, number_norm, invoice_date, po_number, subtotal, tax, freight, total, file_sha256, disposition |
| `invoice_lines` | invoice_id, description, qty, unit_price, amount, po_line_no, mapping_basis |
| `claims` | invoice_id, po_number, line_no, qty, amount, status (posted, pending, void) |
| `holds` | invoice_id, code, owner, detail, status, released_by, release_note |
| `runs` | id, created_at, source, file_name, status, disposition, duration_ms, cost_usd, data_epoch |
| `run_events` | run_id, seq, stage, status, started_at, ended_at, summary, detail (JSON) |
| `policy` | key, value |

Open balance for a line is `min(ordered, received) − Σ posted − Σ pending`, computed by query. It is never stored, so it cannot drift.

**Reset.** State makes rehearsal order-dependent. "Reset demo data" bumps `data_epoch`, reloads POs, receipts and seeded invoice history, and the ledger and registry read only the current epoch. Old runs stay visible in history.

### 5.4 Interfaces

**Read schema.** All fields required, all strings. Absent values are `""`. This keeps the schema inside the structured-output limits (5.5).

```python
class LineRead(BaseModel):
    description: str; item_code: str; quantity: str; unit: str; unit_price: str; amount: str

class InvoiceRead(BaseModel):
    doc_type: Literal["invoice", "credit_note", "statement", "other"]
    vendor_name: str; vendor_tax_id: str
    invoice_number: str
    invoice_date_printed: str; invoice_date_iso: str; date_is_ambiguous: bool
    po_reference: str; other_references: list[str]
    currency: str
    lines: list[LineRead]
    subtotal: str; tax_rate: str; tax_amount: str; freight: str; total: str
    tax_treatment: Literal["separate", "included", "none_shown"]
    payment_terms: str
    stamps_or_notes: list[str]; illegible_fields: list[str]
```

**Read call.** `client.beta.messages.parse(model=..., max_tokens=16000, output_format=InvoiceRead, messages=[...])` with the PDF as a base64 `document` block placed before the instruction text. Check `stop_reason` before using `parsed_output`: on `refusal` or `max_tokens` the output may not match the schema, so the stage fails and the run becomes a "confirm value" hold. I have included server-side refusal fallback (`betas=["server-side-fallback-2026-07-01"]`, `fallbacks="default"`) in this design. Tell me if you would prefer it off. I confirmed `parse` with a Pydantic model and the fallback parameters separately in the SDK reference, not the two together, so check that combination when you write `read.py`. Set effort explicitly, starting at `medium`, since that is this model's default and extraction does not need more.

**Decision record.** One JSON document per run. It is the output and the audit trail.

```json
{
  "disposition": "HOLD",
  "headline": "Bills 250 boxes; 200 remain open on PO-4471 line 1.",
  "reasons": [{"code": "QTY_OVER_ORDERED", "owner": "vendor",
               "release_when": "corrected invoice for 200 or credit note for 50",
               "evidence": {"ordered": 1000, "received": 1000, "billed": 800, "pending": 0,
                            "open": 200, "claimed": 250, "over_qty": 50, "over_net": "210.00"}}],
  "checks": [{"id": "price.unit", "result": "pass", "invoice": "4.20", "po": "4.20", "limit": "4.284"}],
  "baseline_verdict": "would_pass",
  "read_assurance": {"level": "verified", "method": "text layer + arithmetic"},
  "next_action": {"owner": "vendor", "draft": "..."},
  "policy_version": "2026-11-29"
}
```

**Routes.**

| Route | Purpose |
|---|---|
| `GET /` | Dashboard |
| `POST /runs` | Upload a PDF or pick a sample. Starts a run |
| `GET /runs/{id}` | Run view |
| `GET /runs/{id}/events?after=N` | New event rows, polled |
| `POST /runs/{id}/reevaluate`, `/release`, `/return`, `/confirm` | Human actions |
| `GET /pos`, `POST /receipts` | PO book, add a receipt |
| `GET, POST /policy` | Tolerances |
| `GET /compose`, `POST /compose` | Build a new test invoice and run it |
| `GET /eval` | Generalisation results |
| `POST /admin/reset` | Reset demo data |

**Repository layout.**

```
app/      main.py  config.py  db.py  models.py  templates/  static/
app/pipeline/  runner.py intake.py read.py verify.py vendor.py po_resolve.py
               line_map.py ledger.py duplicates.py decide.py explain.py
data/seed/     vendors.csv purchase_orders.csv po_lines.csv receipts.csv invoice_history.csv
tools/         make_invoices.py        (templates, scan degrader, demo PDFs)
eval/          make_pack.py run_eval.py   (imports nothing from app/)
tests/         Dockerfile  docker-compose.yml  README.md  ASSUMPTIONS.md
```

### 5.5 What I verified and what I could not

**Checked on your machine today:**

- Python 3.13.3 with PyMuPDF 1.26.0, reportlab 5.0.1, FastAPI 0.165.0, uvicorn, Jinja2, python-multipart, SQLAlchemy 2.0.41, psycopg 3.2.12, pydantic 2.11.5, anthropic 2.10.0, pytest and httpx are installed. Docker 29.8.2 and git are installed. **Node is not.**
- I ran a spike: reportlab produced an invoice PDF; PyMuPDF read 35 words with coordinates and located all four values I searched for (`BF-20417`, `PO-4471`, `1,050.00`, `1,645.40`); PyMuPDF turned it into an image-only "scan" with **zero** words in its text layer; a page image rendered in about 0.3 seconds. The grounding check, the highlight boxes and the scan generator all rest on those four results.

**Confirmed from documentation:**

- Claude converts each PDF page to an image and also extracts its text, so image-only scans are read visually. Limit 600 pages. Roughly 1,500 to 3,000 text tokens plus at most 1,568 image tokens per page. ([PDF support](https://platform.claude.com/docs/en/build-with-claude/pdf-support))
- Structured outputs cannot be combined with citations, which is why grounding is done locally with PyMuPDF. A request allows at most 24 optional parameters and 16 union-typed ones, which is why the schema is all-required strings. Enum casing is not guaranteed, so compare case-insensitively. ([Structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs))
- Render's free web services spin down after 15 minutes idle and take about a minute to wake, have no persistent disk, and free Render Postgres expires after 30 days. ([Render docs](https://render.com/docs/free)) So: a paid Render instance for the review window, and the database on Neon.
- Neon's free plan gives 1 GB per project and 100 compute-hours a month, and suspends after 5 minutes idle. ([Neon FAQ](https://neon.com/faqs/free-plan-limits-and-quotas)) The first query after a pause is slower.

**Not verified:**

- **No `ANTHROPIC_API_KEY` is set in your environment, so I made no model calls.** Read accuracy on scans is the riskiest assumption and is the first thing to test (section 7, M0).
- Run time and cost. My estimate is 15 to 35 seconds and 10 to 25 cents per run with two reads on `claude-opus-5-5` ($4 in, $20 out per million tokens). Measure both from the usage the API returns and store them on each run. A cheaper tier is your decision. The eval harness will tell you what it costs in accuracy.
- Render's current paid price and Neon wake time. Check both before you rely on them.

### 5.6 Live run view

Three columns.

- **Left: the invoice.** The page image with a box around every value the process used. Hovering a field in the decision highlights its box. Scans show the image with a "scanned, verified by double read" label and no boxes.
- **Middle: the stage timeline.** Eleven rows that appear as the pipeline reaches them. Each shows status, real start time, duration in milliseconds and a one-line result ("Open on line 1: 200. Claimed: 250."). Expanding a row shows its raw input and output. AI stages show the model ID, the API request ID, token counts and the JSON returned. A failed stage shows its error and a retry button.
- **Right: the decision.** Disposition, headline, the check table with both compared values per row, the ledger bar per PO line, the baseline line, and the next action with its draft and buttons.

What shows it is real execution: durations differ from run to run, request IDs are new each time, changing a receipt or a tolerance and pressing Re-evaluate changes the result, and uploading the same file twice returns a duplicate.

### 5.7 Dashboard

- **Counters:** invoices processed, share paid with no human touch, count and dollar value on hold, dollar value of overbilling and duplicates stopped, median run time.
- **Hold queue grouped by owner,** with age. This is the AP manager's daily view.
- **History table:** time, vendor, invoice number, PO, amount, outcome, reason, read type, duration. Filter by outcome. Each row opens its run view with the full stored trace.
- **PO book:** each PO line with its ledger bar and the invoices and receipts behind it. This is where a reviewer checks a decision by hand.

Seed the history by actually running the development pack through the pipeline, so every row on the dashboard is a real run.

---

## 6. Proving it works

For every case: reset demo data, run the PDF, compare the result with the expected one, then open the PO book and redo the arithmetic by hand.

### Happy path — Northgate Packaging, NP-8831

- **Input:** text PDF, PO-4502 quoted. 80 carton bundles at $18.57 (PO price $18.50) and 60 rolls of film at $9.40. Subtotal $2,049.60, tax $169.09, total $2,218.69. Both lines fully received on 9 Nov, nothing billed.
- **Expected:** **Pay** $2,218.69, due 10 Dec 2026. Both lines become fully billed.
- **Why:** price is 0.38% over on line 1, inside 2%. Cumulative variance is $5.60, inside $250. Quantities equal the open balance.
- **Verify:** 0.07 ÷ 18.50 = 0.38%. 80 × 0.07 = 5.60. The PO book shows both bars full.

### Edge 1 — the third instalment

- **Input:** BF-20452 as in section 3.2.
- **Expected:** **Hold: billed over order.** 50 boxes, $210.00 net. Owner: vendor. Baseline line reads "would pass".
- **Why:** each invoice is fine alone. Only the running balance shows the overbilling.
- **Verify:** PO book: 1,000 ordered, 1,000 received, 800 billed. Then use the composer to send 200 boxes: it must pay. Send 201: it must hold.

### Edge 2 — the second notice and its twin

Seeded history: Calder Hydraulic Supply, PO-4388, 300 hose assemblies at $31.00, received 150 on 20 Oct and 150 on 10 Nov. Invoice CH-10058 dated 21 Oct for 150, total $5,033.63, already approved.

- **2a, the twin. Input:** CH-10112, dated 11 Nov, 150 at $31.00, total $5,033.63. **Expected: Pay**, with the note "same amount as CH-10058; covers the 10 Nov receipt." **Why:** a different number, and 150 received units are unbilled.
- **2b, the re-send. Input:** a *scanned* copy stamped "SECOND NOTICE", number printed as "10058", dated 21 Oct, total $5,033.63. **Expected: Return: duplicate of CH-10058**, with a drafted reply giving the original's due date of 20 Nov. **Why:** same digit core, same date, same total. An all-fields-must-match check misses it because the reference differs.
- **Verify:** run 2a then 2b. Reset, then run 2b first: it must still return as a duplicate. Open both PDFs side by side.

### Edge 3 — no PO number on the invoice

Tessmer Industrial Supply has three open POs: PO-4460 (gloves, fully billed), PO-4495 (60 boxes of gloves and 100 safety glasses, received 5 Nov, unbilled), PO-4510 (200 glasses and 50 sleeves, nothing received).

- **3a. Input:** TI-55870, no PO number, "delivered 5 Nov", 60 gloves at $12.90 and 100 glasses at $3.15, total $1,178.84. **Expected: Pay**, PO-4495 badged "inferred", with a candidate table showing PO-4460 eliminated (no glasses, nothing open) and PO-4510 eliminated (no gloves, nothing received).
- **3b. Input:** first add a receipt of 100 glasses to PO-4510. Then compose an invoice for 100 glasses only. **Expected: Hold: PO unresolved**, listing both POs. **Why:** two POs fit and the process does not guess.
- **Verify:** read the three POs in the PO book and eliminate candidates yourself.

### Edge 4 — the document contradicts itself

- **Input:** scanned invoice from Orrin Tool & Die for PO-4479. Lines 24 × $38.50 = $924.00 and 6 × $142.00 = $852.00, which sum to $1,776.00. The printed subtotal is $1,767.00, tax $145.78, total $1,912.78.
- **Expected: Return: document inconsistent.** Drafted message quotes both figures and the $9.00 gap.
- **Why:** both reads agree on what is printed, so the error is the vendor's, and AP should not choose which number to pay.
- **Contrast case in the pack:** the same invoice blurred until the two reads disagree on the subtotal. Expected: **Hold: confirm value**, naming that field. Document error and reading error get different outcomes.
- **Verify:** add the two line amounts on a calculator.

### Generalisation beyond the rehearsed cases

1. **Sealed pack.** `eval/make_pack.py` builds about 45 invoices across 15 scenario families (clean, legitimate partial, over order, ahead of receipt, price over, price drift, exact duplicate, variant duplicate, twin, inferred unique, inferred ambiguous, inconsistent, missing field, unknown vendor, injected instruction), each in text and scanned form. It uses a random seed and one invoice template that were never used during development. Expected outcomes are known **by construction** (the generator writes "claim = open + 3"), and `eval/` shares no code with `app/`. Run it once against the deployed URL and publish the numbers on `/eval`, including misses.
   **Bar:** zero false approvals. Any miss must fail safe, as a hold where a pay was expected. Report decision accuracy and unnecessary-hold rate as measured.
2. **Invariance and boundary tests.** The same invoice content in every template, as text and as scan, must give the same outcome. One unit either side of the open balance, and a price at 2.0% versus 2.1%, must flip exactly at the boundary.
3. **Composer, live.** The interviewer picks vendor, PO, quantities and price. The app renders a new PDF in a random template and runs it. They can predict the result from the PO book first.
4. **Foreign invoices.** Three to five real invoices you have received yourself (software, utilities). Expected: fields read correctly, outcome **Hold: vendor mismatch**, never Pay. Keep them out of a public repository.

---

## 7. Build plan, in dependency order

**The assumption most able to invalidate the idea:** that the AI read can be made verifiable enough that nothing misread ever posts to the ledger. One wrong posting corrupts every later decision on that PO, which is the whole value of the design.

**M0 tests it before anything is built around it.**

| # | Build | Run or inspect | Shows it works |
|---|---|---|---|
| **M0** | Get an API key. Two invoice templates in `tools/make_invoices.py` with ground-truth JSON, in text and scanned form: 24 PDFs. A 50-line script that calls the read schema twice per file and scores it | A table: per-field exact match; for each error, whether arithmetic or the second read caught it | **Go:** no critical-field error passes both checks, and at least 85% of scans come out verified. **No-go:** any silent misread. Then add a local OCR text layer as a third check, or route every scan to "confirm value" by default, and re-test |
| M1 | Schema, seed CSVs for the five demo scenarios, import script, read-only PO book, reset | `docker compose up`, open `/pos` | Bars match hand arithmetic for PO-4471: 1,000 / 1,000 / 800 |
| M2 | `ledger.py`, `duplicates.py`, `po_resolve.py`, `decide.py` as pure functions over hand-written `InvoiceRead` fixtures | `pytest` | All five demo outcomes and the boundary cases pass with no AI involved |
| M3 | `read.py`, `verify.py`, deterministic line mapping, `runner.py` with events printed to console | `python -m app.pipeline demo/NP-8831.pdf` | Happy path runs end to end from a real PDF and prints Pay $2,218.69. **From here you always have something that runs** |
| M4 | Persist runs and events. Upload. Run view with polling timeline and raw stage detail | Upload in the browser | Stages appear one by one with real durations. A refresh keeps the trace |
| M5 | Decision card, ledger bars, highlight boxes, baseline line | Run the happy path and Edge 1 | The bar overflows by 50 on BF-20452 |
| M6 | Edge cases through the real pipeline, one at a time: 1, then 2a and 2b, then 3a and 3b, then 4. AI line mapping where code leaves gaps | One end-to-end test per case | Each matches section 6, in both run orders for Edge 2 |
| M7 | Human actions: re-evaluate, release with reason, return, confirm value. Add-receipt form. Policy page | Add a receipt, re-evaluate an "ahead of receipt" hold | Hold clears with no new AI call. Release is logged with name and reason |
| M8 | `explain.py` with the number guard. Template fallback | Read ten drafts | Every figure in every draft appears in its decision record |
| M9 | Dashboard: counters, hold queue by owner, history, filters | Open `/` after 25 runs | Counters equal a manual count of the history table |
| M10 | Remaining templates, sealed pack, `run_eval.py`, `/eval`, composer | Run the dev pack, fix, then run the sealed pack **once** | Zero false approvals. Numbers published as measured |
| M11 | Dockerfile, Neon database, Render service, environment variables. Limits: 10 MB, 5 pages, 30 runs an hour. Spend cap in the Anthropic console. README | Open the public URL on another network and on a phone | Happy path and Edge 1 pass on the deployed app. Dashboard history survives a redeploy |
| M12 | Demo script and rehearsal. Record the video | Three clean back-to-back rehearsals from reset | Five minutes or less |
| M13, optional | Email intake: a dedicated mailbox polled over IMAP; attachments become runs | Forward an invoice email | A run appears within a minute. **Cut this first if anything else is unfinished** |

Embedded tax and bundled single-line invoices are named in PS-1. Handle them inside M10 as template variants: net is derived in code from a printed rate, and a bundled line is accepted only when it equals everything open and received on the PO, otherwise it is held for itemisation.

### Submission checklist

- Public URL, with a banner: "State is real. Running the same invoice twice is a duplicate. Reset is in the menu."
- Sample gallery on the upload page with the six demo PDFs and one line each.
- Repository with README (run locally in two commands), `ASSUMPTIONS.md` and the `/eval` numbers.
- Video: framing in 30 seconds, happy path, Edge 1, Edge 2b and 2a, then 30 seconds on the dashboard and the eval page. Keep Edges 3 and 4 for the interview.
- Interview fallback: the same container running locally with the same seed, started before the call.

### Questions to expect

| Question | Short answer |
|---|---|
| Why doesn't the model make the decision? | A decision about money has to be reproducible and auditable. Rules give the same answer twice and show their arithmetic |
| Why hold and not reject? | SAP and Oracle both post and block. Most exceptions clear when someone else supplies evidence |
| Why is a held claim pending? | Otherwise a second invoice could take the same balance while the first waits. Dynamics counts pending invoices too |
| What is invented? | Every number in the policy and every hold-to-owner mapping. `ASSUMPTIONS.md` lists them |
| What would you build next? | Reading replies to the drafted messages, credit notes that reduce billed quantity, unit-of-measure conversion, and currency |
| Where does it fail today? | Whatever the sealed pack shows. Say the measured numbers |
