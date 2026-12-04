// Shared pieces of the Job boards and Companies pages: storage, formatting, the role row, the picker strip,
// the Filters menu. Both pages draw roles through UI.row(model) so they look and behave the same.
window.UI = (() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const store = {
    get(k, d) { try { const v = localStorage.getItem(k); return v ? JSON.parse(v) : d; } catch { return d; } },
    set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private mode */ } },
  };
  const marks = store.get("radar.marks", {});   // key -> save | applied | skip, shared by both pages
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  // only real web links become clickable (outside feeds could carry javascript: or data: URLs)
  const safeUrl = (u) => (/^https?:\/\//i.test(String(u || "")) ? u : "#");
  const ago = (t) => {
    const s = Date.now() / 1000 - t;
    if (s < 3600) return `${Math.max(1, Math.round(s / 60))}m ago`;
    if (s < 86400) return `${Math.round(s / 3600)}h ago`;
    return `${Math.round(s / 86400)}d ago`;
  };
  const dateText = (t) => new Date(t * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric" });
  const cap = (s) => String(s || "").replace(/^./, (c) => c.toUpperCase());
  const fullDate = (t) => new Date(t * 1000).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
  const svg = (d, w = 16) => `<svg viewBox="0 0 16 16" width="${w}" height="${w}" aria-hidden="true">${d}</svg>`;
  const ICON = {
    save: svg('<path d="M4.5 2.5h7v11L8 11l-3.5 2.5z"/>'),
    applied: svg('<path d="m3.5 8.5 3 3 6-7"/>'),
    skip: svg('<path d="m4.5 4.5 7 7m0-7-7 7"/>'),
    chev: svg('<path d="m4.5 6.5 3.5 3.5 3.5-3.5"/>'),
    ext: svg('<path d="M6.5 3.5h-3v9h9v-3M9 3.5h3.5V7M12.5 3.5 7 9"/>', 12),
    search: svg('<circle cx="7" cy="7" r="4.5"/><path d="m13 13-2.8-2.8"/>'),
    filter: svg('<path d="M2.5 4h11M4.5 8h7M6.5 12h3"/>'),
    check: svg('<path d="m3.5 8.5 3 3 6-7"/>', 12),
    dash: svg('<path d="M4 8h8"/>', 12),
    edit: svg('<path d="M3 13h2.5l7-7L10 3.5l-7 7z"/>', 12),
    warn: svg('<path d="M8 4v5M8 11.5v.5"/>', 12),
  };

  // ---- role row ---------------------------------------------------------------------------------------------
  // model: {key, url, title, sub: [..], tags: [{cls, text, tip}], fresh: new|upd|"", checks: [{name, s, word, quote}],
  //         reason: {s, text}, verdict: {cls: ok|warn|no, text, tip}, when: {main, sub, tip}, detail: html}
  const MARKS = [["save", "Save"], ["applied", "Applied"], ["skip", "Skip"]];
  function row(m, isOpen) {
    const mark = marks[m.key] || "";
    const bar = m.checks.map((c) => `<i class="seg-${c.s}" title="${esc(`${c.name}: ${c.word}${c.quote ? `\n“${c.quote}”` : ""}`)}"></i>`).join("");
    const tags = (m.tags || []).map((t) => `<span class="tag ${t.cls || ""}"${t.tip ? ` title="${esc(t.tip)}"` : ""}>${esc(t.text)}</span>`).join("");
    return `<li class="role ${m.fresh || ""}${mark === "applied" || mark === "skip" ? " done" : ""}${isOpen ? " open" : ""}" data-key="${esc(m.key)}">
  <div class="r-role">
    <div class="r-l1"><a class="r-title" href="${esc(safeUrl(m.url))}" target="_blank" rel="noopener noreferrer">${esc(m.title)}</a>${tags}</div>
    <div class="r-sub" title="${esc(m.sub.filter(Boolean).join(" · "))}">${m.sub.filter(Boolean).map((x) => esc(x)).join('<i>·</i>')}</div>
  </div>
  <button class="r-checks" data-open aria-expanded="${!!isOpen}" title="Show every check and the lines they were read from">
    <span class="bar">${bar}</span><span class="why why-${m.reason.s}">${esc(cap(m.reason.text))}</span>
  </button>
  <div class="r-verdict"><span class="pill ${m.verdict.cls}"${m.verdict.tip ? ` title="${esc(m.verdict.tip)}"` : ""}>${esc(m.verdict.text)}</span></div>
  <div class="r-when"${m.when.tip ? ` title="${esc(m.when.tip)}"` : ""}><b>${esc(m.when.main)}</b>${m.when.sub ? `<span>${esc(m.when.sub)}</span>` : ""}</div>
  <div class="r-acts">${MARKS.map(([k, t]) => `<button class="ib${mark === k ? " on" : ""}" data-m="${k}" aria-pressed="${mark === k}" aria-label="${t}" title="${t}">${ICON[k]}</button>`).join("")}
    <button class="ib more" data-open aria-expanded="${!!isOpen}" aria-label="Details" title="Details">${ICON.chev}</button></div>
  <div class="r-detail">${m.detail}<a class="r-open" href="${esc(safeUrl(m.url))}" target="_blank" rel="noopener noreferrer">Open the posting ${ICON.ext}</a></div>
</li>`;
  }
  // clicks on a list of rows: details open / close, Save / Applied / Skip
  function bindRows(list, open, rerender) {
    list.addEventListener("click", (ev) => {
      const li = ev.target.closest(".role");
      if (!li) return;
      const key = li.dataset.key;
      if (ev.target.closest("[data-open]")) {
        if (open.has(key)) open.delete(key); else open.add(key);
        li.classList.toggle("open");
        li.querySelectorAll("[data-open]").forEach((b) => b.setAttribute("aria-expanded", li.classList.contains("open")));
        return;
      }
      const b = ev.target.closest("button[data-m]");
      if (!b) return;
      if (marks[key] === b.dataset.m) delete marks[key]; else marks[key] = b.dataset.m;
      store.set("radar.marks", marks);
      rerender();
    });
  }

  // ---- picker strip: boards or companies, with counts; empty ones are hidden (but the chosen one stays) ------
  function picker(el, items, current, onPick) {
    el.innerHTML = items.filter((x) => x.sep || x.count || x.key === current || x.always).map((x) => x.sep
      ? `<span class="pk-sep" role="separator">${esc(x.sep)}</span>`
      : `<button role="tab" data-v="${esc(x.key)}" aria-selected="${x.key === current}" class="${x.key === current ? "on" : ""}"${x.tip ? ` title="${esc(x.tip)}"` : ""}>${
        esc(x.label)}${x.badge ? `<em>${esc(x.badge)}</em>` : ""}<span>${x.count ?? "…"}</span></button>`).join("");
    el.querySelectorAll("button").forEach((b) => { b.onclick = () => onPick(b.dataset.v); });
  }

  // ---- segmented control, toggle, Filters menu ------------------------------------------------------------------
  function seg(el, value, onSet) {
    el.querySelectorAll("button").forEach((b) => {
      b.classList.toggle("on", b.dataset.v === String(value));
      b.setAttribute("aria-pressed", b.dataset.v === String(value));
      b.onclick = () => onSet(b.dataset.v);
    });
  }
  function toggle(input, value, onSet) {
    input.checked = !!value;
    input.onchange = (e) => onSet(e.target.checked);
  }
  // <details class="fmenu"> closes when you click outside it or press Escape
  function menus() {
    document.addEventListener("click", (e) => {
      document.querySelectorAll("details.fmenu[open]").forEach((d) => { if (!d.contains(e.target)) d.open = false; });
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") document.querySelectorAll("details.fmenu[open]").forEach((d) => { d.open = false; d.querySelector("summary").focus(); });
    });
  }
  const badge = (el, n) => { el.textContent = n || ""; el.hidden = !n; };

  return { $, store, marks, esc, safeUrl, ago, dateText, fullDate, ICON, row, bindRows, picker, seg, toggle, menus, badge };
})();
