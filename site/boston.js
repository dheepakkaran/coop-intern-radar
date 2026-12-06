// Boston page: every intern / co-op role in Greater Boston and Massachusetts (data/boston.json). Each Boston company
// is read from its own job board (MA places only); the big companies' full lists add their MA roles. Rows are drawn
// by UI.row, like the Companies page, with the same master's check.
(() => {
  "use strict";
  const { $, store, marks, esc, ago, dateText, fullDate } = UI;
  const DEFAULTS = { kind: "all", fresh: false, hideDone: false };
  const st = Object.assign({ co: "", sort: "updated", ms: true, q: "", sector: "", onlyRoles: false, coq: "", ...DEFAULTS }, store.get("radar.boston", {}));
  if (st.co === "all") st.co = "";          // pre-2026-12-06: an "All Boston" chip
  if (st.sector === "all") st.sector = "";
  delete st.coShow;
  const save = () => store.set("radar.boston", st);
  let data = null;   // {at, companies: [{key, name, at, n, big?, kind?}], jobs: [... + co]}
  const coOf = (k) => (data ? data.companies.find((c) => c.key === k) : null);
  const known = (k) => !k || !!coOf(k);
  let sectorOf = {};   // company key -> sector
  const SECTORS = ["big", "tech", "startups", "hardware", "bio"];
  function fromHash() {
    const k = decodeURIComponent(location.hash.slice(1)).toLowerCase();
    if (!k) return;
    if (SECTORS.includes(k)) { st.sector = k; st.co = ""; } else st.co = k;
  }
  fromHash();
  const KIND = { greenhouse: "Greenhouse", ashby: "Ashby", lever: "Lever", workday: "Workday", smartrecruiters: "SmartRecruiters",
    oracle: "Oracle Cloud", eightfold: "Eightfold", jibe: "its own site", workable: "Workable", bamboohr: "BambooHR", rippling: "Rippling" };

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
  const rowsOf = (co, sector = "") => (data ? data.jobs.filter((j) => (co ? j.co === co : !sector || sectorOf[j.co] === sector))
    .map((j) => ({ ...j, key: j.url })) : []);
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

  // ---- company directory: five category cards; one opens a sliding row of its companies -------------------
  const SECTOR = { big: "Big tech", tech: "Tech & finance", startups: "Startups", hardware: "Hardware & robotics", bio: "Biotech & medtech" };
  const BLURB = { big: "Amazon, Google, Microsoft and more", tech: "Software, data, fintech and insurance",
    startups: "AI, robotics, quantum and climate startups", hardware: "Chips, robots, defense and devices", bio: "Biotech, pharma and medtech" };
  const ICONS = {
    big: '<path d="M4 20V5l8-2v17M12 9h8v11M7 8h2M7 12h2M7 16h2M15 13h2M15 17h2"/>',
    tech: '<path d="M4 19h16M6 15l4-5 3 3 5-6"/>',
    startups: '<path d="M13 3 5 14h6l-1 7 8-11h-6z"/>',
    hardware: '<rect x="7" y="7" width="10" height="10" rx="1.5"/><path d="M10 3v4M14 3v4M10 17v4M14 17v4M3 10h4M3 14h4M17 10h4M17 14h4"/>',
    bio: '<path d="M9 3h6M10 3v6l-5 9a2 2 0 0 0 1.7 3h10.6a2 2 0 0 0 1.7-3l-5-9V3M7.5 14h9"/>',
  };
  const icon = (k) => `<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true">${ICONS[k]}</svg>`;
  const initials = (name) => name.replace(/[^A-Za-z0-9 &]/g, " ").split(/\s+/).filter((w) => w && w !== "&").slice(0, 2).map((w) => w[0]).join("").toUpperCase();
  let lastPanel = "";   // which list the carousel shows, so a redraw keeps its scroll place

  function card(x, ms) {
    const f = ms(x.key);
    const src = x.big ? "Full list" : KIND[x.kind] || x.kind;
    const tip = `${x.name} · ${SECTOR[x.sector] || ""}${x.where ? ` · ${x.where}` : ""} · ${x.big ? "full list on the Companies page" : `${src} job board`} · ${x.at ? `read ${ago(x.at)}` : "not read yet"}`;
    return `<button class="cc s-${esc(x.sector)} ${x.key === st.co ? "on" : ""} ${x.n ? "" : "zero"}" data-v="${esc(x.key)}" type="button" aria-pressed="${x.key === st.co}" title="${esc(tip)}">
      <span class="av">${esc(initials(x.name))}</span>
      <span class="cc-b"><b>${esc(x.name)}</b><small>${esc([x.where, src].filter(Boolean).join(" · "))}</small></span>
      <span class="cc-n"><b>${x.at ? x.n : "–"}</b>${f ? `<em>${f} fit</em>` : `<i>${x.n === 1 ? "role" : "roles"}</i>`}</span></button>`;
  }
  const linkCard = (x) => `<a class="cc link s-${esc(x.sector)}" href="${esc(UI.safeUrl(x.url))}" target="_blank" rel="noopener noreferrer" title="${esc(`${x.name} · ${x.why}`)}">
      <span class="av">${esc(initials(x.name))}</span>
      <span class="cc-b"><b>${esc(x.name)}</b><small>Own careers site</small></span><span class="cc-n go">↗</span></a>`;

  function directory(cos, ms) {
    const links = data ? data.links || [] : [];
    // category cards
    $("cats").innerHTML = SECTORS.map((k) => {
      const mine = cos.filter((x) => x.sector === k);
      const roles = mine.reduce((t, x) => t + (x.n || 0), 0);
      const fit = mine.reduce((t, x) => t + ms(x.key), 0);
      const total = mine.length + links.filter((x) => x.sector === k).length;
      const on = st.sector === k && !st.coq;
      return `<button class="cat s-${k} ${on ? "on" : ""}" data-v="${k}" type="button" role="tab" aria-selected="${on}" aria-expanded="${on}" aria-controls="cpanel">
        <span class="cat-h"><span class="cat-i">${icon(k)}</span><b>${SECTOR[k]}</b></span>
        <small class="cat-d">${BLURB[k]}</small>
        <span class="cat-n"><span><b>${data ? total : "–"}</b> companies</span><span><b>${data ? roles : "–"}</b> roles</span>${fit ? `<em>${fit} fit</em>` : ""}</span>
        <span class="cat-chev" aria-hidden="true"></span></button>`;
    }).join("");
    $("cats").querySelectorAll(".cat").forEach((b) => { b.onclick = () => {
      const k = b.dataset.v;
      const closing = st.sector === k && !st.coq;
      st.sector = closing ? "" : k;
      if (st.coq) { st.coq = ""; $("coq").value = ""; }
      if (st.co && sectorOf[st.co] !== st.sector) st.co = "";
      open.clear(); save(); setHash(); render();
    }; });

    // the open panel: one category, or every company that matches the search
    const word = st.coq.toLowerCase();
    const show = !!(st.sector || word);
    const inPanel = (x) => (word ? x.name.toLowerCase().includes(word) : x.sector === st.sector);
    const list = cos.filter((x) => inPanel(x) && (!st.onlyRoles || x.n || x.key === st.co))
      .sort((a, b) => ms(b.key) - ms(a.key) || b.n - a.n || !!b.at - !!a.at || a.name.localeCompare(b.name));
    const lk = st.onlyRoles ? [] : links.filter(inPanel).sort((a, b) => a.name.localeCompare(b.name));
    $("cpanel").classList.toggle("open", show);
    $("cpanel").setAttribute("aria-hidden", String(!show));
    $("cpanel").className = `cpanel ${show ? "open" : ""} ${st.sector && !word ? `s-${st.sector}` : ""}`;
    const withRoles = list.filter((x) => x.n).length;
    $("cpTitle").innerHTML = word
      ? `<b>Matches for “${esc(st.coq)}”</b><span>${list.length + lk.length} ${list.length + lk.length === 1 ? "company" : "companies"}</span>`
      : st.sector ? `<b>${SECTOR[st.sector]}</b><span>${withRoles} with roles now · ${list.length + lk.length} shown</span>` : "";
    const car = $("car");
    const panelKey = `${st.sector}|${word}|${st.onlyRoles}`;
    const keep = panelKey === lastPanel ? car.scrollLeft : 0;
    car.innerHTML = show ? (list.map((x) => card(x, ms)).join("") + lk.map(linkCard).join("")
      || `<p class="car-empty">No company matches.</p>`) : "";
    car.scrollLeft = keep;
    lastPanel = panelKey;
    car.querySelectorAll("button.cc").forEach((b) => { b.onclick = () => {
      st.co = st.co === b.dataset.v ? "" : b.dataset.v;   // a second click lets go
      open.clear(); save(); setHash(); render();
      document.querySelector(".tbar").scrollIntoView({ behavior: "smooth", block: "start" });
    }; });
    arrows();
  }
  function arrows() {
    const car = $("car"), max = car.scrollWidth - car.clientWidth - 2;
    $("carPrev").disabled = car.scrollLeft <= 2;
    $("carNext").disabled = car.scrollLeft >= max;
    car.classList.toggle("fade-l", car.scrollLeft > 2);
    car.classList.toggle("fade-r", car.scrollLeft < max);
  }
  const slide = (dir) => { const car = $("car"); car.scrollBy({ left: dir * car.clientWidth * 0.85, behavior: "smooth" }); };
  function setHash() { history.replaceState(null, "", st.co ? `#${st.co}` : st.sector ? `#${st.sector}` : location.pathname + location.search); }

  // ---- drawing --------------------------------------------------------------------------------------------------
  const open = new Set();
  const moreCount = () => ["kind", "fresh", "hideDone"].filter((k) => st[k] !== DEFAULTS[k]).length;
  function render() {
    if (data && !known(st.co)) st.co = "";
    if (st.co && sectorOf[st.co] && !st.coq) st.sector = sectorOf[st.co];
    const cos = data ? data.companies : [];
    const ms = (k) => rowsOf(k).filter((j) => j.check.verdict === "ok").length;
    directory(cos, ms);
    const c = coOf(st.co);
    const read = cos.filter((x) => x.at).length;
    const clear = `<button class="linkbtn" id="scopeClear" type="button">Show all Boston roles</button>`;
    $("dirNote").innerHTML = !data ? "Loading…" : c
      ? `Roles below: <b>${esc(c.name)}</b> · ${c.big ? "its full list (Companies page), Massachusetts places" : `its own ${esc(KIND[c.kind] || c.kind)} job board, Massachusetts roles`} · ${c.at ? `read ${ago(c.at)}` : "not read yet"} · ${clear}`
      : st.sector
      ? `Roles below: every <b>${SECTOR[st.sector]}</b> company · pick a company to narrow it · ${clear}`
      : `Roles below: every Boston company · ${cos.filter((x) => x.n).length} have Massachusetts roles now · ${read} of ${cos.length} read so far, the rest over the next updates`;
    if ($("scopeClear")) $("scopeClear").onclick = () => { st.co = ""; st.sector = ""; st.coq = ""; $("coq").value = ""; open.clear(); save(); setHash(); render(); };
    $("dirSub").textContent = data ? `${cos.length + (data.links || []).length} companies · built ${ago(data.at)}` : "";
    $("supd").textContent = data ? `Boston built ${ago(data.at)}` : "Loading…";
    const all = rowsOf(st.co, st.sector);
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
  UI.toggle($("onlyRoles"), st.onlyRoles, (v) => { st.onlyRoles = v; save(); render(); });
  $("carPrev").onclick = () => slide(-1);
  $("carNext").onclick = () => slide(1);
  $("car").addEventListener("scroll", arrows, { passive: true });
  window.addEventListener("resize", arrows);
  $("car").addEventListener("keydown", (e) => {
    if (e.key === "ArrowRight" && e.target === e.currentTarget) { e.preventDefault(); slide(1); }
    if (e.key === "ArrowLeft" && e.target === e.currentTarget) { e.preventDefault(); slide(-1); }
  });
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
  window.addEventListener("hashchange", () => { fromHash(); open.clear(); save(); render(); });
  UI.bindRows($("jobs"), open, render);
  UI.menus();

  render();
  radarData("boston.json").catch(() => null).then((d) => {
    data = d || { at: 0, companies: [], jobs: [] };
    sectorOf = Object.fromEntries(data.companies.map((x) => [x.key, x.sector]));
    render();
  });
})();
