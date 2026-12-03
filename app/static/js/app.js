/* Claimcheck: page interactions. Plain JavaScript, no build step.
   Motion is kept for state: a run's progress, a claim landing on a balance. */
(() => {
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const CC = (window.CC = window.CC || {});

  /* ---------- toasts ---------- */
  const killToast = (t) => { t.classList.add("out"); setTimeout(() => t.remove(), 250); };
  CC.toast = (msg, err = false, ms = 5200) => {
    const wrap = $("#toasts");
    if (!wrap) return;
    const t = document.createElement("div");
    t.className = "toast" + (err ? " err" : "");
    t.innerHTML = `<span></span><button class="x" aria-label="Dismiss">×</button>`;
    t.firstChild.textContent = msg;
    wrap.appendChild(t);
    t.querySelector(".x").onclick = () => killToast(t);
    setTimeout(() => killToast(t), ms);
  };
  $$(".toast[data-auto]").forEach((t) => {
    t.querySelector(".x").onclick = () => killToast(t);
    setTimeout(() => killToast(t), 6500);
    const u = new URL(location.href);
    if (u.searchParams.has("toast")) { u.searchParams.delete("toast"); history.replaceState(null, "", u.pathname + (u.search || "") + u.hash); }
  });

  /* ---------- nav, menu ---------- */
  const nav = $("#nav");
  const onScroll = () => nav && nav.classList.toggle("scrolled", scrollY > 4);
  addEventListener("scroll", onScroll, { passive: true });
  onScroll();
  const menu = $("#menu");
  if (menu) {
    const btn = menu.querySelector("[data-menu]");
    btn.addEventListener("click", (e) => { e.stopPropagation(); menu.classList.toggle("open"); btn.setAttribute("aria-expanded", menu.classList.contains("open")); });
    document.addEventListener("click", (e) => { if (!menu.contains(e.target)) menu.classList.remove("open"); });
  }
  const burger = $("[data-burger]");
  if (burger) burger.addEventListener("click", () => $("#navLinks").classList.toggle("open"));

  /* ---------- who did it ---------- */
  const actorKey = "cc_actor";
  const getActor = () => localStorage.getItem(actorKey) || "";
  CC.actor = () => getActor() || "Reviewer";
  const fillActors = (root = document) => $$("[data-actor]", root).forEach((i) => {
    if (!i.value) i.value = i.type === "hidden" ? CC.actor() : getActor();
    if (i.type !== "hidden") i.addEventListener("input", () => localStorage.setItem(actorKey, i.value.trim()));
  });
  CC.fillActors = fillActors;
  fillActors();

  /* ---------- modals ---------- */
  CC.openModal = (id) => {
    const m = document.getElementById(id);
    if (!m) return;
    if (menu) menu.classList.remove("open");
    fillActors(m);
    m.classList.add("open");
    m.setAttribute("aria-hidden", "false");
    const f = m.querySelector("input:not([type=hidden]):not([readonly]), textarea, button.btn-dark, button.btn-pay");
    setTimeout(() => f && f.focus(), 50);
  };
  CC.closeModal = (m) => { m.classList.remove("open"); m.setAttribute("aria-hidden", "true"); };
  document.addEventListener("click", (e) => {
    const o = e.target.closest("[data-open]");
    if (o) { e.preventDefault(); CC.openModal(o.dataset.open); return; }
    const c = e.target.closest("[data-close]");
    if (c) { CC.closeModal(c.closest(".modal")); return; }
    if (e.target.classList && e.target.classList.contains("modal")) CC.closeModal(e.target);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { $$(".modal.open").forEach(CC.closeModal); if (menu) menu.classList.remove("open"); }
  });

  /* ---------- a form is working ---------- */
  document.addEventListener("submit", (e) => {
    const f = e.target;
    if (f.dataset.async) return;
    fillActors(f);
    const b = f.querySelector("button:not([type=button])");
    if (b) { b.innerHTML = `<span class="spinner" style="width:14px;height:14px;border-width:2px"></span> Working`; setTimeout(() => (b.disabled = true), 0); }
  });

  /* ---------- copy ---------- */
  document.addEventListener("click", async (e) => {
    const b = e.target.closest("[data-copy]");
    if (!b) return;
    try { await navigator.clipboard.writeText($(b.dataset.copy).innerText); b.textContent = "Copied"; setTimeout(() => (b.textContent = "Copy"), 1400); }
    catch { CC.toast("Could not copy. Select the text instead.", true); }
  });

  /* ---------- ledger bars fill once, when they come into view ---------- */
  const io = new IntersectionObserver((entries) => entries.forEach((en) => {
    if (!en.isIntersecting) return;
    setTimeout(() => en.target.classList.remove("anim"), 80);
    io.unobserve(en.target);
  }), { threshold: 0.3 });
  CC.observe = (root = document) => $$("[data-lbar].anim", root).forEach((el) => (reduced ? el.classList.remove("anim") : io.observe(el)));
  CC.observe();

  /* ---------- JSON ---------- */
  CC.prettyJSON = (obj) => {
    const esc = (JSON.stringify(obj, null, 2) || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    return esc.replace(/("(\\u[a-fA-F0-9]{4}|\\[^u]|[^\\"])*"(\s*:)?|\b(true|false|null)\b|-?\d+(?:\.\d*)?(?:[eE][+-]?\d+)?)/g, (m) => {
      const c = /^"/.test(m) ? (/:$/.test(m) ? "k" : "s") : /true|false|null/.test(m) ? "b" : "n";
      return `<span class="${c}">${m}</span>`;
    });
  };
  CC.hydrateJSON = (root = document) => $$("pre[data-json]", root).forEach((p) => {
    try { p.innerHTML = CC.prettyJSON(JSON.parse(p.textContent)); } catch {}
  });
  CC.hydrateJSON();

  /* ---------- starting runs ---------- */
  CC.startRun = async (body) => {
    const res = await fetch("/runs", { method: "POST", body, headers: { Accept: "application/json", "X-Requested-With": "fetch" } });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `The run could not start (${res.status}).`);
    location.href = data.url;
  };

  $$(".sline").forEach((line) => {
    const seg = line.querySelector("[data-variant]");
    if (seg) seg.addEventListener("click", (e) => {
      e.stopPropagation();
      const b = e.target.closest("button");
      if (b) seg.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
    });
    const go = async () => {
      if (line.classList.contains("busy")) return;
      line.classList.add("busy");
      const btn = line.querySelector(".go");
      btn.textContent = "Starting";
      const fd = new FormData();
      fd.append("sample", line.dataset.sample);
      const v = seg && seg.querySelector("button.on");
      if (v) fd.append("variant", v.dataset.v);
      try { await CC.startRun(fd); } catch (err) { line.classList.remove("busy"); btn.textContent = "Run"; CC.toast(err.message, true); }
    };
    line.addEventListener("click", go);
    line.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } });
  });

  $$("form[data-run-form]").forEach((f) => {
    f.dataset.async = "1";
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const b = f.querySelector("button");
      const label = b.textContent;
      b.innerHTML = `<span class="spinner" style="width:14px;height:14px;border-width:2px;border-top-color:#fff"></span> Starting`;
      try { await CC.startRun(new FormData(f)); } catch (err) { CC.toast(err.message, true); b.textContent = label; }
    });
  });

  /* ---------- upload ---------- */
  const drop = $("#drop");
  if (drop) {
    const input = $("#fileInput");
    const title = drop.querySelector(".drop-title");
    const send = async (file) => {
      if (!file) return;
      if (!/\.pdf$/i.test(file.name) && file.type !== "application/pdf") return CC.toast("That file is not a PDF.", true);
      if (file.size > 10 * 1024 * 1024) return CC.toast("That file is larger than 10 MB.", true);
      drop.classList.add("busy");
      title.textContent = `Uploading ${file.name}`;
      const fd = new FormData();
      fd.append("file", file);
      try { await CC.startRun(fd); } catch (err) { drop.classList.remove("busy"); title.textContent = "Drop an invoice PDF here"; CC.toast(err.message, true); }
    };
    input.addEventListener("change", () => send(input.files[0]));
    ["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("over"); }));
    ["dragleave", "drop"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
    drop.addEventListener("drop", (e) => send(e.dataTransfer.files[0]));
    CC.uploadFile = send;
    if (window.CC_HOME) {
      addEventListener("dragover", (e) => e.preventDefault());
      addEventListener("drop", (e) => { if (!drop.contains(e.target)) { e.preventDefault(); send(e.dataTransfer.files[0]); } });
    }
  }

  /* ---------- hero: the overbilled invoice lands on its balance, once ---------- */
  const frame = $("#heroFrame");
  if (frame) {
    const segs = $$(".lbar-seg[data-w]", frame);
    const flag = $("#heroFlag");
    const base = frame.querySelector('[data-step="base"]');
    const cc = frame.querySelector('[data-step="cc"]');
    const strike = $("#heroStrike");
    const timers = [];
    const at = (ms, fn) => timers.push(setTimeout(fn, ms));
    const show = (all) => {
      segs.forEach((s) => (s.style.width = s.dataset.w + "%"));
      flag.style.opacity = 1; base.classList.add("show"); cc.classList.add("show");
      if (all) strike.classList.add("on");
    };
    const play = () => {
      timers.splice(0).forEach(clearTimeout);
      segs.forEach((s) => (s.style.width = "0"));
      flag.style.transition = "opacity .3s"; flag.style.opacity = 0;
      [base, cc].forEach((x) => x.classList.remove("show"));
      strike.classList.remove("on");
      at(200, () => (segs[0].style.width = segs[0].dataset.w + "%"));
      at(550, () => (segs[1].style.width = segs[1].dataset.w + "%"));
      at(1300, () => (segs[2].style.width = segs[2].dataset.w + "%"));
      at(2000, () => (segs[3].style.width = segs[3].dataset.w + "%"));
      at(2500, () => (flag.style.opacity = 1));
      at(3000, () => base.classList.add("show"));
      at(3700, () => strike.classList.add("on"));
      at(4100, () => cc.classList.add("show"));
    };
    if (reduced) show(true);
    else {
      const vis = new IntersectionObserver(([en]) => { if (en.isIntersecting) { play(); vis.disconnect(); } }, { threshold: 0.4 });
      vis.observe(frame);
    }
    const replay = $("#heroReplay");
    if (replay) replay.addEventListener("click", () => (reduced ? show(true) : play()));
  }

  /* ---------- dashboard history ---------- */
  const table = $("#histTable");
  if (table) {
    const rows = $$("tbody tr[data-href]", table);
    let f = "all";
    const q = $("#histSearch"), cur = $("#curOnly");
    const apply = () => {
      const needle = (q.value || "").toLowerCase();
      rows.forEach((r) => {
        const okF = f === "all" || (f === "error" ? r.dataset.status === "error" : r.dataset.disp === f);
        r.hidden = !(okF && (!needle || r.innerText.toLowerCase().includes(needle)) && (!cur.checked || r.dataset.cur === "1"));
      });
    };
    $$("#histFilters button").forEach((b) => b.addEventListener("click", () => {
      $$("#histFilters button").forEach((x) => x.classList.toggle("on", x === b));
      f = b.dataset.f; apply();
    }));
    q.addEventListener("input", apply);
    cur.addEventListener("change", apply);
    rows.forEach((r) => r.addEventListener("click", () => (location.href = r.dataset.href)));
  }

  /* "/" focuses the search box where there is one */
  document.addEventListener("keydown", (e) => {
    if (e.key !== "/" || e.target.closest("input, textarea, select") || e.metaKey || e.ctrlKey) return;
    const s = $(".search");
    if (s) { e.preventDefault(); s.focus(); }
  });
})();
