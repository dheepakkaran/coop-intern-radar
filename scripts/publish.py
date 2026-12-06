"""Publish the built data files to the radar API (Cloudflare Worker + R2), checking each one first.

    python scripts/publish.py site/data          (needs RADAR_API and RADAR_PUBLISH_TOKEN; without them: skip)

A file that is the same as the live copy is not sent (Workers KV free plan: 1,000 writes a day).
A file is held back (the API keeps serving the last good one) when it is not a radar file, or when it suddenly
has no jobs while the live copy has some: a page or parser that changed must not empty a tab. Holding back is a
warning, not a failure: the run still saves the seen store and the data branch.
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request

FILE_NAME = re.compile(r"^[a-z][a-z0-9-]{0,40}\.json$")   # the Worker accepts the same names
EMPTY_GUARD = 5   # a live list this long that turns empty is held back


def jobs_of(d) -> list | None:
    return d.get("jobs") if isinstance(d, dict) and isinstance(d.get("jobs"), list) else None


def verdict(new_text: str, live: dict | None) -> tuple[bool, str]:
    """(publish?, why) for one file."""
    try:
        new = json.loads(new_text)
    except ValueError as e:
        return False, f"not JSON ({e})"
    jobs = jobs_of(new)
    if jobs is None:
        return False, "no jobs list"
    old = jobs_of(live) if live else None
    if not jobs and old and len(old) >= EMPTY_GUARD:
        return False, f"0 jobs now, {len(old)} live: held back (parser or page change?)"
    return True, f"{len(jobs)} jobs" + (f" (live {len(old)})" if old is not None else "")


def _req(url, token=None, data=None, method="GET"):
    r = urllib.request.Request(url, data=data, method=method,
                               headers={"Content-Type": "application/json", "User-Agent": "coop-intern-radar",
                                        **({"Authorization": f"Bearer {token}"} if token else {})})
    with urllib.request.urlopen(r, timeout=30) as resp:
        return resp.status, resp.read()


def publish(data_dir: str, api: str, token: str, req=_req) -> dict:
    api = api.rstrip("/")
    out = {}
    for f in sorted(x for x in os.listdir(data_dir) if FILE_NAME.match(x)):
        p = os.path.join(data_dir, f)
        text = open(p).read()
        try:
            _, body = req(f"{api}/api/{f}")
            live = json.loads(body)
        except (urllib.error.URLError, ValueError, OSError):
            live = None   # not published yet, or the API is down: the PUT below says which
        ok, why = verdict(text, live)
        if ok and live is not None and json.loads(text) == live:
            out[f] = "unchanged, not sent"   # Workers KV free plan: 1,000 writes a day, so only changed files go
            print(f"{f}: unchanged, not sent")
            continue
        if ok:
            try:
                req(f"{api}/api/{f}", token, text.encode(), "PUT")
                why = "published, " + why
            except (urllib.error.URLError, OSError) as e:
                ok, why = False, f"PUT failed: {e}"
        out[f] = why
        print(("" if ok else "::warning::") + f"{f}: {why}")
    return out


if __name__ == "__main__":
    api, token = os.environ.get("RADAR_API", ""), os.environ.get("RADAR_PUBLISH_TOKEN", "")
    if not (api and token):
        print("RADAR_API / RADAR_PUBLISH_TOKEN not set: API publish skipped (Pages still has the data).")
        sys.exit(0)
    publish(sys.argv[1] if len(sys.argv) > 1 else "site/data", api, token)
