// Companies page: every internship at one company. Amazon and Google are read in full from their own career
// sites (data/<co>.json, any age, master's check per role); other big companies show their roles from the job
// boards and lists in the last 2 days (data/jobs.json). Rows are drawn by UI.row, like the Job boards page.
(() => {
  "use strict";
  const { $, store, marks, esc, ago, dateText, fullDate } = UI;
  const DEFAULTS = { kind: "all", fresh: false, hideDone: false };
  const st = Object.assign({ co: "amazon", sort: "updated", ms: true, q: "", ...DEFAULTS }, store.get("radar.companies", {}));
  if (!st.v2) { st.ms = true; st.v2 = 1; }   // 2026-12-04: "fits me" on by default, once, over older saved settings
  delete st.show;   // pre-2026-12-04 "All / Open to master's / New & updated" segment
  const save = () => store.set("radar.companies", st);

  const FULL = [
    ["amazon", "Amazon", "amazon.jobs search + Amazon's own campus-intern tag · exact posted and updated times"],
    ["google", "Google", "Google Careers · Google's own intern filter + word searches (first results page, as robots.txt asks)"],
    ["openai", "OpenAI", "OpenAI's own Ashby job board · intern, residency, fellowship and student roles · published time only"],
    ["anthropic", "Anthropic", "Anthropic's own Greenhouse job board · intern, residency, fellowship and student roles · posted and updated times"],
    ["nvidia", "NVIDIA", "NVIDIA's own Workday site · its Intern job type, US only · read every 6 h, each description read once"],
    ["apple", "Apple", "jobs.apple.com · Students: Internships team, US · read every 6 h, each description read once"],
    ["adobe", "Adobe", "Adobe's own Workday site · its Intern job type, US only · read every 6 h, each description read once"],
    ["intel", "Intel", "Intel's own Workday site · its Intern job type, US places only · read every 6 h, each description read once"],
    ["salesforce", "Salesforce", "Salesforce's own Workday site · its Intern job types, US only · read every 6 h, each description read once"],
    ["qualcomm", "Qualcomm", "Qualcomm's own careers site (Eightfold) · intern titles, US only · read every 6 h, each description read once", /^qualcomm/i],
    ["microsoft", "Microsoft", "Microsoft's own careers site (Eightfold) · intern titles, US only · read every 6 h, each description read once", /^microsoft/i],
    ["databricks", "Databricks", "Databricks's own Greenhouse job board · intern and student roles, US only · posted and updated times · read every 2 h"],
    ["stripe", "Stripe", "Stripe's own Greenhouse job board · intern and student roles, US only · posted and updated times · read every 2 h"],
    ["airbnb", "Airbnb", "Airbnb's own Greenhouse job board · intern and student roles, US only · posted and updated times · read every 2 h"],
    ["pinterest", "Pinterest", "Pinterest's own Greenhouse job board · intern and student roles, US only · posted and updated times · read every 2 h"],
    ["dropbox", "Dropbox", "Dropbox's own Greenhouse job board · intern and student roles, US only · posted and updated times · read every 2 h"],
    ["robinhood", "Robinhood", "Robinhood's own Greenhouse job board · intern and student roles, US only · posted and updated times · read every 2 h"],
    ["cloudflare", "Cloudflare", "Cloudflare's own Greenhouse job board · intern and student roles, US only · posted and updated times · read every 2 h"],
    ["coinbase", "Coinbase", "Coinbase's own Greenhouse job board · intern and student roles, US only · posted and updated times · read every 2 h"],
    ["lyft", "Lyft", "Lyft's own Greenhouse job board · intern and student roles, US only · posted and updated times · read every 2 h"],
    ["figma", "Figma", "Figma's own Greenhouse job board · intern and student roles, US only · posted and updated times · read every 2 h"],
    ["amd", "AMD", "careers.amd.com (its own site) · intern / co-op titles, US only · read every 6 h", /^(amd\b|advanced micro devices)/i],
    ["ti", "Texas Instruments", "TI's own careers site (Oracle Cloud) · intern / co-op titles, US only · read every 6 h, each description read once", /^texas instruments/i],
    ["micron", "Micron", "Micron's own Workday site · its Intern job type · read every 6 h, each description read once", /^micron/i],
    ["analogdevices", "Analog Devices", "Analog Devices' own Workday site · its Intern job type, US only · read every 6 h, each description read once", /^analog devices/i],
    ["marvell", "Marvell", "Marvell's own Workday site · its Intern job type, US only · read every 6 h, each description read once", /^marvell/i],
    ["broadcom", "Broadcom", "Broadcom's own Workday site · intern / co-op searches · read every 6 h, each description read once", /^broadcom/i],
  ];
  const RECENT = [
    ["meta", "Meta", /^(meta\b|facebook)/i],
    ["tesla", "Tesla", /^tesla/i],
    ["ibm", "IBM", /^ibm\b/i],
    ["netflix", "Netflix", /^netflix/i],
    ["cisco", "Cisco", /^cisco/i],
  ];
  const isFull = (co) => FULL.some(([k]) => k === co);
  // A big company whose own site has not been read yet (it slows readers down) shows its job-board roles instead;
  // the 4th field is the company-name pattern for that (Microsoft, Qualcomm).
  const hasFull = (co) => isFull(co) && (!(FULL.find(([k]) => k === co)[3]) || !!(full[co] && full[co].at));
  const boardRx = (co) => (FULL.find(([k]) => k === co) || RECENT.find(([k]) => k === co))[FULL.some(([k]) => k === co) ? 3 : 2];
  const known = (co) => isFull(co) || RECENT.some(([k]) => k === co);
  if (known(location.hash.slice(1).toLowerCase())) st.co = location.hash.slice(1).toLowerCase();
  if (!known(st.co)) st.co = "amazon";

  // ---- the master's check, one shape for both sources -------------------------------------------------------
  const DEG = {
    ms_only: ["ok", "Master's students wanted"], ms_preferred: ["ok", "Master's preferred"], ms_ok: ["ok", "Bachelor's & Master's"],
    ug_preferred: ["warn", "Bachelor's preferred"], ug_only: ["bad", "Bachelor's only"], phd_only: ["bad", "PhD only"],
    mba_only: ["bad", "MBA only"], other_only: ["bad", "Other program only"], unclear: ["none", "Degree not stated"],
    mixed: ["warn", "Bachelor's program, also \"or above\""],
  };
  function fromElig(e, isTech = true) {   // a Job boards role's eligibility -> the check the full lists carry
    if (!e || !e.labels) return { verdict: isTech ? "check" : "no", degree: "unclear", grad: "not_stated", quotes: {}, tech: isTech };
    const lab = e.labels;
    const citizen = lab.citizenship === "required", cpt = lab.cpt === "rejected";
    const verdict = ["ug_only", "phd_only"].includes(lab.degree) || lab.grad === "misses" || citizen || cpt || !isTech ? "no"
      : lab.degree === "ms_ok" ? "ok" : "check";
    return { verdict, degree: lab.degree, grad: lab.grad, citizen, cpt_rejected: cpt, quotes: e.quotes || {}, tech: isTech };
  }

  // ---- data -------------------------------------------------------------------------------------------------
  const full = {};        // co -> {at, jobs}
  let board = null;       // data/jobs.json
  const FRESH = 10 * 86400;
  const freshOf = (j) => {
    const cut = Date.now() / 1000 - FRESH;
    return (j.posted || 0) >= cut ? "new" : (j.updated || 0) >= cut ? "upd" : "";
  };
  function rowsOf(co) {
    if (hasFull(co)) return ((full[co] || {}).jobs || []).map((j) => ({ ...j, key: j.url }));
    if (!board) return [];
    const rx = boardRx(co);
    const cut = Date.now() / 1000 - 2 * 86400;
    return board.jobs.filter((j) => !j.reposted && j.posted >= cut && rx.test((j.company || "").trim())).map((j) => ({
      key: j.key || j.url, url: j.url, title: j.title, company: j.company, category: j.field || "",
      location: (j.locations.slice(0, 2).join(" · ") || "") + (j.locations.length > 2 ? ` +${j.locations.length - 2}` : ""),
      posted: j.posted, updated: null, kind: j.kind, check: fromElig(j.elig, !/not an AI\/ML, Data or Software/.test(j.why_not || "")), source: (j.sources || []).join(", "),
    }));
  }
  const when = (j) => (st.sort === "posted" ? j.posted || 0 : Math.max(j.updated || 0, j.posted || 0));
  const RANK = { new: 0, upd: 1, "": 2 };
  function visible(rows) {
    const words = st.q.toLowerCase().split(/\s+/).filter(Boolean);
    return rows.filter((j) => {
      if (st.ms && j.check.verdict === "no") return false;
      if (st.fresh && !freshOf(j)) return false;
      if (st.kind !== "all" && j.kind !== st.kind) return false;
      if (st.hideDone && ["applied", "skip"].includes(marks[j.key])) return false;
      const hay = `${j.title} ${j.location} ${j.category} ${j.company}`.toLowerCase();
      return words.every((w) => hay.includes(w));
    }).sort((a, b) => RANK[freshOf(a)] - RANK[freshOf(b)] || when(b) - when(a));
  }

  // ---- one role -> the shared row model -------------------------------------------------------------------------
  function model(j) {
    const c = j.check, q = c.quotes || {};
    const [ds, dt] = DEG[c.degree] || DEG.unclear;
    const gs = c.grad === "fits" ? ["ok", "May 2028 fits"] : c.grad === "misses" ? ["bad", "May 2028 misses"] : ["none", "Not stated"];
    const checks = [{ name: "Degree", s: ds, word: dt, quote: q.degree }, { name: "Graduation", s: gs[0], word: gs[1], quote: q.grad },
      { name: "Authorization", s: c.citizen || c.cpt_rejected ? "bad" : c.no_sponsor ? "warn" : "ok",
        word: c.citizen ? "Citizenship required" : c.cpt_rejected ? "CPT / OPT not accepted" : c.no_sponsor ? "No visa sponsorship: needs CPT" : "No block found",
        quote: c.citizen ? q.citizenship : c.cpt_rejected ? q.cpt : c.no_sponsor ? q.sponsorship : "" },
      { name: "Role", s: c.tech === false ? "bad" : "ok", word: c.tech === false ? "Not an AI/ML, Data or Software role" : "Tech role", quote: "" }];
    if (c.pending) checks[0].word = "Description not read yet";   // big sites: read a few per update, cached
    const blocker = checks.find((x) => x.s === "bad");
    const reason = blocker ? { s: "bad", text: blocker.word }
      : c.pending ? { s: "none", text: "Not read yet: next update" } : { s: ds === "none" ? "none" : ds, text: dt };
    const verdict = c.verdict === "ok" ? { cls: "ok", text: "Open to master's" }
      : c.verdict === "no" ? { cls: "no", text: c.tech === false && !checks.slice(0, 3).some((x) => x.s === "bad") ? "Not tech" : "Not for master's" }
      : { cls: "warn", text: "Check" };
    const fr = freshOf(j);
    const edited = j.updated && j.updated - (j.posted || 0) > 3600;
    const main = st.sort === "posted" || !edited ? (j.posted ? ago(j.posted) : "–") : ago(j.updated);
    const sub = st.sort === "posted" ? (edited ? `updated ${ago(j.updated)}` : "") : edited && j.posted ? `posted ${dateText(j.posted)}` : "";
    const tags = [];
    if (fr === "new") tags.push({ cls: "new", text: "New" });
    else if (fr === "upd") tags.push({ cls: "upd", text: "Updated" });
    if (j.kind === "co-op") tags.push({ cls: "coop", text: "Co-op" });
    const lines = checks.filter((x) => x.quote).map((x) => `<div class="qrow"><b>${x.name}</b><q>${esc(x.quote)}</q></div>`).join("");
    return {
      key: j.key, url: j.url, title: j.title, sub: [j.company, j.location || "Location not listed", j.category], tags, fresh: fr,
      checks, reason, verdict,
      when: { main, sub, tip: [j.posted && `Posted ${fullDate(j.posted)}`, edited && `Updated ${fullDate(j.updated)}`].filter(Boolean).join("\n") },
      detail: `<div class="qlist">${lines || '<p class="dfoot">No degree, graduation or authorization line was found in this posting.</p>'}</div>${
        j.source ? `<p class="dfoot">Found via ${esc(j.source)}</p>` : ""}`,
    };
  }

  // ---- drawing --------------------------------------------------------------------------------------------------
  const open = new Set();
  const moreCount = () => ["kind", "fresh", "hideDone"].filter((k) => st[k] !== DEFAULTS[k]).length;
  function render() {
    const items = FULL.map(([k, label, tip]) => ({ key: k, label, badge: hasFull(k) ? "Full list" : "", tip, always: true,
      count: full[k] || (!hasFull(k) && board) ? rowsOf(k).length : null }));
    const recent = RECENT.map(([k, label]) => ({ key: k, label, count: board ? rowsOf(k).length : 0,
      tip: "Roles from the job boards and lists in the last 2 days" })).sort((a, b) => b.count - a.count);
    UI.picker($("cos"), [...items, { sep: "Last 2 days" }, ...recent], st.co, (v) => {
      st.co = v; open.clear(); save(); history.replaceState(null, "", `#${v}`); render();
    });
    const fullCo = hasFull(st.co) ? FULL.find(([k]) => k === st.co) : null;
    const name = (FULL.find(([k]) => k === st.co) || RECENT.find(([k]) => k === st.co))[1];
    const src = full[st.co];
    $("coSrc").innerHTML = fullCo
      ? `<b>${esc(name)}</b> · every US internship on its own site, any age · ${esc(fullCo[2])} · ${src && src.at ? `read ${ago(src.at)}` : "loading…"}`
      : `<b>${esc(name)}</b> · roles from the job boards and lists in the last 2 days (${isFull(st.co) ? "its own site has not been read yet: it slows readers down, the next read tries again" : "its own site is not read in full yet"})`;
    $("supd").textContent = src && src.at ? `${name} read ${ago(src.at)}` : board ? `Updated ${ago(board.meta.generated)}` : "Loading…";

    const all = rowsOf(st.co);
    const n = (f) => all.filter(f).length;
    $("kRoles").textContent = all.length;
    $("kNew").textContent = n((j) => freshOf(j) === "new");
    $("kUpd").textContent = n((j) => freshOf(j) === "upd");
    $("kMs").textContent = n((j) => j.check.verdict === "ok");
    const list = visible(all);
    const loading = isFull(st.co) && !(st.co in full) ? true : fullCo ? !src : !board;
    $("jobs").innerHTML = list.map((j) => UI.row(model(j), open.has(j.key))).join("");
    $("empty").hidden = loading || list.length > 0;
    // a full list with no student roles at all says so, instead of blaming the filters
    $("emptyMsg").textContent = all.length ? "No roles match these filters." : `${name} has no US intern or student roles open right now.`;
    $("freset2").hidden = !all.length;
    $("count").textContent = loading ? "Loading…" : `${list.length} of ${all.length} ${all.length === 1 ? "role" : "roles"} · new and updated in the last 10 days first`;
    $("whenCol").textContent = st.sort === "posted" ? "Posted" : "Updated";
    UI.seg($("sort"), st.sort, (v) => { st.sort = v; save(); render(); });
    UI.seg($("kind"), st.kind, (v) => { st.kind = v; save(); render(); });
    UI.badge($("fcount"), moreCount());
  }

  UI.toggle($("msOnly"), st.ms, (v) => { st.ms = v; save(); render(); });
  UI.toggle($("freshOnly"), st.fresh, (v) => { st.fresh = v; save(); render(); });
  UI.toggle($("hideDone"), st.hideDone, (v) => { st.hideDone = v; save(); render(); });
  $("q").value = st.q;
  $("q").oninput = (e) => { st.q = e.target.value.trim(); save(); render(); };
  const reset = () => {
    Object.assign(st, DEFAULTS, { q: "", ms: true });
    save(); $("q").value = ""; $("msOnly").checked = false; $("freshOnly").checked = false; $("hideDone").checked = false; render();
  };
  $("freset").onclick = reset;
  $("freset2").onclick = reset;
  window.addEventListener("hashchange", () => {
    const k = location.hash.slice(1).toLowerCase();
    if (known(k) && k !== st.co) { st.co = k; open.clear(); save(); render(); }
  });
  UI.bindRows($("jobs"), open, render);
  UI.menus();

  render();
  const get = (name) => radarData(name).catch(() => null);   // API, then the data branch, then the Pages copy (data.js)
  FULL.forEach(([k]) => get(`${k}.json`).then((d) => { full[k] = d || { at: 0, jobs: [] }; render(); }));
  get("jobs.json").then((d) => { board = d || { meta: { generated: 0 }, jobs: [] }; render(); });
})();
