# Assumptions

What is documented practice, what is invented for this case study, and the implementation decisions made while building. Sources are in `PLAN.md`, section 1.

## Documented versus invented

| Documented practice | Invented for this case study |
|---|---|
| Two-way and three-way matching, set per line (Microsoft Dynamics 365, Oracle) | Kestrel Components, its seven vendors, twelve POs, receipts and invoice history |
| Tolerances on unit price, on quantity ordered, on quantity received, and an amount cap (Oracle) | The values: 2% unit price, 0% quantity, $250 cumulative price variance per PO line, $1.00 rounding, $0.01 line arithmetic, freight up to the lower of $150 or 3% |
| Cumulative price-total matching across partial invoices (Dynamics) | Checking the cumulative cap on **every** invoice instead of only the last one |
| Hold instead of reject, with a separate release step (SAP, Oracle) | The hold codes and their owner mapping |
| Duplicate check on vendor, reference, date and amount (SAP) | Near-match rules, and using the ledger to separate a duplicate from a twin |
| Invoice quantity is checked against the *open* quantity (SAP) | The "unique fit" rule for invoices with no PO number |
| | Treating two agreeing reads of a scan as verified |
| | Sales tax of 8.25% on every invoice, and net 30/45 terms |

## Decisions made while building

**Data and state**

- **SQLite when `DATABASE_URL` is unset.** The plan specifies Postgres (Docker locally, Neon in production). Postgres is still the production path; SQLite lets the app start with zero setup. On Postgres the commit locks the PO-line rows (`SELECT … FOR UPDATE`); on SQLite a process lock serialises commits.
- **Open balance is never stored.** It is `min(ordered, received) − posted − pending` for goods lines and `ordered − posted − pending` for two-way service lines, computed by query each time.
- **Reset creates a new data epoch.** Vendors, POs, receipts and the seeded history are re-imported; earlier runs stay visible, marked with their epoch, and cannot be acted on.
- **The commit re-checks under the lock**: the balances on the touched lines, the file hash, and the duplicate registry. If another run changed any of them, the decision is recomputed before anything is written. This closes a gap where two near-identical invoices running at the same moment could both pass the duplicate check.

**Reading**

- **A local text-layer reader runs when no API key is set.** It is a geometry parser (rows, cells, label beside or below, line table found from its header row) and produces the same all-string schema as the model, so verification treats both alike. It cannot read scans: without the AI reader a scan holds as "confirm value". Every run records which reader produced it.
- **Two reads of a scan use two prompt orders** (top-down and bottom-up) to make them less correlated. Sampling parameters are not available on this model.
- **Grounding is word-sequence matching** on the text layer, not substring search, so a short value such as "6" is not grounded by the "6" inside "(260) 555-0117". Line quantities and prices are looked for on the row of the line's amount.
- **Server-side refusal fallback is on** (`server-side-fallback-2026-07-01`, `fallbacks="default"`). If the account rejects it, the call retries once without it. A refusal or `max_tokens` stop fails the read and the invoice holds.

**Deciding**

- **The cumulative price variance sums only overcharges.** An invoice below the PO price does not earn headroom for a later overcharge.
- **"Possible" duplicate signals** are a similar number (same digit core of 4+ digits, or one character apart) or the same total. A possible match passes with a note only if the invoice fits received, unbilled balance; otherwise it holds as a suspected duplicate.
- **A corrected invoice with the same number replaces a held one.** Its pending claim stops counting and the held invoice is marked superseded. This is what makes "send a corrected invoice for 200" pay. Against a paid or released invoice, the same number is an exact duplicate.
- **Credit notes hold** ("credit note: apply by hand") instead of being returned as "not an invoice". Returning a credit note the vendor was asked for would be wrong; applying credits automatically is listed as next work.
- **A bundled line never posts on its amount alone** (changed after review). A single line priced at the whole open value of two or more PO lines is judged as a bundle first. It posts only if the line names the PO, one of its packing slips, or the goods on every open line, or if the buyer confirms the proposed allocation. A $2,044 consulting charge that happens to equal $2,044 of open cartons and film holds for the buyer.
- **A near-duplicate is "certain" only when the PO and billed lines also agree** (changed after review). If number, date and total match but the PO or the lines differ, the evidence conflicts. The invoice holds for AP with both records side by side, instead of being returned.
- **Freight is recognised from freight wording only** ("Freight", "Shipping", "Delivery charge"). A goods line that mentions a delivery ("Delivery RS-9020 complete") is not treated as freight.
- **A correction keeps its commercial terms.** "Send a corrected invoice" opens the composer with the original number and date, and shows every change against the held invoice as you type. A new date or price is marked as a change of terms, and the decision lists what changed.
- **A safety net in `decide()`** refuses to Pay while any required check is not a pass, even if no specific reason was raised.
- **Re-evaluation reuses stages 1 and 2** (no new AI call) and recomputes stages 3 to 11. Stage 3 is deterministic code, and it has to rerun so a confirmed value takes effect.
- **Release is not offered** while a hold is "PO unresolved", "line unmatched" or "confirm value". For those the person picks the PO, maps the line or confirms the value instead, because there is no correct claim to post yet.

**Product and interface**

- **"Overpayment prevented" counts each obligation once.** A duplicate stops one extra payment of the original invoice. Sending the same invoice again stops nothing new, so repeat attempts are counted separately, not as more money. Approved invoices are labelled "approved for payment", because payment itself happens later.
- **Vanilla JavaScript instead of HTMX.** It has the same reason the plan gave (no build step) and gave finer control of the live timeline.
- **Visual language after zamp.ai** (Geist and Geist Mono, near-white paper, ink type, black pill buttons, dotted rules, list-style scenario lines), with no Zamp name, logo or content. Geist is under the SIL Open Font License and is bundled.
- **Template patterns were removed on purpose**: no typewriter headline, decorative grid, endlessly looping animation, fade-in-on-scroll, count-up numbers, version badge, coloured initial avatars or glow effects. Monospace is used only for data such as invoice numbers, amounts and timestamps. Motion is kept where it shows state: a run's progress, and a claim landing on a balance, which plays once.
- **Rate limit of 30 runs an hour is per client IP.** The eval harness lifts it with an admin token.
- **The composer's ledger preview is arithmetic only.** It is labelled as such. The pipeline decides, and also checks the read, duplicates, vendor and PO.

## Measured and not yet measured

- **The model path has now been run** (3 Dec 2026): reads with structured output, two independent reads of a scan, server-side refusal fallbacks, effort settings and the drafted messages all work against the live API. In the 11 seeded runs every message was drafted by the model, and every draft passed the number guard.
- **M0 is GO**: 24 of 24 PDFs read exactly, no silent misreads, 12 of 12 scans verified, for $0.84. The set is generated invoices with moderate scan noise, so real vendor scans (faxes, photos, handwriting) are the next thing to test.
- **Development evaluation**: 50 of 51, with no false approvals or false returns. See the README for the one miss.
- **Not yet measured**: the held-out evaluation pack, real invoices from outside this case study, and the deployed app's speed and cost. The app has not been deployed.
