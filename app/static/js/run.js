/* Run view: polls persisted events, draws the stage timeline, then swaps in the decision. */
(() => {
  const R = window.CC_RUN;
  if (!R) return;
  const CC = window.CC;
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const stages = R.stages;
  const order = Object.fromEntries(stages.map((s, i) => [s.key, i]));
  const state = {}; // stage -> {start, end, status, summary, detail, duration}
  let lastSeq = 0;
  let open = new Set();
  let done = R.status === "done" || R.status === "error";

  const ingest = (evs) => {
    evs.forEach((e) => {
      lastSeq = Math.max(lastSeq, e.seq);
      const s = (state[e.stage] = state[e.stage] || {});
      if (e.phase === "start") { s.start = e.at; s.status = "running"; s.summary = e.summary || ""; }
      else { s.end = e.at; s.status = e.status; s.summary = e.summary; s.detail = e.detail; s.duration = e.duration_ms; if (!s.start) s.start = e.at; }
    });
  };

  const fmtMs = (ms) => (ms == null ? "" : ms < 1 ? ms.toFixed(2) + " ms" : ms < 1000 ? ms.toFixed(ms < 10 ? 1 : 0) + " ms" : (ms / 1000).toFixed(2) + " s");
  const clock = (iso) => (iso ? iso.slice(11, 23) : "");
  const icon = (st) => st === "ok" ? `<svg viewBox="0 0 10 10" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M2 5.2 4.2 7.3 8 3"/></svg>`
    : st === "fail" || st === "error" ? `<svg viewBox="0 0 10 10" stroke="currentColor" stroke-width="2.2"><path d="M3 3l4 4M7 3 3 7"/></svg>`
    : st === "warn" ? `<svg viewBox="0 0 10 10" fill="currentColor"><rect x="4.2" y="2" width="1.6" height="4" rx=".6"/><circle cx="5" cy="7.8" r="1"/></svg>`
    : st === "skip" ? `<svg viewBox="0 0 10 10" stroke="currentColor" stroke-width="2"><path d="M2.5 5h5"/></svg>` : "";

  /* ---------- stage detail renderers ---------- */
  const kv = (pairs) => `<dl class="kv">${pairs.filter((p) => p[1] !== undefined && p[1] !== null && p[1] !== "").map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join("")}</dl>`;
  const raw = (obj) => `<details><summary class="mono muted-2" style="font-size:11.5px;cursor:pointer;margin:6px 0">raw JSON</summary><pre class="json">${CC.prettyJSON(obj)}</pre></details>`;
  const money = (v) => (v == null || v === "" ? "—" : "$" + Number(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
  const num = (v) => (v == null || v === "" ? "—" : Number(v).toLocaleString(undefined, { maximumFractionDigits: 4 }));
  const RENDER = {
    intake: (d) => kv([["sha-256", `<span title="${esc(d.sha256)}">${esc((d.sha256 || "").slice(0, 24))}…</span>`], ["type", esc(d.read_type)], ["pages", esc(d.page_count)],
      ["size", d.size_bytes ? (d.size_bytes / 1024).toFixed(1) + " KB" : ""], ["words", esc((d.words_per_page || []).join(", "))],
      ["duplicate of", d.duplicate_of ? esc(d.duplicate_of.number) : ""], ["reused from", d.reused_from ? `<a href="/runs/${esc(d.reused_from)}">${esc(d.reused_from)}</a>` : ""]]),
    read: (d) => {
      const metas = d.metas || [];
      let h = metas.map((m, i) => kv([
        ["read", esc(m.variant ? `read ${m.variant}` : m.method || "")], ["model", esc(m.served_by || m.model || "local reader")],
        ["effort", esc(m.effort)], ["request id", esc(m.request_id)], ["tokens", m.input_tokens != null ? `${num(m.input_tokens)} in, ${num(m.output_tokens)} out` : ""],
        ["cost", m.cost_usd != null ? "$" + Number(m.cost_usd).toFixed(5) : ""], ["stop", esc(m.stop_reason)], ["time", fmtMs(m.duration_ms)],
        ["error", esc(m.error)]])).join("");
      if (d.reads && d.reads[0]) {
        const r = d.reads[0];
        h += `<table class="mini"><tr><th>Field</th><th>As printed</th></tr>${["vendor_name", "invoice_number", "invoice_date_printed", "po_reference", "subtotal", "tax_amount", "freight", "total"]
          .map((k) => `<tr><td>${k}</td><td>${esc(r[k]) || '<span class="muted-2">""</span>'}</td></tr>`).join("")}
          ${(r.lines || []).map((l, i) => `<tr><td>line ${i + 1}</td><td>${esc(l.description)}: ${esc(l.quantity)} × ${esc(l.unit_price)} = ${esc(l.amount)}</td></tr>`).join("")}
          ${(r.stamps_or_notes || []).length ? `<tr><td>notes</td><td>${esc(r.stamps_or_notes.join(" | "))}</td></tr>` : ""}</table>`;
      }
      return h + raw(d.reads || d);
    },
    verify: (d) => {
      const f = d.fields || {};
      let h = `<table class="mini"><tr><th>Value</th><th>Read</th><th>Status</th></tr>${Object.values(f).map((x) =>
        `<tr><td>${esc(x.label)}</td><td>${esc(x.value) || '<span class="muted-2">—</span>'}${x.alt != null ? `<br><span class="st unverified">other read: ${esc(x.alt)}</span>` : ""}</td><td><span class="st ${esc(x.status)}">${esc(x.status)}</span><br><span class="muted-2">${esc(x.method)}</span></td></tr>`).join("")}</table>`;
      h += `<table class="mini"><tr><th>Arithmetic</th><th>Printed</th><th>Computed</th></tr>${(d.checks || []).map((c) =>
        `<tr><td><span class="st ${esc(c.result)}">${esc(c.result)}</span> ${esc(c.label)}</td><td>${esc(c.invoice)}</td><td>${esc(c.po)}</td></tr>`).join("")}</table>`;
      return h + raw(d);
    },
    vendor: (d) => kv([["printed", esc(d.printed_name)], ["tax id", esc(d.printed_tax_id)], ["matched", d.vendor ? esc(`${d.vendor.name} (${d.vendor.id})`) : "none"],
      ["basis", esc(d.basis)], ["status", d.vendor ? esc(d.vendor.status) : ""], ["terms", d.vendor ? "net " + esc(d.vendor.terms_days) : ""], ["problem", esc(d.reason)]]) + raw(d),
    resolve_po: (d) => kv([["quoted", esc((d.quoted || []).join(", ") || "none")], ["resolved", esc(d.po_number || "—")], ["basis", esc(d.basis)], ["why", esc(d.reason)]]) +
      ((d.candidates || []).length ? `<table class="mini"><tr><th>Candidate</th><th>Result</th></tr>${d.candidates.map((c) =>
        `<tr><td>${esc(c.po)}</td><td><span class="st ${c.fits ? "pass" : "fail"}">${c.fits ? "fits" : "eliminated"}</span> ${esc((c.reasons || []).join("; "))}</td></tr>`).join("")}</table>` : "") + raw(d),
    map_lines: (d) => `<table class="mini"><tr><th>Invoice line</th><th>PO line</th><th>Basis</th></tr>${(d.mappings || []).map((m) =>
      `<tr><td>${esc(m.description)}</td><td>${m.po_line_no ? esc(m.po_line_no + ", " + m.po_description) : "none"}</td><td>${esc(m.basis)}${m.note ? "<br><span class='muted-2'>" + esc(m.note) + "</span>" : ""}</td></tr>`).join("")}</table>` +
      (d.ai ? kv([["model", esc(d.ai.served_by || d.ai.model)], ["request id", esc(d.ai.request_id)], ["tokens", d.ai.input_tokens != null ? `${num(d.ai.input_tokens)} in, ${num(d.ai.output_tokens)} out` : ""], ["reused", d.ai.reused ? "from the parent run" : ""]]) : "") + raw(d),
    ledger: (d) => `<table class="mini"><tr><th>Line</th><th>Ord</th><th>Rec</th><th>Billed</th><th>Pend</th><th>Open</th><th>This</th></tr>${(d.lines || []).map((l) =>
      `<tr><td>${esc(l.line_no)}</td><td>${num(l.ordered)}</td><td>${l.three_way ? num(l.received) : "n/a"}</td><td>${num(l.billed)}</td><td>${num(l.pending)}</td><td>${num(l.open)}</td><td>${num(l.claim)}</td></tr>`).join("")}</table>` +
      ((d.checks || []).length ? `<table class="mini">${d.checks.map((c) => `<tr><td><span class="st ${esc(c.result)}">${esc(c.result)}</span> ${esc(c.label)}</td><td>${esc(c.invoice)}<br><span class="muted-2">${esc(c.po)}</span></td></tr>`).join("")}</table>` : "") +
      (d.replaces ? `<p class="muted" style="font-size:12.5px">Replaces held ${esc(d.replaces)}: its pending claim is excluded.</p>` : "") + raw(d),
    duplicates: (d) => kv([["verdict", esc(d.verdict)], ["compared", esc(d.compared) + " invoice(s)"], ["look-alike", d.match ? esc(`${d.match.number}, ${d.match.date_fmt}, ${d.match.total_fmt}, ${d.match.status}`) : "none"],
      ["signals", esc((d.signals || []).join(", "))], ["replaces", d.replaces ? esc(d.replaces.number) : ""]]) + raw(d),
    decide: (d) => kv([["disposition", esc(d.disposition)], ["baseline", esc(d.baseline)], ["checks", esc(d.checks)]]) +
      ((d.reasons || []).length ? `<table class="mini">${d.reasons.map((r) => `<tr><td>${esc(r.code)}</td><td>${esc(r.owner)}</td><td>${esc(r.detail)}</td></tr>`).join("")}</table>` : ""),
    explain: (d) => kv([["method", esc(d.method)], ["owner", esc(d.owner_label)], ["number guard", (d.guard && d.guard.offending && d.guard.offending.length) ? "failed: " + esc(d.guard.offending.join(", ")) : "passed"],
      ["why", esc(d.reason)], ["model", d.ai ? esc(d.ai.served_by || d.ai.model) : ""], ["request id", d.ai ? esc(d.ai.request_id) : ""],
      ["tokens", d.ai && d.ai.input_tokens != null ? `${num(d.ai.input_tokens)} in, ${num(d.ai.output_tokens)} out` : ""]]) +
      `<div class="draft" style="margin-top:4px"><div class="subj">${esc(d.subject)}</div><div class="bodytxt">${esc(d.body)}</div></div>`,
    commit: (d) => kv([["invoice", esc(d.invoice_id)], ["claims", esc((d.claims || []).map((c) => `${c.po} L${c.line_no} ${num(c.qty)} ${c.status}`).join("; ") || "none")],
      ["holds", esc((d.holds || []).join(", ") || "none")], ["recomputed", d.recomputed ? "yes: the ledger changed during the run" : "no: ledger unchanged under lock"]]),
    error: (d) => `<pre class="json">${esc(d.traceback || JSON.stringify(d, null, 2))}</pre>`,
  };

  /* ---------- timeline ---------- */
  const tl = $("#timeline");
  const draw = () => {
    const keys = Object.keys(state).sort((a, b) => (order[a] ?? 99) - (order[b] ?? 99));
    tl.innerHTML = keys.map((k) => {
      const s = state[k], meta = stages[order[k]] || { name: k, kind: "code" };
      const n = order[k] != null ? String(order[k] + 1) : "!";
      const kindChip = `<span class="kind">${meta.kind === "ai" ? "model" : "rules"}</span>`;
      const time = s.status === "running" ? `<span class="t">started ${clock(s.start)}</span>` : `<span class="t">${s.status === "skip" ? "skipped" : `<b>${fmtMs(s.duration)}</b>&nbsp; at ${clock(s.start)}`}</span>`;
      const body = s.detail && (RENDER[k] ? RENDER[k](s.detail) : raw(s.detail));
      return `<li class="ev ${esc(s.status)} ${open.has(k) ? "open" : ""}" data-k="${esc(k)}">
        <span class="dot">${icon(s.status)}</span>
        <div class="ev-card"><div class="ev-top"><span class="n">${n}</span><span class="nm">${esc(meta.name)}</span>${kindChip}${time}</div>
        <div class="ev-sum">${esc(s.summary || (s.status === "running" ? "working…" : ""))}</div>
        ${body ? `<div class="ev-detail">${body}</div>` : ""}</div></li>`;
    }).join("");
    $$(".rail-progress .s").forEach((el) => {
      const s = state[el.dataset.stage];
      el.className = "s" + (s ? (s.status === "running" ? " running" : " done " + s.status) : "");
    });
    const running = keys.find((k) => state[k].status === "running");
    const wt = $("#waitingText");
    if (wt && running) wt.textContent = `${(stages[order[running]] || {}).name || running}: ${state[running].summary || "working"}`;
    const rs = $("#railStatus");
    if (rs && running) rs.textContent = `Stage ${order[running] + 1} of 11: ${(stages[order[running]] || {}).name || running}`;
    const finished = keys.filter((k) => state[k].status !== "running").length;
    if (rs && !running && done) rs.textContent = finished >= 11 ? "All 11 stages finished." : "The run stopped before the last stage.";
    const total = keys.reduce((a, k) => a + (state[k].duration || 0), 0);
    $("#timeTotal").textContent = keys.length ? `${fmtMs(total)} across ${finished} ${finished === 1 ? "stage" : "stages"}` : "";
  };
  tl.addEventListener("click", (e) => {
    if (e.target.closest(".ev-detail")) return;
    const li = e.target.closest(".ev");
    if (!li) return;
    const k = li.dataset.k;
    open.has(k) ? open.delete(k) : open.add(k);
    li.classList.toggle("open");
  });

  /* ---------- invoice boxes ---------- */
  const drawBoxes = () => {
    const j = $("#fieldsJson");
    if (!j) return;
    let data;
    try { data = JSON.parse(j.textContent); } catch { return; }
    $$(".box").forEach((b) => b.remove());
    Object.entries(data.fields || {}).forEach(([path, f]) => {
      if (!f.box || f.page == null) return;
      const page = $(`.page[data-page="${f.page}"]`);
      if (!page) return;
      const [x0, y0, x1, y1] = f.box;
      const b = document.createElement("div");
      b.className = "box " + (f.status === "human" ? "human" : f.status !== "verified" ? "unverified" : "");
      b.dataset.path = path;
      b.style.cssText = `left:calc(${x0 * 100}% - 3px);top:calc(${y0 * 100}% - 2px);width:calc(${(x1 - x0) * 100}% + 6px);height:calc(${(y1 - y0) * 100}% + 4px)`;
      b.innerHTML = `<span class="tip">${esc(f.label)}: ${esc(f.value)}</span>`;
      page.appendChild(b);
    });
    const tog = $("#boxToggle");
    if (tog) tog.onchange = () => $$(".box").forEach((b) => (b.style.display = tog.checked ? "" : "none"));
  };
  const hot = (paths, on, bad) => {
    paths.forEach((p) => $$(`.box[data-path="${CSS.escape(p)}"]`).forEach((b) => { b.classList.toggle("hot", on); b.classList.toggle("bad", !!bad && on); }));
    if (on && paths.length) {
      const first = $(`.box[data-path="${CSS.escape(paths[0])}"]`);
      if (first && innerWidth <= 980) first.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  };
  const bindPanel = (root) => {
    $$("[data-fields]", root).forEach((row) => {
      const paths = row.dataset.fields.split(" ").filter(Boolean);
      const bad = row.dataset.res === "fail";
      row.addEventListener("mouseenter", () => hot(paths, true, bad));
      row.addEventListener("mouseleave", () => hot(paths, false));
    });
    $$("[data-hl]", root).forEach((inp) => {
      inp.addEventListener("focus", () => hot([inp.dataset.hl], true, true));
      inp.addEventListener("blur", () => hot([inp.dataset.hl], false));
    });
    $$("[data-receipt]", root).forEach((b) => b.addEventListener("click", () => {
      const f = $("#receiptForm");
      f.po_number.value = b.dataset.po; f.line_no.value = b.dataset.line; f.qty.value = b.dataset.qty;
      CC.openModal("receiptModal");
    }));
    CC.fillActors(root);
    CC.observe(root);
    CC.hydrateJSON(root);
    drawBoxes();
  };

  // receipt -> re-evaluate, in one step
  const rf = $("#receiptForm");
  if (rf) {
    rf.dataset.async = "1";
    rf.addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = rf.querySelector("button:not([type=button])");
      btn.disabled = true; btn.textContent = "Logging the delivery";
      try {
        const fd = new FormData(rf);
        const r1 = await fetch("/receipts", { method: "POST", body: fd, headers: { Accept: "application/json" } });
        const j1 = await r1.json();
        if (!r1.ok) throw new Error(j1.error || "Receipt failed");
        btn.textContent = "Checking again";
        const f2 = new FormData(); f2.append("actor", fd.get("actor") || CC.actor());
        const r2 = await fetch(`/runs/${rf.dataset.run}/reevaluate`, { method: "POST", body: f2, headers: { Accept: "application/json" } });
        const j2 = await r2.json();
        if (!r2.ok) throw new Error(j2.error || "Re-evaluation failed");
        location.href = j2.url + "?toast=" + encodeURIComponent(`Delivery of ${fd.get("qty")} logged on ${fd.get("po_number")} line ${fd.get("line_no")}. The invoice was checked again, without another model call.`);
      } catch (err) { CC.toast(err.message, true); btn.disabled = false; btn.textContent = "Log it and re-evaluate"; }
    });
  }

  /* ---------- polling ---------- */
  const finish = async (info) => {
    $("#waiting") && ($("#waiting").hidden = true);
    if (info && info.duration_ms != null && $("#durLine")) $("#durLine").textContent = `Took ${fmtMs(info.duration_ms)}.`;
    if (info && info.status === "error") {
      $("#statusChip").innerHTML = `<span class="tag err">Stopped</span>`;
      $("#retryForm").hidden = false;
      $("#decisionCol").innerHTML = `<div class="col-title"><span class="eyebrow">Decision</span></div><div class="decision"><div class="pad"><div class="disp RETURN"><span class="word" style="font-size:40px">Run stopped</span></div><p class="headline">${esc(info.error || "")}</p><p class="muted" style="font-size:14px">Nothing was written to the ledger. Running the file again starts from the beginning.</p><form method="post" action="/runs/${R.id}/retry" style="margin-top:14px"><button class="btn btn-dark">Run it again</button></form></div></div>`;
      return;
    }
    const res = await fetch(`/runs/${R.id}/panel`);
    const html = await res.text();
    const col = $("#decisionCol");
    const title = col.querySelector(".col-title");
    col.innerHTML = "";
    if (title) col.appendChild(title);
    col.insertAdjacentHTML("beforeend", html);
    const d = info && info.disposition;
    $("#statusChip").innerHTML = d === "PAY" ? `<span class="tag pay">Pay</span>` : d === "HOLD" ? `<span class="tag hold">Hold</span>` : `<span class="tag ret">Return</span>`;
    bindPanel(col);
    const dec = $("#decision");
    if (dec && dec.dataset.number) { $("#runTitle").textContent = dec.dataset.number; document.title = `${dec.dataset.number}, run ${R.id} | Claimcheck`; }
    if (dec && dec.dataset.policy && $("#policyTag")) $("#policyTag").textContent = "policy " + dec.dataset.policy;
    if (innerWidth <= 980) col.scrollIntoView({ behavior: "smooth", block: "start" });
  };
  const poll = async () => {
    try {
      const res = await fetch(`/runs/${R.id}/events?after=${lastSeq}`, { headers: { Accept: "application/json" } });
      const j = await res.json();
      if (j.events && j.events.length) { ingest(j.events); draw(); }
      if (j.done) { done = true; draw(); finish(j); return; }
    } catch (e) { /* transient: keep polling */ }
    setTimeout(poll, 700);
  };

  // click the invoice to zoom it (boxes come along: they are positioned in % of the page)
  const doc = $("#doc");
  if (doc) {
    let veil = null;
    const close = () => { doc.classList.remove("zoomed"); if (veil) { veil.remove(); veil = null; } };
    doc.addEventListener("click", (e) => {
      if (!e.target.closest(".page")) return;
      if (doc.classList.contains("zoomed")) return close();
      veil = document.createElement("div"); veil.className = "zoom-veil"; veil.onclick = close;
      document.body.appendChild(veil); doc.classList.add("zoomed");
    });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });
  }

  ingest(R.events || []);
  draw();
  if (done) bindPanel(document);
  else poll();
})();
