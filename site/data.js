// Where the pages read their data (2026-12-04). Three places, tried in order, the first that answers wins:
//   1. the radar API (Cloudflare Worker + Workers KV), published by every update run
//   2. the `data` branch on GitHub (raw), pushed by every update run too
//   3. data/ next to the page: the copy from the last Pages deploy (only changes when the site code does)
// The site keeps working if any one of them is down; each file says when it was read, so old data shows its age.
window.RADAR_API = "https://coop-intern-radar.elumalaisanthakuma-d.workers.dev";   // e.g. "https://coop-intern-radar.<account>.workers.dev" once the Worker is deployed
window.radarData = (() => {
  "use strict";
  const RAW = "https://raw.githubusercontent.com/dheepakkaran/coop-intern-radar/data/";
  const get = async (url, ms) => {
    const c = new AbortController();
    const t = setTimeout(() => c.abort(), ms);
    try {
      const r = await fetch(url, { cache: "no-store", signal: c.signal });
      if (!r.ok) throw new Error(r.status);
      return await r.json();
    } finally {
      clearTimeout(t);
    }
  };
  return async (name) => {
    const tries = [...(window.RADAR_API ? [`${window.RADAR_API.replace(/\/$/, "")}/api/${name}`] : []), RAW + name, `data/${name}`];
    let last;
    for (const u of tries) {
      try { return await get(u, 6000); } catch (e) { last = e; }
    }
    throw last || new Error("no data");
  };
})();
