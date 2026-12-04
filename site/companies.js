// Companies page: every internship at one company. Amazon and Google are read in full from their own career
// sites (data/<co>.json, any age, master's check per role); other big companies show their roles from the job
// boards and lists in the last 2 days (data/jobs.json), drawn the same way.
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const store = {
    get(k, d) { try { const v = localStorage.getItem(k); return v ? JSON.parse(v) : d; } catch { return d; } },
    set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private mode */ } },
  };
  const marks = store.get("radar.marks", {});   // shared with the Job boards page
  const st = Object.assign({ co: "amazon", sort: "updated", show: "all", kind: "all", q: "", hideDone: false },
    store.get("radar.companies", {}));
  const save = () => store.set("radar.companies", st);

  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const safeUrl = (u) => (/^https?:\/\//i.test(String(u || "")) ? u : "#");
  const ago = (t) => {
    const s = Date.now() / 1000 - t;
    if (s < 3600) return `${Math.max(1, Math.round(s / 60))}m ago`;
    if (s < 86400) return `${Math.round(s / 3600)}h ago`;
    return `${Math.round(s / 86400)}d ago`;
  };
  const dateText = (t) => new Date(t * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
  const CHEV = '<svg viewBox="0 0 12 12" aria-hidden="true"><path d="m2 4 4 4 4-4"/></svg>';
  const EXT = '<svg viewBox="0 0 12 12" aria-hidden="true"><path d="M5 2.5H2.5v7h7V7M7 2.5h2.5V5M9.5 2.5 5.5 6.5"/></svg>';

  // ---- companies ------------------------------------------------------------------------------------------
  const FULL = [
    ["amazon", "Amazon", "amazon.jobs + Amazon's intern tag"],
    ["google", "Google", "Google Careers"],
  ];
  const RECENT = [
    ["apple", "Apple", /^apple\b/i], ["microsoft", "Microsoft", /^microsoft/i], ["meta", "Meta", /^(meta\b|facebook)/i],
    ["nvidia", "NVIDIA", /^nvidia/i], ["tesla", "Tesla", /^tesla/i], ["intel", "Intel", /^intel\b/i],
    ["amd", "AMD", /^(amd\b|advanced micro devices)/i], ["qualcomm", "Qualcomm", /^qualcomm/i], ["ibm", "IBM", /^ibm\b/i],
    ["adobe", "Adobe", /^adobe/i], ["salesforce", "Salesforce", /^salesforce/i], ["netflix", "Netflix", /^netflix/i],
    ["cisco", "Cisco", /^cisco/i],
  ];
  const isFull = (co) => FULL.some(([k]) => k === co);
  const known = (co) => isFull(co) || RECENT.some(([k]) => k === co);
  const fromHash = location.hash.slice(1).toLowerCase();
  if (known(fromHash)) st.co = fromHash;
  if (!known(st.co)) st.co = "amazon";

  // ---- the master's check, one shape for both sources ---------------------------------------------------------
  const DEG = {
    ms_only: ["ok", "Master's students wanted"], ms_preferred: ["ok", "Master's preferred"], ms_ok: ["ok", "Bachelor's & Master's"],
    ug_preferred: ["warn", "Bachelor's preferred"], ug_only: ["bad", "Bachelor's only"], phd_only: ["bad", "PhD only"],
    mba_only: ["bad", "MBA only"], other_only: ["bad", "Other program only"], unclear: ["none", "Not stated"],
  };
  const VERDICT = { ok: ["ok", "Open to master's"], no: ["no", "Not for master's"], check: ["warn", "Check eligibility"] };
  function fromElig(e) {   // a Job boards role's eligibility -> the same check the full lists carry
    if (!e || !e.labels) return { verdict: "check", degree: "unclear", grad: "not_stated", quotes: {} };
    const lab = e.labels;
    const citizen = lab.citizenship === "required", cpt = lab.cpt === "rejected";
    const verdict = ["ug_only", "phd_only"].includes(lab.degree) || lab.grad === "misses" || citizen || cpt ? "no"
      : lab.degree === "ms_ok" ? "ok" : "check";
    return { verdict, degree: lab.degree, grad: lab.grad, citizen, cpt_rejected: cpt, quotes: e.quotes || {} };
  }
  const recentRow = (j) => ({
    key: j.key || j.url, url: j.url, title: j.title, company: j.company, category: j.field || "",
    location: (j.locations.slice(0, 2).join(" · ") || "") + (j.locations.length > 2 ? ` +${j.locations.length - 2}` : ""),
    posted: j.posted, updated: null, kind: j.kind, check: fromElig(j.elig), source: (j.sources || []).join(", "),
  });

  // ---- data -------------------------------------------------------------------------------------------------
  const full = {};         // co -> {at, jobs}
  let board = null;        // data/jobs.json
  const FRESH = 10 * 86400;
  const fresh = (j) => {
    const cut = Date.now() / 1000 - FRESH;
    return (j.posted || 0) >= cut ? "new" : (j.updated || 0) >= cut ? "upd" : "";
  };
  function rowsOf(co) {
    if (isFull(co)) return ((full[co] || {}).jobs || []).map((j) => ({ ...j, key: j.url }));
    if (!board) return [];
    const rx = (RECENT.find(([k]) => k === co) || [])[2];
    const cut = Date.now() / 1000 - 2 * 86400;
    return board.jobs.filter((j) => !j.reposted && j.posted >= cut && rx.test((j.company || "").trim())).map(recentRow);
  }
  const when = (j) => (st.sort === "posted" ? j.posted || 0 : Math.max(j.updated || 0, j.posted || 0));
  const RANK = { new: 0, upd: 1, "": 2 };
  function visible(rows) {
    const words = st.q.toLowerCase().split(/\s+/).filter(Boolean);
    return rows.filter((j) => {
      if (st.show === "ms" && j.check.verdict === "no") return false;
      if (st.show === "fresh" && !fresh(j)) return false;
      if (st.kind !== "all" && j.kind !== st.kind) return false;
      if (st.hideDone && ["applied", "skip"].includes(marks[j.key])) return false;
      const hay = `${j.title} ${j.location} ${j.category} ${j.company}`.toLowerCase();
      return words.every((w) => hay.includes(w));
    }).sort((a, b) => RANK[fresh(a)] - RANK[fresh(b)] || when(b) - when(a));
  }

  // ---- drawing ------------------------------------------------------------------------------------------------
  const open = new Set();
  function chk(name, s, word, quote) {
    return `<span class="chk" title="${esc(quote || "")}"><i class="dot ${s}"></i>${name}<b>${esc(word)}</b></span>`;
  }
  function row(j) {
    const m = marks[j.key] || "";
    const fr = fresh(j);
    const c = j.check;
    const q = c.quotes || {};
    const [vs, vt] = VERDICT[c.verdict] || VERDICT.check;
    const [ds, dt] = DEG[c.degree] || DEG.unclear;
    const gs = c.grad === "fits" ? ["ok", "May 2028 fits"] : c.grad === "misses" ? ["bad", "May 2028 misses"] : ["none", "Not stated"];
    const checks = [chk("Degree", ds, dt, q.degree), chk("Graduation", gs[0], gs[1], q.grad)]
      .concat(c.citizen ? [chk("Citizenship", "bad", "Required", q.citizenship)] : [])
      .concat(c.cpt_rejected ? [chk("CPT / OPT", "bad", "Not accepted", q.cpt)] : []);
    const meta = [j.company, j.location || "Location not listed", j.category, j.kind === "co-op" ? "Co-op" : "Intern"]
      .filter(Boolean).map((x) => `<span>${esc(x)}</span>`).join("");
    const edited = j.updated && j.updated - (j.posted || 0) > 3600;
    const times = [
      fr === "new" ? `<span class="badge new">New</span>` : fr === "upd" ? `<span class="badge upd">Updated</span>` : "",
      j.posted ? `<span title="${esc(dateText(j.posted))}">Posted ${fr === "new" ? ago(j.posted) : dateText(j.posted)}</span>` : "",
      edited ? `<span title="${esc(new Date(j.updated * 1000).toLocaleString())}">Updated ${ago(j.updated)}</span>` : "",
    ].filter(Boolean).join("");
    const quotes = [["Degree", q.degree], ["Graduation", q.grad], ["Citizenship", c.citizen && q.citizenship], ["CPT / OPT", c.cpt_rejected && q.cpt]]
      .filter(([, x]) => x).map(([n, x]) => `<div class="qrow"><b>${n}</b><q>${esc(x)}</q></div>`).join("");
    const isOpen = open.has(j.key);
    return `<li class="corow ${fr}${m === "applied" || m === "skip" ? " done" : ""}${isOpen ? " open" : ""}" data-key="${esc(j.key)}">
      <div class="cr-top">
        <a class="title" href="${esc(safeUrl(j.url))}" target="_blank" rel="noopener noreferrer">${esc(j.title)}</a>
        <span class="status ${vs}" title="${esc(q.degree || vt)}">${esc(vt)}</span>
      </div>
      <div class="jmeta">${meta}</div>
      <div class="cr-bottom">
        <div class="chks">${checks.join("")}</div>
        <div class="cr-when">${times}</div>
      </div>
      <div class="cr-foot">
        <div class="acts">
          <button data-m="save" class="${m === "save" ? "on" : ""}">Save</button>
          <button data-m="applied" class="${m === "applied" ? "on" : ""}">Applied</button>
          <button data-m="skip" class="${m === "skip" ? "on" : ""}">Skip</button>
          <i class="sep"></i>
          <button class="more" data-open aria-expanded="${isOpen}">Details${CHEV}</button>
        </div>
        <a class="openlink" href="${esc(safeUrl(j.url))}" target="_blank" rel="noopener noreferrer">Open posting${EXT}</a>
      </div>
      <div class="detail">${quotes || '<p class="dfoot">No degree, graduation or authorization line was found in this posting.</p>'}
        ${j.source ? `<p class="dfoot">Found via ${esc(j.source)}</p>` : ""}</div>
    </li>`;
  }

  function rail() {
    const item = (k, label, n, sub) => `<a href="#${k}" data-co="${k}" class="${k === st.co ? "on" : ""}${n ? "" : " zero"}"${k === st.co ? ' aria-current="true"' : ""}>
      <span class="rn">${esc(label)}</span>${sub ? `<span class="rs">${sub}</span>` : ""}<span class="rc">${n}</span></a>`;
    $("railFull").innerHTML = FULL.map(([k, label]) => {
      const rows = rowsOf(k);
      const nf = rows.filter((j) => fresh(j)).length;
      return item(k, label, full[k] ? rows.length : "…", nf ? `<i class="sw new"></i>${nf} new or updated` : "");
    }).join("");
    $("railRecent").innerHTML = RECENT.map(([k, label]) => item(k, label, board ? rowsOf(k).length : "…", "")).join("");
    document.querySelectorAll(".corail a").forEach((a) => {
      a.onclick = (e) => { e.preventDefault(); st.co = a.dataset.co; open.clear(); save(); history.replaceState(null, "", `#${st.co}`); render(); };
    });
  }

  function render() {
    rail();
    const fullCo = FULL.find(([k]) => k === st.co);
    const name = fullCo ? fullCo[1] : RECENT.find(([k]) => k === st.co)[1];
    const src = full[st.co];
    $("coName").textContent = name;
    $("coSrc").innerHTML = fullCo
      ? `<span class="srcchip">${esc(fullCo[2])}</span>Every US internship on its own site, any age · ${src && src.at ? `read ${ago(src.at)}` : "not read yet"}`
      : `<span class="srcchip">Job boards &amp; lists</span>Roles from the last 2 days only: its own site is not read in full yet`;
    $("supd").textContent = src && src.at ? `${name} read ${ago(src.at)}` : board ? `Updated ${ago(board.meta.generated)}` : "Loading…";
    const all = rowsOf(st.co);
    const n = (f) => all.filter(f).length;
    $("kRoles").textContent = all.length;
    $("kNew").textContent = n((j) => fresh(j) === "new");
    $("kUpd").textContent = n((j) => fresh(j) === "upd");
    $("kMs").textContent = n((j) => j.check.verdict === "ok");
    const list = visible(all);
    const loading = fullCo ? !src : !board;
    $("jobs").innerHTML = list.map(row).join("");
    $("empty").hidden = loading || list.length > 0;
    $("count").textContent = loading ? "Loading…" : `Showing ${list.length} of ${all.length} · new and updated in the last 10 days first, then by ${
      st.sort === "posted" ? "post date" : "latest update"}`;
    seg("sort"); seg("show"); seg("kind");
  }

  function seg(id) {
    $(id).querySelectorAll("button").forEach((b) => {
      b.classList.toggle("on", st[id] === b.dataset.v);
      b.onclick = () => { st[id] = b.dataset.v; save(); render(); };
    });
  }
  $("hideDone").checked = st.hideDone;
  $("hideDone").onchange = (e) => { st.hideDone = e.target.checked; save(); render(); };
  $("q").value = st.q;
  $("q").oninput = (e) => { st.q = e.target.value.trim(); save(); render(); };
  window.addEventListener("hashchange", () => {
    const k = location.hash.slice(1).toLowerCase();
    if (known(k) && k !== st.co) { st.co = k; save(); render(); }
  });
  $("jobs").addEventListener("click", (ev) => {
    const li = ev.target.closest(".corow");
    if (!li) return;
    const key = li.dataset.key;
    if (ev.target.closest("[data-open]")) {
      if (open.has(key)) open.delete(key); else open.add(key);
      li.classList.toggle("open");
      ev.target.closest("[data-open]").setAttribute("aria-expanded", li.classList.contains("open"));
      return;
    }
    const b = ev.target.closest("button[data-m]");
    if (!b) return;
    marks[key] = marks[key] === b.dataset.m ? undefined : b.dataset.m;
    if (!marks[key]) delete marks[key];
    store.set("radar.marks", marks);
    render();
  });

  render();
  const get = (u) => fetch(u, { cache: "no-store" }).then((r) => (r.ok ? r.json() : null), () => null);
  FULL.forEach(([k]) => get(`data/${k}.json`).then((d) => { full[k] = d || { at: 0, jobs: [] }; render(); }));
  get("data/jobs.json").then((d) => { board = d || { meta: { generated: 0 }, jobs: [] }; render(); });
})();
