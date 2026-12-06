// Boston page: every intern / co-op role in Greater Boston and Massachusetts (data/boston.json). Each Boston company
// is read from its own job board (MA places only); the big companies' full lists add their MA roles. Rows are drawn
// by UI.row, like the Companies page, with the same master's check.
(() => {
  "use strict";
  const { $, store, marks, esc, ago, dateText, fullDate } = UI;
  const DEFAULTS = { kind: "all", fresh: false, hideDone: false };
  const st = Object.assign({ co: "all", sort: "updated", ms: true, q: "", sector: "all", coShow: "all", coq: "", ...DEFAULTS }, store.get("radar.boston", {}));
  const save = () => store.set("radar.boston", st);
  let data = null;   // {at, companies: [{key, name, at, n, big?, kind?}], jobs: [... + co]}
  const coOf = (k) => (data ? data.companies.find((c) => c.key === k) : null);
  const known = (k) => k === "all" || !!coOf(k);
  if (location.hash.length > 1) st.co = location.hash.slice(1).toLowerCase();
  const KIND = { greenhouse: "Greenhouse", ashby: "Ashby", lever: "Lever", workday: "Workday", smartrecruiters: "SmartRecruiters",
    oracle: "Oracle Cloud", eightfold: "Eightfold", jibe: "its own site" };

  // ---- the master's check, one shape for both sources -------------------------------------------------------
  const DEG = {
    ms_only: ["ok", "Master's students wanted"], ms_preferred: ["ok", "Master's preferred"], ms_ok: ["ok", "Bachelor's & Master's"],
    ug_preferred: ["warn", "Bachelor's preferred"], ug_only: ["bad", "Bachelor's only"], phd_only: ["bad", "PhD only"],
    mba_only: ["bad", "MBA only"], other_only: ["bad", "Other program only"], unclear: ["none", "Degree not stated"],
    mixed: ["warn", "Bachelor's program, also \"or above\""],
  };

  // ---- data -------------------------------------------------------------------------------------------------
  const FRESH = 10 * 86400;
  const freshOf = (j) => {
    const cut = Date.now() / 1000 - FRESH;
    return (j.posted || 0) >= cut ? "new" : (j.updated || 0) >= cut ? "upd" : "";
  };
  const rowsOf = (co) => (data ? data.jobs.filter((j) => co === "all" || j.co === co).map((j) => ({ ...j, key: j.url })) : []);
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

  // ---- company directory: every Boston company as a chip ------------------------------------------------------
  const SECTOR = { big: "Big tech", tech: "Tech & finance", startups: "Startups", hardware: "Hardware, robotics & defense", bio: "Biotech & medtech" };
  function directory(cos, ms) {
    const word = st.coq.toLowerCase();
    const inSector = (x) => st.sector === "all" || x.sector === st.sector;
    const match = (x) => !word || x.name.toLowerCase().includes(word);
    const shown = cos.filter((x) => inSector(x) && match(x) && (st.coShow === "all" || x.n || x.key === st.co))
      .sort((a, b) => b.n - a.n || a.name.localeCompare(b.name));
    const links = st.coShow === "all" && data ? (data.links || []).filter((x) => inSector(x) && match(x)) : [];
    const n = data ? data.jobs.length : null;
    $("cos").innerHTML = `<button class="chip all ${st.co === "all" ? "on" : ""}" data-v="all" role="tab" aria-selected="${st.co === "all"}">All Boston<span>${n ?? "…"}</span></button>`
      + shown.map((x) => {
        const f = ms(x.key);
        const tip = `${SECTOR[x.sector] || ""}${x.where ? ` · ${x.where}` : ""} · ${x.big ? "full list on the Companies page" : `${KIND[x.kind] || x.kind} job board`} · ${x.at ? `read ${ago(x.at)}` : "not read yet"}`;
        return `<button class="chip ${x.key === st.co ? "on" : ""} ${x.n ? "" : "zero"}" data-v="${esc(x.key)}" role="tab" aria-selected="${x.key === st.co}" title="${esc(tip)}">${
          esc(x.name)}${f ? `<em>${f} fit</em>` : ""}<span>${x.at ? x.n : "–"}</span></button>`;
      }).join("")
      + links.map((x) => x.url
        ? `<a class="chip link" href="${esc(UI.safeUrl(x.url))}" target="_blank" rel="noopener noreferrer" title="${esc(`${SECTOR[x.sector] || ""} · ${x.why}`)}">${esc(x.name)} ↗</a>`
        : `<span class="chip link" title="${esc(x.why)}">${esc(x.name)}</span>`).join("");
    $("cos").querySelectorAll("button.chip").forEach((b) => { b.onclick = () => {
      st.co = b.dataset.v; open.clear(); save(); history.replaceState(null, "", `#${st.co}`); render();
    }; });
    UI.seg($("sector"), st.sector, (v) => { st.sector = v; save(); render(); });
    UI.seg($("coShow"), st.coShow, (v) => { st.coShow = v; save(); render(); });
  }

  // ---- drawing --------------------------------------------------------------------------------------------------
  const open = new Set();
  const moreCount = () => ["kind", "fresh", "hideDone"].filter((k) => st[k] !== DEFAULTS[k]).length;
  function render() {
    if (data && !known(st.co)) st.co = "all";
    const cos = data ? data.companies : [];
    const ms = (k) => rowsOf(k).filter((j) => j.check.verdict === "ok").length;
    directory(cos, ms);
    const c = coOf(st.co);
    const read = cos.filter((x) => x.at).length;
    $("dirNote").innerHTML = !data ? "Loading…" : st.co === "all"
      ? `<b>All Boston</b> · ${cos.filter((x) => x.n).length} companies with roles in Massachusetts now · ${read} of ${cos.length} companies read so far (the rest are read over the next updates) · built ${ago(data.at)}`
      : `<b>${esc(c.name)}</b> · ${c.big ? "its full list (Companies page), Massachusetts places" : `its own ${esc(KIND[c.kind] || c.kind)} job board, Massachusetts roles`} · ${c.at ? `read ${ago(c.at)}` : "not read yet"}`;
    $("supd").textContent = data ? `Boston built ${ago(data.at)}` : "Loading…";
    const all = rowsOf(st.co);
    const n = (f) => all.filter(f).length;
    $("kRoles").textContent = data ? all.length : "–";
    $("kNew").textContent = data ? n((j) => freshOf(j) === "new") : "–";
    $("kUpd").textContent = data ? n((j) => freshOf(j) === "upd") : "–";
    $("kMs").textContent = data ? n((j) => j.check.verdict === "ok") : "–";
    const list = visible(all);
    $("jobs").innerHTML = list.map((j) => UI.row(model(j), open.has(j.key))).join("");
    $("empty").hidden = !data || list.length > 0;
    $("emptyMsg").textContent = all.length ? "No roles match these filters." : "No Massachusetts intern or co-op roles open right now.";
    $("freset2").hidden = !all.length;
    $("count").textContent = !data ? "Loading…" : `${list.length} of ${all.length} ${all.length === 1 ? "role" : "roles"} · new and updated in the last 10 days first`;
    $("whenCol").textContent = st.sort === "posted" ? "Posted" : "Updated";
    UI.seg($("sort"), st.sort, (v) => { st.sort = v; save(); render(); });
    UI.seg($("kind"), st.kind, (v) => { st.kind = v; save(); render(); });
    UI.badge($("fcount"), moreCount());
    if (data) $("coCount").textContent = `${read} of ${cos.length} read · ${(data.links || []).length} more by link`;
  }

  UI.toggle($("msOnly"), st.ms, (v) => { st.ms = v; save(); render(); });
  UI.toggle($("freshOnly"), st.fresh, (v) => { st.fresh = v; save(); render(); });
  UI.toggle($("hideDone"), st.hideDone, (v) => { st.hideDone = v; save(); render(); });
  $("coq").value = st.coq;
  $("coq").oninput = (e) => { st.coq = e.target.value.trim(); save(); render(); };
  $("q").value = st.q;
  $("q").oninput = (e) => { st.q = e.target.value.trim(); save(); render(); };
  const reset = () => {
    Object.assign(st, DEFAULTS, { q: "", ms: true });
    save(); $("q").value = ""; $("msOnly").checked = true; $("freshOnly").checked = false; $("hideDone").checked = false; render();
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
  radarData("boston.json").catch(() => null).then((d) => { data = d || { at: 0, companies: [], jobs: [] }; render(); });
})();
