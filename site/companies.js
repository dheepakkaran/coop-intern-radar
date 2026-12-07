// Companies page: every internship at one company. Amazon and Google are read in full from their own career
// sites (data/<co>.json, any age, master's check per role); other big companies show their roles from the job
// boards and lists in the last 2 days (data/jobs.json). Rows are drawn by UI.row, like the Job boards page.
(() => {
  "use strict";
  const { $, store, marks, esc, ago, dateText, fullDate } = UI;
  const DEFAULTS = { kind: "all", fresh: false, hideDone: false };
  const st = Object.assign({ co: "", cat: "", view: "", coq: "", sort: "updated", ms: true, q: "", ...DEFAULTS }, store.get("radar.companies", {}));
  if (!st.v2) { st.ms = true; st.v2 = 1; }   // 2026-12-04: "fits me" on by default, once, over older saved settings
  if (!st.v3) { st.co = ""; st.v3 = 1; }     // 2026-12-06: categories; start from every company, not Amazon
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
    ["scaleai", "Scale AI", "Scale AI's own Greenhouse job board · intern and student roles, US only · posted and updated times · read every 2 h"],
    ["perplexity", "Perplexity", "Perplexity's own Ashby job board · intern and student roles, US only · published time only · read every 2 h"],
    ["cohere", "Cohere", "Cohere's own Ashby job board · intern and student roles, US only · published time only · read every 2 h"],
    ["physicalintelligence", "Physical Intelligence", "Physical Intelligence's own Ashby job board · intern and student roles, US only · published time only · read every 2 h"],
    ["snowflake", "Snowflake", "Snowflake's own Ashby job board · intern and student roles, US only · published time only · read every 2 h"],
    ["mongodb", "MongoDB", "MongoDB's own Greenhouse job board · intern and student roles, US only · posted and updated times · read every 2 h"],
    ["datadog", "Datadog", "Datadog's own Greenhouse job board · intern and student roles, US only · posted and updated times · read every 2 h"],
    ["notion", "Notion", "Notion's own Ashby job board · intern and student roles, US only · published time only · read every 2 h"],
    ["oracle", "Oracle", "Oracle's own careers site (Oracle Cloud) · intern / co-op titles, US only · read every 6 h, each description read once", /^oracle\b/i],
    ["point72", "Point72", "Point72's own Greenhouse job board · intern and student roles, US only · posted and updated times · read every 2 h"],
    ["toast", "Toast", "Toast's own Greenhouse job board · intern and student roles, US only · posted and updated times · read every 2 h"],
    ["drw", "DRW", "DRW's own Greenhouse job board · intern and student roles, US only · posted and updated times · read every 2 h"],
    ["ramp", "Ramp", "Ramp's own Ashby job board · intern and student roles, US only · published time only · read every 2 h"],
    ["brex", "Brex", "Brex's own Greenhouse job board · intern and student roles, US only · posted and updated times · read every 2 h"],
    ["klaviyo", "Klaviyo", "Klaviyo's own Greenhouse job board · intern and student roles, US only · posted and updated times · read every 2 h"],
    ["lightmatter", "Lightmatter", "Lightmatter's own Greenhouse job board · intern and student roles, US only · posted and updated times · read every 2 h"],
    ["samsungsemi", "Samsung Semiconductor", "Samsung Semiconductor's own Greenhouse job board · intern and student roles, US only · posted and updated times · read every 2 h"],
    ["samsung", "Samsung", "Samsung's own Workday site (Samsung Research America and other US units) · its Intern job type, US only · read every 6 h, each description read once"],
    ["waymo", "Waymo", "Waymo's own Greenhouse job board · intern and student roles, US only · posted and updated times · read every 2 h"],
    ["skydio", "Skydio", "Skydio's own Ashby job board · intern and student roles, US only · published time only · read every 2 h"],
    ["figureai", "Figure AI", "Figure AI's own Greenhouse job board · intern and student roles, US only · posted and updated times · read every 2 h"],
    ["zoox", "Zoox", "Zoox's own Lever job board · intern and student roles, US only · posted time · read every 2 h"],
    ["reliablerobotics", "Reliable Robotics", "Reliable Robotics's own Ashby job board · intern and student roles, US only · published time only · read every 2 h"],
    ["shieldai", "Shield AI", "Shield AI's own Ashby job board · intern and student roles, US only · published time only · read every 2 h"],
    ["toyota-research-institute", "Toyota Research Institute", "Toyota Research Institute's own Lever job board · intern and student roles, US only · posted time · read every 2 h"],
    ["sharkninja", "SharkNinja", "SharkNinja's own Greenhouse job board · intern and student roles, US only · posted and updated times · read every 2 h"],
  ];
  const RECENT = [
    ["meta", "Meta", /^(meta\b|facebook)/i],
    ["tesla", "Tesla", /^tesla/i],
    ["ibm", "IBM", /^ibm\b/i],
    ["netflix", "Netflix", /^netflix/i],
    ["cisco", "Cisco", /^cisco/i],
    ["servicenow", "ServiceNow", /^servicenow/i],
    ["tiktok", "TikTok", /^(tiktok|bytedance)/i],
  ];
  const isFull = (co) => FULL.some(([k]) => k === co);
  // A big company whose own site has not been read yet (it slows readers down) shows its job-board roles instead;
  // the 4th field is the company-name pattern for that (Microsoft, Qualcomm).
  const hasFull = (co) => isFull(co) && (!(FULL.find(([k]) => k === co)[3]) || !!(full[co] && full[co].at));
  const boardRx = (co) => (FULL.find(([k]) => k === co) || RECENT.find(([k]) => k === co))[FULL.some(([k]) => k === co) ? 3 : 2];
  const known = (co) => isFull(co) || RECENT.some(([k]) => k === co);

  // ---- categories: one per company (what it mainly does), tags for the rest ------------------------------------
  const CATS = [
    ["ai", "AI labs", "Frontier model labs"],
    ["big", "Big tech", "The largest platforms"],
    ["chips", "Chips & hardware", "Semiconductors, devices, EVs"],
    ["cloud", "Cloud, data & infra", "Cloud, data, networks, SaaS"],
    ["fin", "Fintech", "Payments, trading, crypto"],
    ["consumer", "Consumer & creative", "Apps, marketplaces, design"],
    ["robotics", "Robotics & autonomy", "Self-driving, drones, robots"],
  ];
  const META = {
    openai: ["ai", ["LLMs", "Research"]], anthropic: ["ai", ["LLMs", "Research", "Safety"]],
    amazon: ["big", ["Cloud", "AI", "Retail"]], google: ["big", ["AI", "Cloud", "Search"]], apple: ["big", ["Hardware", "Devices"]],
    microsoft: ["big", ["AI", "Cloud"]], meta: ["big", ["AI", "Social"]],
    nvidia: ["chips", ["AI", "GPUs"]], intel: ["chips", ["CPUs", "Fabs"]], qualcomm: ["chips", ["Mobile", "Wireless"]], amd: ["chips", ["AI", "GPUs", "CPUs"]],
    ti: ["chips", ["Analog", "Embedded"]], micron: ["chips", ["Memory"]], analogdevices: ["chips", ["Analog", "Boston"]],
    marvell: ["chips", ["Networking"]], broadcom: ["chips", ["Networking", "Software"]], tesla: ["robotics", ["EVs", "Robotics"]],
    databricks: ["cloud", ["AI", "Data"]], cloudflare: ["cloud", ["Networking", "Security"]], dropbox: ["cloud", ["Storage"]],
    salesforce: ["cloud", ["SaaS", "AI"]], ibm: ["cloud", ["AI", "Consulting"]], cisco: ["cloud", ["Networking", "Security"]],
    stripe: ["fin", ["Payments"]], robinhood: ["fin", ["Trading"]], coinbase: ["fin", ["Crypto"]],
    airbnb: ["consumer", ["Marketplace"]], pinterest: ["consumer", ["Social"]], lyft: ["consumer", ["Mobility"]],
    netflix: ["consumer", ["Streaming"]], adobe: ["consumer", ["Creative", "AI"]], figma: ["consumer", ["Design"]],
    scaleai: ["ai", ["Data", "Evals"]], perplexity: ["ai", ["Search", "LLMs"]], cohere: ["ai", ["LLMs", "Enterprise"]],
    physicalintelligence: ["ai", ["Robotics", "Research"]],
    snowflake: ["cloud", ["Data", "AI"]], mongodb: ["cloud", ["Databases"]], datadog: ["cloud", ["Observability", "Boston"]],
    notion: ["cloud", ["SaaS", "AI"]], servicenow: ["cloud", ["SaaS", "AI"]], oracle: ["cloud", ["Cloud", "Databases"]],
    point72: ["fin", ["Trading", "Quant"]], drw: ["fin", ["Trading", "Quant"]], toast: ["fin", ["Payments", "Boston"]],
    ramp: ["fin", ["Payments"]], brex: ["fin", ["Payments"]], klaviyo: ["cloud", ["SaaS", "Boston"]],
    lightmatter: ["chips", ["Photonics", "AI", "Boston"]], samsungsemi: ["chips", ["Memory", "Fabs"]], samsung: ["chips", ["Devices", "Wireless"]],
    waymo: ["robotics", ["Self-driving", "AI"]], skydio: ["robotics", ["Drones"]], figureai: ["robotics", ["Humanoids"]],
    zoox: ["robotics", ["Self-driving"]], reliablerobotics: ["robotics", ["Aviation"]], shieldai: ["robotics", ["Drones", "Defense"]],
    "toyota-research-institute": ["robotics", ["Research", "Boston"]], sharkninja: ["consumer", ["Devices", "Boston"]],
    tiktok: ["consumer", ["Social"]],
  };
  const VIEWS = [
    ["hiring", "Hiring now", "Has at least one intern or co-op role open", "at least one role open", '<path d="M4 12h3l2-6 4 12 2-6h5"/>'],
    ["fit", "Best fit for me", "Has roles open to a master's student (AI/ML, Data or Software, May 2028)", "roles open to a master's student, most first", '<path d="m5 12 4.5 4.5L19 7"/>'],
    ["coop", "Co-op", "Has co-op roles", "co-op roles, most first", '<path d="M8 7h11M8 12h11M8 17h11M4 7h.01M4 12h.01M4 17h.01"/>'],
    ["boston", "Boston roles", "Has a role in Massachusetts", "roles in Massachusetts, most first", '<path d="M12 21s-6-5.6-6-11a6 6 0 0 1 12 0c0 5.4-6 11-6 11z"/><circle cx="12" cy="10" r="2"/>'],
  ];
  const catOf = (k) => (META[k] || ["big"])[0];
  const tagsOf = (k) => (META[k] || [, []])[1];
  function fromHash() {
    const k = decodeURIComponent(location.hash.slice(1)).toLowerCase();
    if (!k) return;
    st.coq = "";
    if ($("coq")) $("coq").value = "";
    if (CATS.some(([c]) => c === k)) { st.cat = k; st.view = ""; st.co = ""; }
    else if (VIEWS.some(([v]) => v === k)) { st.view = k; st.cat = ""; st.co = ""; }
    else if (known(k)) st.co = k;
  }
  fromHash();
  if (st.co && !known(st.co)) st.co = "";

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
  const ALL_KEYS = [...FULL.map(([k]) => k), ...RECENT.map(([k]) => k)];
  const nameOf = (k) => (FULL.find(([x]) => x === k) || RECENT.find(([x]) => x === k))[1];
  const MA = /\bMA\b|Massachusetts|\bBoston\b|\bCambridge, MA/;
  const statsOf = (k) => {
    const r = rowsOf(k);
    return { n: r.length, fit: r.filter((j) => j.check.verdict === "ok").length, coop: r.filter((j) => j.kind === "co-op").length,
      ma: r.filter((j) => MA.test(j.location || "")).length };
  };
  const inView = (k, v, x = statsOf(k)) => (v === "hiring" ? x.n > 0 : v === "fit" ? x.fit > 0 : v === "coop" ? x.coop > 0 : v === "boston" ? x.ma > 0 : true);
  function scopeKeys() {   // the companies whose roles the list shows
    if (st.co) return [st.co];
    if (st.cat) return ALL_KEYS.filter((k) => catOf(k) === st.cat);
    if (st.view) return ALL_KEYS.filter((k) => inView(k, st.view));
    return ALL_KEYS;
  }
  function scopeRows() {
    const rows = scopeKeys().flatMap((k) => rowsOf(k));
    if (st.view === "boston") return rows.filter((j) => MA.test(j.location || ""));   // a company picked in a view keeps the view's roles
    if (st.view === "coop") return rows.filter((j) => j.kind === "co-op");
    return rows;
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
  const icon = (body) => `<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true">${body}</svg>`;
  const CAT_ICON = {
    ai: '<path d="M12 3v3M12 18v3M3 12h3M18 12h3M6.3 6.3l2.1 2.1M15.6 15.6l2.1 2.1M6.3 17.7l2.1-2.1M15.6 8.4l2.1-2.1"/><circle cx="12" cy="12" r="3"/>',
    big: '<path d="M4 20V5l8-2v17M12 9h8v11M7 8h2M7 12h2M7 16h2M15 13h2M15 17h2"/>',
    chips: '<rect x="7" y="7" width="10" height="10" rx="1.5"/><path d="M10 3v4M14 3v4M10 17v4M14 17v4M3 10h4M3 14h4M17 10h4M17 14h4"/>',
    cloud: '<path d="M7 18a4 4 0 0 1-.6-7.96A5.5 5.5 0 0 1 17 8.5a4.5 4.5 0 0 1 0 9.5z"/>',
    fin: '<path d="M4 19h16M6 15l4-5 3 3 5-6"/><path d="M15 7h3v3"/>',
    consumer: '<rect x="7" y="3" width="10" height="18" rx="2.5"/><path d="M11 18h2"/>',
  };
  const initials = (name) => name.replace(/[^A-Za-z0-9 &]/g, " ").split(/\s+/).filter((w) => w && w !== "&").slice(0, 2).map((w) => w[0]).join("").toUpperCase();
  let lastPanel = "";
  const go = () => { open.clear(); save(); setHash(); render(); };
  function setHash() { history.replaceState(null, "", st.co ? `#${st.co}` : st.cat ? `#${st.cat}` : st.view ? `#${st.view}` : location.pathname + location.search); }

  function companyCard(k, x) {
    const read = isFull(k) && full[k] && full[k].at;
    const src = hasFull(k) ? "Full list" : "Last 2 days";
    const tip = `${nameOf(k)} · ${CATS.find(([c]) => c === catOf(k))[1]}${tagsOf(k).length ? ` · ${tagsOf(k).join(", ")}` : ""} · ${
      hasFull(k) ? `its own site, every US intern role${read ? ` · read ${ago(full[k].at)}` : ""}` : "job boards and lists, last 2 days"}`;
    const loaded = (isFull(k) && k in full) || (!hasFull(k) && board);
    return `<button class="cc s-${catOf(k)} ${k === st.co ? "on" : ""} ${x.n ? "" : "zero"}" data-v="${k}" type="button" aria-pressed="${k === st.co}" title="${esc(tip)}">
      <span class="av">${esc(initials(nameOf(k)))}</span>
      <span class="cc-b"><b>${esc(nameOf(k))}</b><small>${esc([src, ...tagsOf(k).slice(0, 2)].join(" · "))}</small></span>
      <span class="cc-n"><b>${loaded ? x.n : "–"}</b>${x.fit ? `<em>${x.fit} fit</em>` : `<i>${x.n === 1 ? "role" : "roles"}</i>`}</span></button>`;
  }

  function directory() {
    const stats = Object.fromEntries(ALL_KEYS.map((k) => [k, statsOf(k)]));
    const loaded = !!board || Object.keys(full).length > 0;
    // quick views
    $("views").innerHTML = `<span class="views-l">Quick views</span>` + VIEWS.map(([v, label, tip, , ic]) => {
      const n = ALL_KEYS.filter((k) => inView(k, v, stats[k])).length;
      const on = st.view === v && !st.coq;
      return `<button class="vw ${on ? "on" : ""}" data-v="${v}" type="button" aria-pressed="${on}" title="${esc(tip)}">${icon(ic)}${label}<span>${loaded ? n : "–"}</span></button>`;
    }).join("");
    $("views").querySelectorAll(".vw").forEach((b) => { b.onclick = () => {
      const v = b.dataset.v, closing = st.view === v && !st.coq;
      st.view = closing ? "" : v; st.cat = "";
      if (st.coq) { st.coq = ""; $("coq").value = ""; }
      if (st.co && st.view && !inView(st.co, st.view)) st.co = "";
      go();
    }; });
    // category cards
    $("cats").innerHTML = CATS.map(([c, label, blurb]) => {
      const keys = ALL_KEYS.filter((k) => catOf(k) === c);
      const roles = keys.reduce((t, k) => t + stats[k].n, 0), fit = keys.reduce((t, k) => t + stats[k].fit, 0);
      const on = st.cat === c && !st.coq;
      return `<button class="cat s-${c} ${on ? "on" : ""}" data-v="${c}" type="button" role="tab" aria-selected="${on}" aria-expanded="${on}" aria-controls="cpanel">
        <span class="cat-h"><span class="cat-i">${icon(CAT_ICON[c])}</span><b>${label}</b></span>
        <small class="cat-d">${blurb}</small>
        <span class="cat-n"><span><b>${keys.length}</b> ${keys.length === 1 ? "company" : "companies"}</span><span><b>${loaded ? roles : "–"}</b> roles</span>${fit ? `<em>${fit} fit</em>` : ""}</span>
        <span class="cat-chev" aria-hidden="true"></span></button>`;
    }).join("");
    $("cats").querySelectorAll(".cat").forEach((b) => { b.onclick = () => {
      const c = b.dataset.v, closing = st.cat === c && !st.coq;
      st.cat = closing ? "" : c; st.view = "";
      if (st.coq) { st.coq = ""; $("coq").value = ""; }
      if (st.co && st.cat && catOf(st.co) !== st.cat) st.co = "";
      go();
    }; });
    // the panel: a category, a quick view, or the companies a search finds
    const word = st.coq.toLowerCase();
    const show = !!(st.cat || st.view || word);
    const keys = ALL_KEYS.filter((k) => (word ? `${nameOf(k)} ${tagsOf(k).join(" ")} ${CATS.find(([c]) => c === catOf(k))[1]}`.toLowerCase().includes(word)
      : st.cat ? catOf(k) === st.cat : st.view ? inView(k, st.view, stats[k]) : false));
    const metric = (k) => (st.view === "coop" ? stats[k].coop : st.view === "boston" ? stats[k].ma : stats[k].fit);
    keys.sort((a, b) => metric(b) - metric(a) || stats[b].n - stats[a].n || nameOf(a).localeCompare(nameOf(b)));
    $("cpanel").className = `cpanel ${show ? "open" : ""} ${st.cat && !word ? `s-${st.cat}` : ""}`;
    $("cpanel").setAttribute("aria-hidden", String(!show));
    const vw = VIEWS.find(([v]) => v === st.view), ct = CATS.find(([c]) => c === st.cat);
    $("cpTitle").innerHTML = word ? `<b>Matches for “${esc(st.coq)}”</b><span>${keys.length} ${keys.length === 1 ? "company" : "companies"}</span>`
      : ct ? `<b>${ct[1]}</b><span>${keys.filter((k) => stats[k].n).length} hiring now · ${keys.length} companies</span>`
      : vw ? `<b>${vw[1]}</b><span>${keys.length} ${keys.length === 1 ? "company" : "companies"} · ${vw[3]}</span>` : "";
    const car = $("car");
    const panelKey = `${st.cat}|${st.view}|${word}`;
    const keep = panelKey === lastPanel ? car.scrollLeft : 0;
    car.classList.toggle("one", keys.length <= 6);
    car.innerHTML = show ? keys.map((k) => companyCard(k, stats[k])).join("") || `<p class="car-empty">No company matches.</p>` : "";
    car.scrollLeft = keep;
    lastPanel = panelKey;
    car.querySelectorAll("button.cc").forEach((b) => { b.onclick = () => {
      st.co = st.co === b.dataset.v ? "" : b.dataset.v;
      go();
      document.querySelector(".tbar").scrollIntoView({ behavior: "smooth", block: "start" });
    }; });
    arrows();
    $("dirSub").textContent = `${ALL_KEYS.length} companies · ${FULL.length} read in full`;
  }
  function arrows() {
    const car = $("car"), max = car.scrollWidth - car.clientWidth - 2;
    $("carPrev").disabled = car.scrollLeft <= 2;
    $("carNext").disabled = car.scrollLeft >= max;
    car.classList.toggle("fade-l", car.scrollLeft > 2);
    car.classList.toggle("fade-r", car.scrollLeft < max);
  }
  const slide = (dir) => { const car = $("car"); car.scrollBy({ left: dir * car.clientWidth * 0.85, behavior: "smooth" }); };

  function render() {
    directory();
    const fullCo = st.co && hasFull(st.co) ? FULL.find(([k]) => k === st.co) : null;
    const name = st.co ? nameOf(st.co) : "";
    const src = st.co ? full[st.co] : null;
    const clear = `<button class="linkbtn" id="scopeClear" type="button">Show every company</button>`;
    const ct = CATS.find(([c]) => c === st.cat), vw = VIEWS.find(([v]) => v === st.view);
    $("coSrc").innerHTML = st.co
      ? (fullCo ? `Roles below: <b>${esc(name)}</b> · every US internship on its own site, any age · ${esc(fullCo[2])} · ${src && src.at ? `read ${ago(src.at)}` : "loading…"}`
        : `Roles below: <b>${esc(name)}</b> · roles from the job boards and lists in the last 2 days (${isFull(st.co) ? "its own site has not been read yet: it slows readers down, the next read tries again" : "its own site is not read in full yet"})`)
        + (st.view === "boston" ? " · <b>Massachusetts roles only</b>" : st.view === "coop" ? " · <b>co-op roles only</b>" : "") + ` · ${clear}`
      : ct ? `Roles below: every <b>${ct[1]}</b> company together · pick a company to narrow it · ${clear}`
      : vw ? `Roles below: <b>${vw[1]}</b>${st.view === "boston" ? " · only the Massachusetts roles" : st.view === "coop" ? " · only the co-op roles" : ""} · ${clear}`
      : `Roles below: every company together · open a category or a quick view to narrow it`;
    if ($("scopeClear")) $("scopeClear").onclick = () => { st.co = ""; st.cat = ""; st.view = ""; st.coq = ""; $("coq").value = ""; go(); };
    $("supd").textContent = src && src.at ? `${name} read ${ago(src.at)}` : board ? `Updated ${ago(board.meta.generated)}` : "Loading…";

    const all = scopeRows();
    const n = (f) => all.filter(f).length;
    $("kRoles").textContent = all.length;
    $("kNew").textContent = n((j) => freshOf(j) === "new");
    $("kUpd").textContent = n((j) => freshOf(j) === "upd");
    $("kMs").textContent = n((j) => j.check.verdict === "ok");
    const list = visible(all);
    const loading = st.co ? (isFull(st.co) && !(st.co in full) ? true : fullCo ? !src : !board) : !board && !Object.keys(full).length;
    $("jobs").innerHTML = list.map((j) => UI.row(model(j), open.has(j.key))).join("");
    $("empty").hidden = loading || list.length > 0;
    // a full list with no student roles at all says so, instead of blaming the filters
    $("emptyMsg").textContent = all.length ? "No roles match these filters." : st.co ? `${name} has no US intern or student roles open right now.` : "No roles open here right now.";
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
  $("coq").value = st.coq;
  $("coq").oninput = (e) => { st.coq = e.target.value.trim(); save(); render(); };
  $("carPrev").onclick = () => slide(-1);
  $("carNext").onclick = () => slide(1);
  $("car").addEventListener("scroll", arrows, { passive: true });
  window.addEventListener("resize", arrows);
  $("car").addEventListener("keydown", (e) => {
    if (e.target !== e.currentTarget) return;
    if (e.key === "ArrowRight") { e.preventDefault(); slide(1); }
    if (e.key === "ArrowLeft") { e.preventDefault(); slide(-1); }
  });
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
  const get = (name) => radarData(name).catch(() => null);   // API, then the data branch, then the Pages copy (data.js)
  FULL.forEach(([k]) => get(`${k}.json`).then((d) => { full[k] = d || { at: 0, jobs: [] }; render(); }));
  get("jobs.json").then((d) => { board = d || { meta: { generated: 0 }, jobs: [] }; render(); });
})();
