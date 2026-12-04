// Co-op Intern Radar: the clock and the data API, one Cloudflare Worker (2026-12-04).
//
//   clock   every 30 min (cron in wrangler.toml) it asks GitHub to run update.yml (workflow_dispatch),
//           unless an update run is already queued. Replaces tick.yml's 5.5 h sleeping runner.
//   API     GET  /api/<file>.json   the radar's data, read from Workers KV, cached 60 s, CORS open
//           GET  /api/health        when each file was published and how the last clock tick went
//           PUT  /api/<file>.json   update.yml publishes a checked file (Bearer PUBLISH_TOKEN)
//
// Secrets (wrangler secret put): GH_TOKEN (fine-grained, this repo only, Actions: read & write),
// PUBLISH_TOKEN (random; the same value is the RADAR_PUBLISH_TOKEN Actions secret).
// A failed publish or a missed tick never removes data: KV keeps the last good file and the site shows its age.
// Storage is Workers KV, not R2: KV's free plan needs no card; we write ~6 files x 48 runs + 48 ticks ≈ 340/day,
// under its 1,000 writes/day, and each file is far below KV's 25 MiB value limit.

// Any lowercase name.json (one per company tab, plus jobs and review-queue): adding a company needs no redeploy.
export const FILE_NAME = /^[a-z][a-z0-9-]{0,40}\.json$/;
const INDEX_KEY = "_files.json";   // the names published so far, for /api/health
const CLOCK_KEY = "_clock.json";
const MAX_BYTES = 20 * 1024 * 1024;

const cors = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
  "Access-Control-Allow-Headers": "If-None-Match",
  "Access-Control-Expose-Headers": "ETag, Last-Modified",
};
const json = (body, status = 200, extra = {}) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...cors, ...extra } });

// constant-time compare, so the token cannot be guessed one character at a time
function same(a, b) {
  const x = new TextEncoder().encode(String(a || "")), y = new TextEncoder().encode(String(b || ""));
  let d = x.length ^ y.length;
  for (let i = 0; i < Math.max(x.length, y.length); i++) d |= (x[i] || 0) ^ (y[i] || 0);
  return d === 0 && x.length > 0;
}

async function getFile(env, name, req) {
  const { value, metadata } = await env.DATA.getWithMetadata(name, { type: "text" });
  if (value == null) return json({ error: "not published yet", file: name }, 404);
  const at = (metadata && metadata.at) || 0;
  const etag = `"${at}-${value.length}"`;
  const head = { "Content-Type": "application/json", "Cache-Control": "public, max-age=60", ETag: etag,
    "Last-Modified": new Date(at * 1000).toUTCString(), ...cors };
  if (req.headers.get("If-None-Match") === etag) return new Response(null, { status: 304, headers: head });
  return new Response(req.method === "HEAD" ? null : value, { headers: head });
}

async function putFile(env, name, req) {
  if (!same((req.headers.get("Authorization") || "").replace(/^Bearer /, ""), env.PUBLISH_TOKEN)) {
    return json({ error: "unauthorized" }, 401);
  }
  const text = await req.text();
  if (text.length > MAX_BYTES) return json({ error: "too large" }, 413);
  try {
    const d = JSON.parse(text);
    if (!d || typeof d !== "object" || !Array.isArray(d.jobs)) throw new Error("no jobs list");
  } catch (e) {
    return json({ error: `not a radar file: ${e.message}` }, 400);   // the last good file stays
  }
  await env.DATA.put(name, text, { metadata: { at: Math.floor(Date.now() / 1000), bytes: text.length } });
  const names = (await env.DATA.get(INDEX_KEY, { type: "json" })) || [];
  if (!names.includes(name)) await env.DATA.put(INDEX_KEY, JSON.stringify([...names, name].sort()));
  return json({ ok: true, file: name, bytes: text.length });
}

async function health(env) {
  const files = {};
  for (const f of (await env.DATA.get(INDEX_KEY, { type: "json" })) || []) {
    const { metadata } = await env.DATA.getWithMetadata(f, { type: "text" });
    files[f] = metadata ? { uploaded: metadata.at, bytes: metadata.bytes } : null;
  }
  const clock = await env.DATA.get(CLOCK_KEY, { type: "json" });
  return json({ files, clock, now: Math.floor(Date.now() / 1000) },
    200, { "Cache-Control": "no-store" });
}

export async function tick(env, fetchFn = fetch) {
  const gh = (path, init = {}) => fetchFn(`https://api.github.com/repos/${env.GH_REPO}${path}`, {
    ...init,
    headers: { Authorization: `Bearer ${env.GH_TOKEN}`, Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "coop-intern-radar-clock", ...(init.headers || {}) },
  });
  let result;
  try {
    const q = await gh("/actions/workflows/update.yml/runs?status=queued&per_page=1");
    const queued = q.ok ? (await q.json()).total_count : 0;
    if (queued > 0) {
      result = { ok: true, action: "skipped: an update run is already queued" };
    } else {
      const r = await gh("/actions/workflows/update.yml/dispatches", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ref: "main", inputs: { poll: "auto" } }),
      });
      result = r.status === 204 ? { ok: true, action: "started update" }
        : { ok: false, action: `GitHub said ${r.status}`, detail: (await r.text()).slice(0, 300) };
    }
  } catch (e) {
    result = { ok: false, action: `error: ${e.message}` };
  }
  result.at = Math.floor(Date.now() / 1000);
  await env.DATA.put(CLOCK_KEY, JSON.stringify(result));
  return result;
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    if (req.method === "OPTIONS") return new Response(null, { status: 204, headers: cors });
    if (url.pathname === "/api/health") return health(env);
    const m = url.pathname.match(/^\/api\/([^/]+)$/);
    if (!m || !FILE_NAME.test(m[1]) || m[1].startsWith("_")) {
      return json({ error: "not found", try: "/api/health, /api/<name>.json" }, 404);
    }
    if (req.method === "GET" || req.method === "HEAD") return getFile(env, m[1], req);
    if (req.method === "PUT") return putFile(env, m[1], req);
    return json({ error: "method not allowed" }, 405);
  },
  async scheduled(_event, env, ctx) {
    ctx.waitUntil(tick(env));
  },
};
