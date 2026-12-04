// node cloud/worker/test.mjs  — the Worker against a fake Workers KV and a fake GitHub API.
import assert from "node:assert/strict";
import worker, { tick } from "./src/index.js";

function fakeKV() {   // the Workers KV calls the Worker uses
  const m = new Map();
  return {
    m,
    async get(k, o) { const v = m.get(k); return v ? (o?.type === "json" ? JSON.parse(v.text) : v.text) : null; },
    async getWithMetadata(k) { const v = m.get(k); return v ? { value: v.text, metadata: v.meta } : { value: null, metadata: null }; },
    async put(k, text, o) { m.set(k, { text, meta: o?.metadata || null }); },
  };
}
const env = { DATA: fakeKV(), PUBLISH_TOKEN: "s3cret", GH_TOKEN: "t", GH_REPO: "o/r" };
const call = (path, init) => worker.fetch(new Request(`https://w.dev${path}`, init), env);

// not published yet, unknown file
assert.equal((await call("/api/amazon.json")).status, 404);
assert.equal((await call("/api/secrets.json")).status, 404);
// publish needs the token, and a radar file
assert.equal((await call("/api/amazon.json", { method: "PUT", body: '{"jobs":[]}' })).status, 401);
assert.equal((await call("/api/amazon.json", { method: "PUT", body: '{"jobs":[]}', headers: { Authorization: "Bearer nope" } })).status, 401);
const auth = { Authorization: "Bearer s3cret" };
assert.equal((await call("/api/amazon.json", { method: "PUT", body: "not json", headers: auth })).status, 400);
assert.equal((await call("/api/amazon.json", { method: "PUT", body: '{"rows":[]}', headers: auth })).status, 400);
assert.equal((await call("/api/amazon.json", { method: "PUT", body: '{"at":1,"jobs":[{"t":1}]}', headers: auth })).status, 200);
// a bad publish keeps the last good file
await call("/api/amazon.json", { method: "PUT", body: "{broken", headers: auth });
let r = await call("/api/amazon.json");
assert.equal(r.status, 200);
assert.equal(r.headers.get("Access-Control-Allow-Origin"), "*");
assert.deepEqual(JSON.parse(await r.text()), { at: 1, jobs: [{ t: 1 }] });
// ETag -> 304
r = await call("/api/amazon.json", { headers: { "If-None-Match": r.headers.get("ETag") } });
assert.equal(r.status, 304);
// writes are not allowed with other methods
assert.equal((await call("/api/amazon.json", { method: "DELETE" })).status, 405);

// clock: starts update, skips when one is queued, records failures
const gh = (queued, dispatch = 204) => async (url, init) => {
  if (url.includes("/runs?status=queued")) return new Response(JSON.stringify({ total_count: queued }));
  assert.match(url, /\/repos\/o\/r\/actions\/workflows\/update\.yml\/dispatches$/);
  assert.equal(JSON.parse(init.body).ref, "main");
  return new Response(dispatch === 204 ? null : "Bad credentials", { status: dispatch });
};
assert.equal((await tick(env, gh(0))).action, "started update");
assert.match((await tick(env, gh(1))).action, /already queued/);
const bad = await tick(env, gh(0, 401));
assert.equal(bad.ok, false);
assert.match(bad.action, /401/);
const h = await (await call("/api/health")).json();
assert.equal(h.clock.ok, false);
assert.ok(h.files["amazon.json"].uploaded > 0 && !("google.json" in h.files));
assert.equal((await call("/api/_files.json")).status, 404);          // internal keys are not served
assert.equal((await call("/api/nvidia.json")).status, 404);          // any name is allowed, 404 until published

console.log("worker: all checks passed");
