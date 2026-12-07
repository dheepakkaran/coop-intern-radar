"""Poll company job boards directly through their public ATS APIs.

Boards are discovered from the apply URLs in the intern lists, so we only poll companies that hire interns.
Each fetcher returns jobs in the same shape as radar.sources, plus `countries` (ISO codes / names when the ATS gives them).
Only co-op / intern titles in the US are kept.
"""
import html
import json
import os
import re
import sys
import threading
import time
import zlib
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from . import classify, eligibility, tech
from .sources import UA

ATS_NAMES = {"gh": "Greenhouse", "lever": "Lever", "ashby": "Ashby", "sr": "SmartRecruiters",
             "wd": "Workday", "oracle": "Oracle Cloud", "amazon": "Amazon", "google": "Google", "apple": "Apple"}
WORKERS = {"gh": 8, "lever": 6, "ashby": 6, "sr": 6, "wd": 10, "oracle": 6,
           "amazon": 1, "google": 1, "apple": 1}  # a few requests at a time per ATS
# Big employers with their own career sites (not an ATS the lists' URLs reveal): always watched.
FIXED_BOARDS = {
    "amazon:us": {"ats": "amazon", "token": "us", "company": "Amazon"},
    "google:us": {"ats": "google", "token": "us", "company": "Google"},
    "apple:us": {"ats": "apple", "token": "us", "company": "Apple"},
}

# ---- How often each board is polled (idea from github.com/hemnaath04/job-os: per-board next_check_after) ----
# Boards that answer ETag / 304 (Greenhouse, Lever, Ashby) are checked every run: an unchanged board costs
# one empty 304 reply. The others are checked every run while "hot" (a recent intern job), else every ~3 h.
ETAG_ATS = {"gh", "lever", "ashby"}
HOT_EVERY = 20 * 60          # a little under the 30-min run interval, so a hot board is due every run
COLD_EVERY = 170 * 60
HOT_DAYS = 14                # a board with an intern job posted in the last 14 days is hot
ETAG_MAX_AGE = 24 * 3600     # re-read a full board at least daily (and when the parser changes), 304 or not
PARSE_VERSION = 1            # bump when a fetcher's output changes: cached board results are then re-read
# Workday and Oracle boards live on each company's own host, so more parallel boards still means few requests per host.

BOARD_PATTERNS = [
    ("gh", re.compile(r"(?:job-)?boards\.greenhouse\.io/(?:embed/job_(?:app|board)\?for=)?([A-Za-z0-9_-]+)", re.I)),
    ("gh", re.compile(r"boards-api\.greenhouse\.io/v1/boards/([A-Za-z0-9_-]+)", re.I)),
    ("lever", re.compile(r"(?<!eu\.)jobs\.lever\.co/([A-Za-z0-9_.-]+)", re.I)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([^/?#]+)", re.I)),
    ("sr", re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9_-]+)", re.I)),
    # token = "host|tenant|site"
    ("wd", re.compile(r"//(([\w-]+)\.wd\d+\.myworkdayjobs\.com)/(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)", re.I)),
    ("wd", re.compile(r"//(wd\d+\.myworkdaysite\.com)/(?:[a-z]{2}-[A-Z]{2}/)?recruiting/([\w-]+)/([\w-]+)", re.I)),
    # token = "host|siteNumber"
    ("oracle", re.compile(r"//([\w.-]+\.oraclecloud\.com)/hcmUI/CandidateExperience/[\w-]+/sites/([\w-]+)", re.I)),
]
NOT_A_BOARD = {"embed", "jobs", "v1", "api", "job_app", "job_board", "oneclick-ui"}


def discover(rows: list[tuple[str, str]]) -> dict[str, dict]:
    """[(company, url)] -> {"gh:stripe": {"ats": "gh", "token": "stripe", "company": "Stripe"}}"""
    boards = {}
    for company, url in rows:
        for ats, rx in BOARD_PATTERNS:
            m = rx.search(url or "")
            if not m:
                continue
            if ats == "wd":
                host, tenant, site = m.groups()
                if site.lower() in ("job", "wday", "details", "login"):
                    break
                token = f"{host.lower()}|{tenant.lower()}|{site}"
            elif ats == "oracle":
                token = f"{m.group(1).lower()}|{m.group(2)}"
            else:
                token = urllib.parse.unquote(m.group(1)).strip()
            if token.lower() in NOT_A_BOARD:
                break
            bid = f"{ats}:{token.lower()}"
            boards.setdefault(bid, {"ats": ats, "token": token, "company": company})
            break
    return boards


class Gone(Exception):
    """The board does not exist (404): count it and stop polling it after a few misses."""


class NotModified(Exception):
    """304: the board is unchanged since our last read (conditional GET with the ETag we kept)."""


# The ETag of the board being polled in this thread: poll() sets it, the board's main request uses it.
_CTX = threading.local()


def get_json(url: str, timeout: int = 25, tries: int = 3, body: dict | None = None, conditional: bool = False):
    for i in range(tries):
        headers = {"User-Agent": UA, "Accept": "application/json"}
        if conditional and getattr(_CTX, "etag", None):
            headers["If-None-Match"] = _CTX.etag
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                if conditional:
                    _CTX.new_etag = r.headers.get("ETag")
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 304 and conditional:
                raise NotModified(url) from None
            if e.code == 404:
                raise Gone(url) from None
            if e.code in (429, 500, 502, 503, 504) and i < tries - 1:
                time.sleep(2 * (i + 1))
                continue
            raise
        except (urllib.error.URLError, TimeoutError):
            if i < tries - 1:
                time.sleep(2 * (i + 1))
                continue
            raise


def iso(s) -> int | None:
    if not s:
        return None
    try:
        return int(datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def _job(ats, company, title, url, locations, countries, posted, extra_intern=False, jd=None, detail=None):
    title = (title or "").strip()
    if not title or not (classify.is_early_career(title, from_intern_feed=False) or extra_intern):
        return None
    if classify.FOREIGN_TITLE.search(title):
        return None
    locations = [l for l in locations if l]
    if not classify.is_us(locations, countries):
        return None
    return {
        "source": ATS_NAMES[ats], "company": company, "title": title, "url": url,
        "locations": locations, "countries": countries, "terms": classify.terms_from_title(title),
        "posted": posted, "field": None, "sponsorship": None,
        "jd_terms": tech.jd_terms(jd), "elig": eligibility.check(jd) if jd is not None else None,
        "excerpt": eligibility.excerpt(jd),
        "_detail": detail,
    }


# ---- Job descriptions for titles that don't say "tech" ---------------------------------------------------
JD_DAYS = 3          # only jobs recent enough to show up need their JD
JD_MAX_PER_BOARD = 25    # new JD fetches per board per poll; the rest come next poll (JDs are cached)
KNOWN: dict = {}         # url -> {"elig", "jd_terms"} from earlier polls, set by poll()
FAILED: set = set()      # board ids that failed in the last poll() (their old jobs should be kept)


def enrich(jobs: list, now: int) -> list:
    """For recent jobs whose JD we don't have yet, fetch it (tech terms + eligibility need it).

    Each job's `_detail` is a function returning (jd_text, exact_posted_or_None, country_or_None).
    A job whose detail says a non-US country is dropped.
    """
    n = 0
    for i, j in enumerate(jobs):
        if not j:
            continue
        fn = j.pop("_detail", None)
        cached = KNOWN.get(j["url"])
        if cached and cached.get("elig") is not None and j.get("elig") is None:
            j["elig"], j["jd_terms"], j["excerpt"] = cached.get("elig"), cached.get("jd_terms"), cached.get("excerpt")
            continue
        if (fn is None or j.get("elig") is not None or tech.TITLE_NOT.search(j["title"]) or n >= JD_MAX_PER_BOARD
                or (j.get("posted") and j["posted"] < now - JD_DAYS * 86400)):
            continue
        n += 1
        try:
            text, exact, country = fn()
        except Exception:
            continue
        if country and not classify.is_us([], [country]):
            jobs[i] = None
            continue
        j["jd_terms"] = tech.jd_terms(text or "")
        j["elig"] = eligibility.check(text or "")
        j["excerpt"] = eligibility.excerpt(text or "")
        if exact:   # never newer than what the listing said ("Posted 30+ Days Ago" vs a later startDate)
            j["posted"] = min(exact, j["posted"]) if j.get("posted") else exact
    for j in jobs:
        if j:
            j.pop("_detail", None)
    return jobs


def fetch_greenhouse(token, company):
    d = get_json(f"https://boards-api.greenhouse.io/v1/boards/{urllib.parse.quote(token)}/jobs?content=true",
                 conditional=True)
    out = []
    for j in d.get("jobs", []):
        loc = (j.get("location") or {}).get("name") or ""
        out.append(_job("gh", j.get("company_name") or company, j.get("title"), j.get("absolute_url"),
                        [p.strip() for p in re.split(r";|\|", loc)], None,
                        iso(j.get("first_published")) or iso(j.get("updated_at")),
                        jd=html.unescape(j.get("content") or "")))
    return out


def fetch_lever(token, company):
    d = get_json(f"https://api.lever.co/v0/postings/{urllib.parse.quote(token)}?mode=json", conditional=True)
    out = []
    for j in d if isinstance(d, list) else []:
        cat = j.get("categories") or {}
        locs = cat.get("allLocations") or [cat.get("location")]
        intern = bool(re.search(r"intern|co-?op", cat.get("commitment") or "", re.I))
        created = j.get("createdAt")
        jd = " ".join([j.get("descriptionPlain") or "", j.get("additionalPlain") or ""] +
                      [x.get("content") or "" for x in j.get("lists") or []])
        out.append(_job("lever", company, j.get("text"), j.get("hostedUrl"), locs,
                        [j["country"]] if j.get("country") else None,
                        int(created / 1000) if created else None, intern, jd=jd))
    return out


def fetch_ashby(token, company):
    d = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{urllib.parse.quote(token)}", conditional=True)
    out = []
    for j in d.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location")] + [s.get("location") for s in j.get("secondaryLocations") or []]
        countries = [((j.get("address") or {}).get("postalAddress") or {}).get("addressCountry")]
        countries += [((s.get("address") or {}).get("postalAddress") or {}).get("addressCountry")
                      for s in j.get("secondaryLocations") or []]
        intern = (j.get("employmentType") or "").lower() == "intern"
        out.append(_job("ashby", company, j.get("title"), j.get("jobUrl"), locs,
                        [c for c in countries if c] or None, iso(j.get("publishedAt")), intern,
                        jd=j.get("descriptionPlain") or j.get("descriptionHtml") or ""))
    return out


def _sr_detail(token, pid):
    def fn():
        d = get_json(f"https://api.smartrecruiters.com/v1/companies/{urllib.parse.quote(token)}/postings/{pid}")
        secs = (d.get("jobAd") or {}).get("sections") or {}
        return " ".join((v or {}).get("text") or "" for k, v in secs.items() if k != "companyDescription"), None, None
    return fn


def fetch_smartrecruiters(token, company, now=None):
    now = now or int(time.time())
    out, seen = [], set()
    for q in ("intern", "co-op"):
        d = get_json(f"https://api.smartrecruiters.com/v1/companies/{urllib.parse.quote(token)}/postings"
                     f"?limit=100&q={urllib.parse.quote(q)}")
        for j in d.get("content", []):
            if j.get("id") in seen:
                continue
            seen.add(j.get("id"))
            loc = j.get("location") or {}
            place = ", ".join(x for x in (loc.get("city"), (loc.get("region") or "")) if x)
            if loc.get("remote"):
                place = (place + " (Remote)").strip()
            out.append(_job("sr", (j.get("company") or {}).get("name") or company, j.get("name"), f"https://jobs.smartrecruiters.com/{token}/{j.get('id')}",
                            [place], [loc.get("country")] if loc.get("country") else None, iso(j.get("releasedDate")),
                            detail=_sr_detail(token, j.get("id"))))
    return enrich(out, now)


# ---- Workday --------------------------------------------------------------
# POST {host}/wday/cxs/{tenant}/{site}/jobs  {"appliedFacets":{}, "limit":20, "offset":N, "searchText":""}
# - limit is at most 20, and the total is capped at 2,000, so we narrow first:
#   1. read the board's facets and pick values like "Intern", "Co-op", "Intern / Co-Op / Student"
#      (prefer the Job Type facet `workerSubType`); every job with that value counts as intern/co-op;
#   2. no such facet -> text search "intern" and "co-op", then keep intern/co-op titles only.
# - postedOn is text ("Posted Today", "Posted 3 Days Ago", "Posted 30+ Days Ago") or missing.
WD_INTERN_VALUE = re.compile(r"\bintern|co-?op|\bcoop\b|trainee|apprentice", re.I)
WD_US_VALUE = re.compile(r"^\s*(united states( of america)?|usa|us|u\.s\.a?\.?)\s*$", re.I)
WD_NOT = re.compile(r"graduate|new grad|full[- ]time|regular|employee|faculty|staff", re.I)
WD_PAGE, WD_MAX_PAGES = 20, 15


def workday_posted(text: str | None, now: int) -> int | None:
    if not text:
        return None
    t = text.lower()
    # Workday only gives whole days: "Today" = now (later polls date it by first_seen anyway),
    # "Yesterday" / "N Days Ago" = middle of that day, so a 1-day-old job doesn't show in the 24 h view.
    if "today" in t:
        return now
    if "yesterday" in t:
        return now - 36 * 3600
    m = re.search(r"(\d+)\+?\s*day", t)
    if m:
        return now - int((int(m.group(1)) + (1 if "+" in t else 0.5)) * 86400)
    return None


def _wd_facet_groups(facets: list[dict]):
    """Yield every (facetParameter, descriptor, values) incl. the ones nested under locationMainGroup."""
    for f in facets or []:
        vals = f.get("values") or []
        if vals and "facetParameter" in vals[0]:
            for sub in vals:
                yield sub.get("facetParameter"), sub.get("descriptor") or "", sub.get("values") or []
        else:
            yield f.get("facetParameter"), f.get("descriptor") or "", vals


def _wd_us_facet(facets: list[dict]) -> tuple[bool, tuple[str, str] | None]:
    """(board has a country facet, (facetParameter, id of the US value) or None)."""
    has_country, best = False, None
    for param, desc, vals in _wd_facet_groups(facets):
        countryish = "country" in (param or "").lower() or "country" in desc.lower()
        has_country = has_country or countryish
        us = [v for v in vals if "id" in v and WD_US_VALUE.match(v.get("descriptor") or "")]
        if us and (countryish or best is None):
            best = (param, us[0]["id"])
            if countryish:
                break
    return has_country or best is not None, best


def _wd_intern_facet(facets: list[dict]) -> tuple[str, list[str], bool] | None:
    """Find (facetParameter, [value ids], trusted). trusted = Job Type facet: titles need no check."""
    best = None
    for f in facets or []:
        vals = f.get("values") or []
        if not vals or "id" not in vals[0]:
            continue
        ids = [v["id"] for v in vals if WD_INTERN_VALUE.search(v.get("descriptor") or "")
               and not WD_NOT.search(v.get("descriptor") or "")]
        if not ids:
            continue
        trusted = f.get("facetParameter") == "workerSubType"
        cand = (f["facetParameter"], ids, trusted)
        if trusted:
            return cand
        best = best or cand
    return best


def _wd_detail(api_base, path):
    def fn():
        info = get_json(api_base + path).get("jobPostingInfo") or {}
        return info.get("jobDescription") or "", iso(info.get("startDate")), (info.get("country") or {}).get("descriptor")
    return fn


def fetch_workday(token, company, now=None):
    now = now or int(time.time())
    host, tenant, site = token.split("|")
    api = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
    base = f"https://{host}/{site}" if "myworkdayjobs" in host else f"https://{host}/recruiting/{tenant}/{site}"
    first = get_json(api, body={"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""})
    has_country, us = _wd_us_facet(first.get("facets"))
    if has_country and not us:
        return []  # the board lists countries and the US isn't one of them
    us_facet = {us[0]: [us[1]]} if us else {}
    facet = _wd_intern_facet(first.get("facets"))
    searches = ([({facet[0]: facet[1], **us_facet}, "", facet[2])] if facet
                else [(dict(us_facet), "intern", False), (dict(us_facet), "co-op", False)])
    out, seen = [], set()
    for applied, text, trusted in searches:
        for page in range(WD_MAX_PAGES):
            d = get_json(api, body={"appliedFacets": applied, "limit": WD_PAGE, "offset": page * WD_PAGE, "searchText": text})
            posts = d.get("jobPostings") or []
            for p in posts:
                path = p.get("externalPath")
                if not path or path in seen:
                    continue
                seen.add(path)
                locs = [p.get("locationsText") or ""]
                if re.match(r"^\d+ locations?$", locs[0].strip(), re.I):
                    locs = []
                if not us and not any(classify.loc_country(l) == "US" for l in locs):
                    continue  # no US facet to lean on: the place itself must say US
                out.append(_job("wd", company, p.get("title"), base + path, locs, ["US"] if us else None,
                                workday_posted(p.get("postedOn"), now), extra_intern=trusted,
                                detail=_wd_detail(api.rsplit("/jobs", 1)[0], path)))
            if len(posts) < WD_PAGE or (page + 1) * WD_PAGE >= (d.get("total") or 0):
                break
    return enrich(out, now)


# ---- Oracle Cloud HCM -----------------------------------------------------
# GET {host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true&expand=...&finder=findReqs;
#     siteNumber=..,keyword=..,limit=25,offset=N,sortBy=POSTING_DATES_DESC   (paging lives inside `finder`)
ORACLE_PAGE, ORACLE_MAX_PAGES, ORACLE_DAYS = 25, 8, 10


def _oracle_detail(host, site, rid):
    def fn():
        finder = urllib.parse.quote(f'ById;Id="{rid}",siteNumber={site}', safe=";,=")
        it = (get_json(f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails"
                       f"?onlyData=true&expand=all&finder={finder}").get("items") or [{}])[0]
        text = " ".join(it.get(k) or "" for k in ("ExternalDescriptionStr", "ExternalQualificationsStr",
                                                   "ExternalResponsibilitiesStr", "ShortDescriptionStr"))
        return text, iso(it.get("ExternalPostedStartDate")), None
    return fn


def fetch_oracle(token, company, now=None):
    now = now or int(time.time())
    host, site = token.split("|")
    out, seen = [], set()
    for kw in ("intern", "co-op"):
        for page in range(ORACLE_MAX_PAGES):
            finder = (f"findReqs;siteNumber={site},keyword={kw},limit={ORACLE_PAGE},"
                      f"offset={page * ORACLE_PAGE},sortBy=POSTING_DATES_DESC")
            url = (f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
                   f"&expand=requisitionList.secondaryLocations&finder={urllib.parse.quote(finder, safe=';,=')}")
            items = get_json(url).get("items") or [{}]
            reqs = items[0].get("requisitionList") or []
            oldest = now
            for r in reqs:
                posted = iso(r.get("PostedDate"))
                oldest = min(oldest, posted or now)
                if r.get("Id") in seen:
                    continue
                seen.add(r.get("Id"))
                locs = [r.get("PrimaryLocation")] + [x.get("Name") for x in r.get("secondaryLocations") or []]
                countries = [r.get("PrimaryLocationCountry")] + [x.get("CountryCode") for x in r.get("secondaryLocations") or []]
                out.append(_job("oracle", company, r.get("Title"),
                                f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{r.get('Id')}",
                                locs, [c for c in countries if c] or None, posted,
                                detail=_oracle_detail(host, site, r.get("Id"))))
            if len(reqs) < ORACLE_PAGE or oldest < now - ORACLE_DAYS * 86400:
                break  # newest first: once we're past the window, stop paging
    return enrich(out, now)


# ---- Big employers' own career sites ---------------------------------------------------------------------
BIGTECH_DAYS = 10    # page back until jobs are this old (older dates still matter: see build.py old_dates)
HTML_UA = "Mozilla/5.0 (X11; Linux x86_64) coop-intern-radar (+https://github.com/dheepakkaran/coop-intern-radar)"


def get_text(url: str, timeout: int = 25) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": HTML_UA, "Accept": "text/html"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise Gone(url) from None
        raise


def _strip_html(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def day_start_pt(text: str | None) -> int | None:
    """"November 14, 2026" (a whole day, US Pacific) -> the earliest moment of that day, 08:00 UTC.
    The earliest moment is the safe choice: a day-only date never makes a job look newer than it is
    (build.posted_at swaps in our own first sighting when it falls inside that day)."""
    if not text:
        return None
    try:
        d = datetime.strptime(re.sub(r"\s+", " ", text.strip()), "%B %d, %Y")
    except ValueError:
        return None
    return int(d.replace(tzinfo=timezone.utc).timestamp()) + 8 * 3600


AMAZON_QUERIES = ("intern", "internship", "co-op")   # amazon.jobs search is word-based: "intern" misses
                                                     # "...Internship..." titles (2026-12-03: Quantum Science)


def fetch_amazon(token, company, now=None):
    """amazon.jobs search.json: public JSON behind the search page, newest first, day-only dates.
    One search per word in AMAZON_QUERIES, merged by job link; titles still go through _job's filter."""
    now = now or int(time.time())
    out, seen = [], set()
    for q in AMAZON_QUERIES:
        out += _amazon_query(q, company, now, seen)
    return out


AGO_UNITS = {"minute": 60, "hour": 3600, "day": 86400, "month": 30 * 86400, "year": 365 * 86400}


def ago_seconds(text: str | None) -> int | None:
    """amazon.jobs `updated_time` ("less than a minute", "about 6 hours", "9 days", "about 1 month",
    "over 1 year") -> seconds ago. None if it can't be read."""
    t = (text or "").strip().lower()
    if t.startswith("less than a minute"):
        return 0
    m = re.match(r"(?:about |over |almost )?(\d+|an?) (minute|hour|day|month|year)s?\b", t)
    if not m:
        return None
    n = 1 if m.group(1) in ("a", "an") else int(m.group(1))
    return n * AGO_UNITS[m.group(2)]


AMAZON_ALL_PAGES = 25    # "internship" is a loose word search (~1,900 hits): enough pages for every real title
# Amazon's newer jobs backend (found 2026-12-04 in the internships page's network calls). It knows which jobs are
# campus internships (hireTypeId), even ones whose title has no "intern" word, and gives exact UTC timestamps.
ATOZ_SEARCH = "https://atoz.amazon/apis/AmazonJobsJobseekerBFF/api/v1/search/mobile"
ATOZ_INTERN = "campus_intern_dkltxz"


def _iso(t: str | None) -> int | None:
    try:
        return int(datetime.fromisoformat((t or "").replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def fetch_amazon_atoz() -> dict[str, dict]:
    """jobId -> atoz hit for every US campus internship (Amazon's own intern tag)."""
    hits: dict[str, dict] = {}
    for start in range(0, 2000, 100):
        d = get_json(ATOZ_SEARCH, body={"size": 100, "start": start, "searchParams": {
            "sort": {"sortType": "RECENT", "sortOrder": "DESCENDING"}, "accessLevel": "EXTERNAL",
            "includeFilters": [{"filterName": "hireTypeId", "filterValues": [ATOZ_INTERN]},
                               {"filterName": "country", "filterValues": ["USA"]}]}})
        page = d.get("searchHits") or []
        hits.update({str(h["jobId"]): h for h in page if h.get("jobId")})
        if len(page) < 100 or len(hits) >= (d.get("found") or 0):
            break
    return hits


def fetch_amazon_all(now=None) -> list[dict]:
    """Every US intern / co-op at Amazon, any age, for the Amazon tab: no date window, no hiding.
    Two sources, merged by job id: amazon.jobs word search (intern / internship / co-op) and Amazon's atoz
    backend (its own campus-intern tag + exact posted / updated times). Either one failing still gives a list.
    Each row has `posted` and `updated` (exact from atoz; else the day posted and "updated N ago" made absolute)."""
    now = now or int(time.time())
    try:
        atoz, atoz_err = fetch_amazon_atoz(), None
    except Exception as e:  # the old search alone still works
        atoz, atoz_err = {}, e
    try:
        out = _amazon_search_all(now)
    except Exception:
        if atoz_err or not atoz:
            raise
        out = []
    have = set()
    for r in out:
        h = atoz.get(r["id"])
        if h:
            r["posted"] = _iso(h.get("postedDate")) or r["posted"]
            r["updated"] = _iso(h.get("updatedDate")) or r["updated"]
            r["_basic"] = r["_basic"] or _strip_html(h.get("basicQualification") or "")
        have.add(r["id"])
    for jid, h in atoz.items():
        if jid in have:
            continue
        loc = (h.get("locations") or [{}])[0]
        title = (h.get("title") or "").strip()
        out.append({"id": jid, "title": title, "url": f"https://www.amazon.jobs/en/jobs/{jid}",
                    "company": h.get("companyName") or "Amazon",
                    "location": ", ".join(x for x in (loc.get("city"), loc.get("countrySubdivision"), loc.get("country")) if x),
                    "category": "", "posted": _iso(h.get("postedDate")), "updated": _iso(h.get("updatedDate")),
                    "kind": classify.kind(title, []), "field": tech.title_field(title),
                    "_basic": _strip_html(h.get("basicQualification") or ""), "_pref": "", "_desc": ""})
    for r in out:
        r["check"] = master_check(r.pop("_basic"), r.pop("_pref"), r.pop("_desc"), r["title"])
    out.sort(key=lambda r: max(r["updated"] or 0, r["posted"] or 0), reverse=True)
    return out


MS_PREF = re.compile(r"\bmaster'?s\b|\bgraduate degree\b|\bm\.?s\.? (degree|in)\b|\bms\b(?= (degree|in\b))|advanced degree", re.I)


MS_ONLY = re.compile(r"(working towards?|enrolled in|pursuing|currently in) (a |an |your )?master'?s\b", re.I)
BACHELOR = re.compile(r"bachelor|undergrad|\bb\.?s\.?\b|or (above|higher|greater)", re.I)
AMZ_DEGREE = [   # first match wins; only used when the general rules found no degree line
    ("mba_only", re.compile(r"enrolled in (an? )?mba program", re.I)),
    ("phd_only", re.compile(r"\bph\.?d\.? students?\b", re.I)),
    ("ms_ok", re.compile(r"bachelor'?s? or (greater|higher)|\bmaster degree\b|"
                         r"(enrolled in or have|have) completed an? bachelor'?s", re.I)),
    ("other_only", re.compile(r"enrolled in an? (\w+ )?accredited [\w ]{3,40} program", re.I)),
]


# Company tabs (Amazon, Google): a role counts when its title is AI/ML, Data or Software (tech.title_field) or one of
# these tech titles the general list leaves out. Their JDs carry company-wide boilerplate ("machine learning", "AWS"),
# so JD terms are not used here (2026-12-04 audit: consultants, supply chain and ASIC roles all "passed" on JD terms).
TAB_TECH = re.compile(r"system development engineer|quality assurance engineer|student researcher|\bresearch(er)? intern|user experience engineer|"
                      r"firmware|security engineer|business intelligence|applied scien|research scien|data scien|"
                      r"\blibrar(y|ies) intern|\bcuda\b|"     # NVIDIA's Math / Sparse Linear Algebra Libraries (CUDA)
                      r"\bsecurity\b[^,]*\bengineering|\bcyber|\bembedded (software|engineering)", re.I)   # Qualcomm, 2026-12-04


def tab_tech(title: str) -> bool:
    return bool(tech.title_field(title)) or bool(title and TAB_TECH.search(title) and not tech.TITLE_NOT.search(title))


def _q(s: str) -> str:
    return (s or "").replace("\u2019", "'").replace("\u2018", "'")


# ---- 2026-12-04 Amazon audit (all 104 US interns read by hand; notes in docs/amazon-audit.md) ----------------
# The title names the program when Amazon runs one req per student level: "(Undergraduate)", "PhD Student Science
# Recruiting", "MBA ...", "Master's Student". It is final over a generic "Bachelor's degree or above" line.
TITLE_LEVEL = [("ug", re.compile(r"\bundergrad(uate)?s?\b", re.I)), ("ms", re.compile(r"\bmaster'?s\b|\bm\.?s\.?/ph\.?d\b", re.I)),
               ("phd", re.compile(r"\bph\.?d\b", re.I)), ("mba", re.compile(r"\bmba\b", re.I))]
TITLE_DEGREE = {"ug": "ug_only", "ms": "ms_only", "phd": "phd_only", "mba": "mba_only"}


def title_degree(title):
    """(degree, quote) from the job title, or (None, None). One level named -> that level only;
    master's named with another ("PhD or Masters Student") -> master's fits."""
    t = _q(title)
    lv = [k for k, rx in TITLE_LEVEL if rx.search(t)]
    if len(lv) == 1:
        return TITLE_DEGREE[lv[0]], f"Title: {t}"
    if "ms" in lv:
        return "ms_ok", f"Title: {t}"
    return None, None


# "Currently enrolled in a bachelor's degree program" (no "or above / or Master's" after it): undergraduates.
UG_PROGRAM = re.compile(r"(enrolled in|enrolled pursuing|working towards?|pursuing)\s+(an?\s+)?bachelor'?s?", re.I)
UG_OPEN = re.compile(r"\s*(degree\s*)?(program\s*)?(or\b|and\b|,|/)", re.I)


def ug_program(text):
    for m in UG_PROGRAM.finditer(text or ""):
        if not UG_OPEN.match(text[m.end():m.end() + 40]):
            return eligibility._quote(re.compile(re.escape(m.group(0))), text)
    return None


# "dual degree / sub-matriculation master's completed concurrently with your bachelor's" is still a bachelor's req.
DUAL = re.compile(r"dual degree|sub-?matriculation|concurrently with your bachelor", re.I)
MS_OR_ABOVE = re.compile(r"master'?s?( degree)? or (above|higher|greater)", re.I)
# Amazon's graduation windows: "conferral date between October 2027 – December 2030", "all requirements anticipated
# to be completed between December 2027 and August 2028", "expected completion date between ...", "December 1, 2027
# and June 30, 2028", "October 2027 through December 2029". The general reader only looks next to "graduat...".
_MON = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(?:\d{1,2},?\s+)?(20\d\d)"
AMZ_WINDOW = re.compile(r"(?:conferral|completion|completed|graduation|graduat\w+ dates?)[^.;]{0,30}?(?:between|from)?\s*"
                        + _MON + r"\s*(?:and|to|through|thru|-|–|—)\s*" + _MON, re.I)


def amazon_window(text):
    """('fits'|'misses'|None, quote): is May 2028 inside a stated Amazon graduation window?"""
    g = eligibility._months(eligibility.GRAD)
    found = []
    for m in AMZ_WINDOW.finditer(text or ""):
        a = int(m.group(2)) * 12 + eligibility.MONTHS[m.group(1).lower()[:3]]
        b = int(m.group(4)) * 12 + eligibility.MONTHS[m.group(3).lower()[:3]]
        found.append(("fits" if min(a, b) <= g <= max(a, b) else "misses", m.group(0).strip()))
    for res in ("fits", "misses"):            # one fitting window is enough (JDs repeat the line)
        for r, q in found:
            if r == res:
                return r, q
    return None, None


def master_check(basic: str, pref: str, desc: str, title: str | None = None) -> dict:
    """Can an MS student (graduating May 2028) apply? Read from the qualifications, as the rules read any JD.
    degree: ms_only (asks for master's students) | ms_ok (bachelor's or above / bachelor's and master's) | ms_preferred (master's in the preferred list)
            | ug_only | phd_only | mba_only | other_only (one named program) | ug_preferred | unclear;  grad: fits | misses | not_stated;  citizen: True/False.
    verdict: ok (master's fits, nothing blocks) | no (one rule blocks) | check (not stated / unsure)."""
    basic, pref, desc = _q(basic), _q(pref), _q(desc)   # Amazon writes Master’s with a curly apostrophe
    quals = " ".join(x for x in (basic, pref) if x)
    e = eligibility.check(quals or desc)              # graduation date: the qualification lines
    lab, quo = e["labels"], dict(e["quotes"])
    # Citizenship / clearance / export control / CPT rejection sit in the description too (Amazon Leo export control,
    # ADC and National Security TS/SCI, 2026-12-04 audit): read every part for those.
    ea = eligibility.check(" ".join(x for x in (basic, pref, desc) if x))
    for k in ("citizenship", "cpt"):
        if ea["labels"][k] in ("required", "rejected"):
            lab[k], quo[k] = ea["labels"][k], ea["quotes"].get(k)
    # Degree: the required list (basic) decides; the preferred list can only add "master's preferred".
    degree, dq = "unclear", None
    for text in (basic, basic + " " + desc if desc else ""):
        if not text.strip():
            continue
        eb = eligibility.check(text)
        degree, dq = eb["labels"]["degree"], eb["quotes"].get("degree")
        if degree == "unclear":                         # Amazon's own wording the general rules don't know
            for d, rx in AMZ_DEGREE:
                if (q := eligibility._quote(rx, text)):
                    degree, dq = d, q
                    break
        if degree != "unclear":
            break
    quo.pop("degree", None)
    if dq:
        quo["degree"] = dq
    if degree == "ms_ok" and (q := eligibility._quote(MS_ONLY, basic or desc)) and not BACHELOR.search(q):
        degree, quo["degree"] = "ms_only", q
    req = basic or desc
    if degree in ("ms_ok", "unclear") and (q := eligibility._quote(MS_OR_ABOVE, req)) and not re.search(r"bachelor", req, re.I):
        degree, quo["degree"] = "ms_only", q          # "working towards a Master's Degree or above" (UX Researcher)
    if degree == "ms_ok" and (q := ug_program(req)):
        if DUAL.search(req):                          # AFRP: bachelor's, or a dual master's done with it
            degree, quo["degree"] = "ug_only", q
        elif not re.search(r"master", req, re.I):     # one line says bachelor's program, another "or above"
            degree, quo["degree"] = "mixed", q
    # Amazon often lists "working towards a Bachelor's" as required and "... a Master's" as preferred: both apply.
    excluded = eligibility.MS_EXCLUDED.search(" ".join(x for x in (basic, desc) if x))   # "No Masters/PhD" is final
    if degree in ("ms_ok", "unclear", "ug_only") and pref and not excluded and (m := MS_PREF.search(pref)):
        degree, quo["degree"] = "ms_preferred", eligibility._quote(MS_PREF, pref)
    td, tq = title_degree(title) if title else (None, None)
    if td and (td != "ms_ok" or degree in ("unclear", "mixed")):
        degree, quo["degree"] = td, tq                # the title names the student level: it wins
    w, wq = amazon_window(req)
    if w and lab["grad"] != "fits" or w == "misses":
        lab["grad"], quo["grad"] = w, wq
    citizen = lab["citizenship"] == "required"
    is_tech = True if title is None else tab_tech(title)
    if (degree in ("ug_only", "phd_only", "mba_only", "other_only") or lab["grad"] == "misses" or citizen
            or lab["cpt"] == "rejected" or not is_tech):
        verdict = "no"
    elif degree in ("ms_only", "ms_ok", "ms_preferred"):
        verdict = "ok"
    else:
        verdict = "check"
    # "No visa sponsorship" does not block an intern (CPT covers it) but the page shows it (Anthropic Fellows)
    if ea["labels"]["sponsorship"] == "no_sponsorship":
        quo["sponsorship"] = ea["quotes"].get("sponsorship")
    return {"verdict": verdict, "degree": degree, "grad": lab["grad"], "citizen": citizen, "tech": is_tech,
            "cpt_rejected": lab["cpt"] == "rejected", "no_sponsor": ea["labels"]["sponsorship"] == "no_sponsorship",
            "quotes": {k: v for k, v in quo.items() if v and k in ("degree", "grad", "citizenship", "cpt", "sponsorship")},
            "rules": eligibility.RULES_VERSION}

amazon_check = master_check   # first written for the Amazon tab


GOOGLE_RESULTS = "https://www.google.com/about/careers/applications/jobs/results"
# Google's own intern filter first, then word searches. robots.txt allows the results page but not `page=`, so
# each search is read as one page (20 jobs); Google says how many match, and a search with more is reported.
GOOGLE_SEARCHES = ("target_level=INTERN_AND_APPRENTICE", "employment_type=INTERN", "q=intern", "q=internship",
                   "q=%22student%20researcher%22", "q=co-op")
GOOGLE_INTERNISH = re.compile(r"\bintern|student researcher|apprentice|co-?op\b", re.I)
GOOGLE_PREF = re.compile(r"preferred qualifications:", re.I)


def fetch_google_all(now=None) -> list[dict]:
    """Every US internship / student role on Google Careers, any age, for the Google tab (no window, no hiding).
    posted = created (field 12), updated = latest of fields 13/14; master's check from Minimum (required) and
    Preferred qualifications."""
    now = now or int(time.time())
    out, seen, cut = [], set(), []
    for qs in GOOGLE_SEARCHES:
        s = get_text(f"{GOOGLE_RESULTS}?location=United%20States&sort_by=date&{qs}")
        m = GOOGLE_DATA.search(s)
        if not m:
            raise ValueError("google: no ds:1 data (page layout changed?)")
        d = json.loads(m.group(1)) or [[]]
        page = d[0] or []
        total = d[2] if len(d) > 2 and isinstance(d[2], int) else len(page)
        if total > len(page):
            cut.append(f"{qs}: {total} match, read {len(page)}")
        for j in page:
            try:
                jid, title, places = str(j[0]), (j[1] or "").strip(), j[9] or []
            except (IndexError, TypeError):
                continue
            if jid in seen:
                continue
            own = qs.startswith(("target_level", "employment_type"))   # Google's own intern / student tag
            if not (GOOGLE_INTERNISH.search(title) if own else classify.is_early_career(title, from_intern_feed=False)):
                continue
            if classify.FOREIGN_TITLE.search(title):
                continue
            locs = [p[0] for p in places if p]
            if not classify.is_us(locs, [p[5] for p in places if p and len(p) > 5] or None):
                continue
            seen.add(jid)
            ts = lambda k: (j[k] or [None])[0] if len(j) > k and isinstance(j[k], list) else None
            created = ts(12)
            updated = max([t for t in (ts(13), ts(14), created) if t] or [0]) or None
            txt = lambda k: _strip_html(j[k][1]) if len(j) > k and isinstance(j[k], list) and len(j[k]) > 1 and j[k][1] else ""
            quals = txt(4)
            parts = GOOGLE_PREF.split(quals, maxsplit=1)
            basic = re.sub(r"^\s*minimum qualifications:\s*", "", parts[0], flags=re.I)
            pref = parts[1] if len(parts) > 1 else ""
            slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
            out.append({"id": jid, "title": title, "url": f"{GOOGLE_RESULTS}/{jid}-{slug}",
                        "company": j[7] if len(j) > 7 and isinstance(j[7], str) else "Google",
                        "location": " · ".join(locs[:3]) + (f" +{len(locs) - 3}" if len(locs) > 3 else ""),
                        "category": "", "posted": int(created) if created else None,
                        "updated": int(updated) if updated else None,
                        "kind": classify.kind(title, []), "field": tech.title_field(title),
                        "check": master_check(basic, pref, " ".join((txt(3), txt(10))), title)})
    if cut:
        print(f"[warn] google: searches with more than one page: {'; '.join(cut)}", file=sys.stderr)
    out.sort(key=lambda r: max(r["updated"] or 0, r["posted"] or 0), reverse=True)
    return out


# ---- Full lists from a lab's own job board: OpenAI (Ashby), Anthropic (Greenhouse); 2026-12-04 ----------------
# AI labs name student roles Residency / Fellowship / Student Researcher more often than "intern".
# Full-time jobs about the intern program are not internships (Microsoft "Senior Program Manager, Intern Program
# Innovation", "Business Program Manager, Global Intern Experience", 2026-12-04)
STAFF_TITLE = re.compile(r"\b(senior|sr\.|principal|director|head of|high school)\b|\bintern(ship)? (program|experience)\b"
                         r"|\btalent (network|community|pool)\b|\bjoin our\b|\bgeneral (application|interest)\b", re.I)
LAB_STUDENT = re.compile(r"\b(residen(t|cy)|fellows?(hip)?|student)\b", re.I)   # new grad = full-time, not an internship
# tab key -> (board kind, board token, company name, read every N hours). Big companies' own sites rate-limit
# fast reads (Microsoft 429 and Netflix 403 on a second request, 2026-12-04), so they are read every 6 h, each
# role's description is checked once (FULL_CACHE) and at most FULL_NEW_JDS new descriptions are read per read.
FULL_BOARDS = {
    "openai": ("ashby", "openai", "OpenAI", 1),
    "anthropic": ("greenhouse", "anthropic", "Anthropic", 1),
    "nvidia": ("workday", "nvidia.wd5.myworkdayjobs.com|nvidia|NVIDIAExternalCareerSite", "NVIDIA", 6),
    "adobe": ("workday", "adobe.wd5.myworkdayjobs.com|adobe|external_experienced", "Adobe", 6),
    "intel": ("workday", "intel.wd1.myworkdayjobs.com|intel|External", "Intel", 6),
    "salesforce": ("workday", "salesforce.wd12.myworkdayjobs.com|salesforce|External_Career_Site", "Salesforce", 6),
    "apple": ("apple", "", "Apple", 6),
    "microsoft": ("eightfold", "apply.careers.microsoft.com|microsoft.com", "Microsoft", 6),
    "qualcomm": ("eightfold", "careers.qualcomm.com|qualcomm.com", "Qualcomm", 6),
    "databricks": ("greenhouse", "databricks", "Databricks", 2),
    "stripe": ("greenhouse", "stripe", "Stripe", 2),
    "airbnb": ("greenhouse", "airbnb", "Airbnb", 2),
    "pinterest": ("greenhouse", "pinterest", "Pinterest", 2),
    "dropbox": ("greenhouse", "dropbox", "Dropbox", 2),
    "robinhood": ("greenhouse", "robinhood", "Robinhood", 2),
    "cloudflare": ("greenhouse", "cloudflare", "Cloudflare", 2),
    "coinbase": ("greenhouse", "coinbase", "Coinbase", 2),
    "lyft": ("greenhouse", "lyft", "Lyft", 2),
    "figma": ("greenhouse", "figma", "Figma", 2),
    "amd": ("jibe", "careers.amd.com", "AMD", 6),
    "ti": ("oracle", "edbz.fa.us2.oraclecloud.com|CX", "Texas Instruments", 6),
    "micron": ("workday", "micron.wd1.myworkdayjobs.com|micron|External", "Micron", 6),
    "analogdevices": ("workday", "analogdevices.wd1.myworkdayjobs.com|analogdevices|External", "Analog Devices", 6),
    "marvell": ("workday", "marvell.wd1.myworkdayjobs.com|marvell|MarvellCareers", "Marvell", 6),
    "broadcom": ("workday", "broadcom.wd1.myworkdayjobs.com|broadcom|External_Career", "Broadcom", 6),
    # 2026-12-06: more AI labs, cloud/data, fintech, robotics. A key that is also a Boston board (Lightmatter,
    # Toast...) uses the same key, so the Boston tab shows its roles once (build.boston_file).
    "scaleai": ("greenhouse", "scaleai", "Scale AI", 2),
    "perplexity": ("ashby", "perplexity", "Perplexity", 2),
    "cohere": ("ashby", "cohere", "Cohere", 2),
    "physicalintelligence": ("ashby", "physicalintelligence", "Physical Intelligence", 2),
    "snowflake": ("ashby", "snowflake", "Snowflake", 2),
    "mongodb": ("greenhouse", "mongodb", "MongoDB", 2),
    "datadog": ("greenhouse", "datadog", "Datadog", 2),
    "notion": ("ashby", "notion", "Notion", 2),
    "oracle": ("oracle", "eeho.fa.us2.oraclecloud.com|CX_45001", "Oracle", 6),
    "point72": ("greenhouse", "point72", "Point72", 2),
    "toast": ("greenhouse", "toast", "Toast", 2),
    "drw": ("greenhouse", "drweng", "DRW", 2),
    "ramp": ("ashby", "ramp", "Ramp", 2),
    "brex": ("greenhouse", "brex", "Brex", 2),
    "klaviyo": ("greenhouse", "klaviyo", "Klaviyo", 2),
    "lightmatter": ("greenhouse", "lightmatter", "Lightmatter", 2),
    "samsungsemi": ("greenhouse", "samsungsemiconductor", "Samsung Semiconductor", 2),
    "samsung": ("workday", "sec.wd3.myworkdayjobs.com|sec|Samsung_Careers", "Samsung", 6),
    "waymo": ("greenhouse", "waymo", "Waymo", 2),
    "skydio": ("ashby", "skydio", "Skydio", 2),
    "figureai": ("greenhouse", "figureai", "Figure AI", 2),
    "zoox": ("lever", "zoox", "Zoox", 2),
    "reliablerobotics": ("ashby", "reliable-robotics", "Reliable Robotics", 2),
    "shieldai": ("ashby", "shield", "Shield AI", 2),
    "toyota-research-institute": ("lever", "tri", "Toyota Research Institute", 2),
    "sharkninja": ("greenhouse", "sharkninjaoperatingllc", "SharkNinja", 2),
}
FULL_NEW_JDS = 40
FULL_READ_GAP = 2     # seconds between description reads on one site
FULL_BACKOFF = 30     # a 429 / 403: wait this long once, then stop reading for this time
# Anthropic Fellows JDs end with the full-time policies and say they "do NOT apply to the Fellows Program": the
# Bachelor's line there is not the program's rule, so the check stops reading at that sentence.
NOT_THIS_ROLE = re.compile(r"[^.]{0,120}\b(?:do|does) not apply to (?:the|this) [^.]{0,60}(?:program|role|position)\b.*",
                           re.I | re.S)


def order_places(places: list[str]) -> list[str]:
    """Massachusetts places first (the Boston tab reads the first three), then other US places, then the rest."""
    return sorted(places, key=lambda l: (not classify.is_ma(l), not classify.is_us([l], None)))


def _lab_row(title, intern_type, locs, countries, jid, url, company, category, posted, updated, jd):
    """One full-list row, or None when it is not a US student role."""
    title = (title or "").strip()
    if not title or not (intern_type or classify.INTERN.search(title) or LAB_STUDENT.search(title)):
        return None
    if STAFF_TITLE.search(title):
        return None
    if classify.FOREIGN_TITLE.search(title) or not classify.is_us([l for l in locs if l], countries or None):
        return None
    jd = NOT_THIS_ROLE.sub("", jd or "")
    locs = [l for l in locs if l]
    us_first = order_places(locs)
    return {"id": str(jid), "title": title, "url": url, "company": company,
            "location": " · ".join(us_first[:3]) + (f" +{len(locs) - 3}" if len(locs) > 3 else ""),
            "category": category or "", "posted": posted, "updated": updated,
            "kind": classify.kind(title, []), "field": tech.title_field(title),
            "check": master_check("", "", jd, title)}


def _pending_check(title: str) -> dict:
    """The check of a role whose description is not read yet (next read reads it)."""
    return {"verdict": "no" if not tab_tech(title) else "check", "degree": "unclear", "grad": "not_stated",
            "citizen": False, "tech": tab_tech(title), "cpt_rejected": False, "no_sponsor": False, "quotes": {},
            "pending": True, "rules": eligibility.RULES_VERSION}


def cached_detail(cache: dict | None, url: str, title: str, read, budget: list) -> dict | None:
    """The cached {check, posted, places, us} for one role, reading its description only when it is new or the
    rules changed. read() -> (jd text, posted, places, is_us). budget = [reads left]; None when over budget."""
    c = (cache or {}).get(url)
    if c and c.get("rules") == eligibility.RULES_VERSION and c.get("title") == title:
        return c
    if budget[0] <= 0:
        return None
    budget[0] -= 1
    time.sleep(FULL_READ_GAP)
    for attempt in (1, 2):
        try:
            jd, posted, places, us = read()
            break
        except urllib.error.HTTPError as e:
            if e.code not in (403, 429):
                raise
            if attempt == 2:                # still asked to slow down: no more reads this time, next read goes on
                budget[0] = 0
                return None
            time.sleep(FULL_BACKOFF)
        except (urllib.error.URLError, TimeoutError, ValueError):
            return None                 # this one role stays pending; the next read tries it again
    # jd: one text, or (required, preferred, description) when the site keeps them apart (Apple)
    basic, pref, desc = jd if isinstance(jd, tuple) else ("", "", jd)
    c = {"rules": eligibility.RULES_VERSION, "title": title, "posted": posted, "places": places, "us": us,
         "check": master_check(basic or "", pref or "", NOT_THIS_ROLE.sub("", desc or ""), title)}
    if cache is not None:
        cache[url] = c
    return c


def fetch_ashby_all(token: str, company: str, now=None, cache=None) -> list[dict]:
    """Every US intern / residency / fellowship / student role on an Ashby board, any age. Ashby gives one
    published time (no updated time) and one plain-text description, so the master's check reads all of it."""
    d = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{urllib.parse.quote(token)}")
    out = []
    for j in d.get("jobs", []):
        if j.get("isListed") is False:
            continue
        secs = [j] + list(j.get("secondaryLocations") or [])
        countries = [c for c in (((s.get("address") or {}).get("postalAddress") or {}).get("addressCountry")
                                 for s in secs) if c]
        posted = iso(j.get("publishedAt"))
        r = _lab_row(j.get("title"), (j.get("employmentType") or "").lower() == "intern",
                     [s.get("location") for s in secs], countries, j.get("id"), j.get("jobUrl"), company,
                     j.get("department") or j.get("team"), posted, posted,
                     j.get("descriptionPlain") or _strip_html(j.get("descriptionHtml") or ""))
        if r:
            out.append(r)
    out.sort(key=lambda r: r["posted"] or 0, reverse=True)
    return out


GH_OFFICE_CC = re.compile(r"^([A-Z]{2})(?:-|$)")


def fetch_greenhouse_all(token: str, company: str, now=None, cache=None) -> list[dict]:
    """Every US intern / residency / fellowship / student role on a Greenhouse board, any age.
    posted = first_published, updated = updated_at; the master's check reads the whole description."""
    d = get_json(f"https://boards-api.greenhouse.io/v1/boards/{urllib.parse.quote(token)}/jobs?content=true")
    out = []
    for j in d.get("jobs", []):
        loc = (j.get("location") or {}).get("name") or ""
        # some boards put a work style there ("In-Office", "Hybrid") and the city in offices[]
        offices = [o.get("location") or "" for o in (j.get("offices") or [])]   # names are codes ("RO-Bucharest")
        places = [p for p in offices if p] or [p.strip() for p in re.split(r";|\|", loc)]
        # office names that start with a country code ("RO-Bucharest", "US-NYC", "US") say the country
        codes = [m.group(1) for o in (j.get("offices") or []) if (m := GH_OFFICE_CC.match(o.get("name") or ""))]
        countries = codes if codes and len(codes) == len(j.get("offices") or []) else None
        posted = iso(j.get("first_published")) or iso(j.get("updated_at"))
        r = _lab_row(j.get("title"), False, places, countries, j.get("id"),
                     j.get("absolute_url"), company, ((j.get("departments") or [{}])[0] or {}).get("name"),
                     posted, max(posted or 0, iso(j.get("updated_at")) or 0) or None,
                     _strip_html(html.unescape(j.get("content") or "")))
        if r:
            out.append(r)
    out.sort(key=lambda r: max(r["updated"] or 0, r["posted"] or 0), reverse=True)
    return out


def fetch_workday_all(token: str, company: str, now=None, cache=None, keep_place=None) -> list[dict]:
    """Every US intern / co-op on a Workday site, any age. The site's own Job Type facet (Intern / Co-op) picks
    the roles when it has one (then the title need not say intern); the US location facet picks the country.
    posted = the posting's start date from its page (cached), else Workday's 'Posted N Days Ago'."""
    now = now or int(time.time())
    host, tenant, site = token.split("|")
    api = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
    base = f"https://{host}/{site}" if "myworkdayjobs" in host else f"https://{host}/recruiting/{tenant}/{site}"
    first = _patient_json(api, body={"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""})
    has_country, us = _wd_us_facet(first.get("facets"))
    if has_country and not us:
        return []
    us_facet = {us[0]: [us[1]]} if us else {}
    facet = _wd_intern_facet(first.get("facets"))
    searches = ([({facet[0]: facet[1], **us_facet}, "", facet[2])] if facet
                else [(dict(us_facet), "intern", False), (dict(us_facet), "co-op", False)])
    budget, out, seen = [FULL_NEW_JDS], [], set()

    def reader(path):
        def read():
            info = get_json(api.rsplit("/jobs", 1)[0] + path).get("jobPostingInfo") or {}
            places = [info.get("location")] + list(info.get("additionalLocations") or [])
            country = ((info.get("country") or {}).get("descriptor") or "")
            return (_strip_html(info.get("jobDescription") or ""), iso(info.get("startDate")),
                    [p for p in places if p], not country or bool(WD_US_VALUE.match(country)))
        return read

    for applied, text, trusted in searches:
        for page in range(WD_MAX_PAGES * 2):
            d = _patient_json(api, body={"appliedFacets": applied, "limit": WD_PAGE, "offset": page * WD_PAGE,
                                         "searchText": text})
            posts = d.get("jobPostings") or []
            for p in posts:
                path, title = p.get("externalPath"), (p.get("title") or "").strip()
                if not path or path in seen or not title:
                    continue
                seen.add(path)
                if not (trusted or classify.INTERN.search(title)) or classify.FOREIGN_TITLE.search(title):
                    continue
                if STAFF_TITLE.search(title):
                    continue
                url = base + path
                listed = p.get("locationsText") or ""
                if keep_place and listed and not re.match(r"^\d+ locations?$", listed, re.I) and not keep_place(listed):
                    continue            # one place, and not one we want (Boston tab): no description read
                c = cached_detail(cache, url, title, reader(path), budget)
                if c and not c["us"]:
                    continue
                places = order_places((c or {}).get("places") or [x for x in [listed]
                                                                  if x and not re.match(r"^\d+ locations?$", x, re.I)])
                if not us and not c and not any(classify.loc_country(l) == "US" for l in places):
                    continue
                posted = (c or {}).get("posted") or workday_posted(p.get("postedOn"), now)
                out.append({"id": path.rsplit("_", 1)[-1], "title": title, "url": url, "company": company,
                            "location": " · ".join(places[:3]) + (f" +{len(places) - 3}" if len(places) > 3 else ""),
                            "category": "", "posted": posted, "updated": posted,
                            "kind": classify.kind(title, []), "field": tech.title_field(title),
                            "check": c["check"] if c else _pending_check(title)})
            if len(posts) < WD_PAGE or (page + 1) * WD_PAGE >= (d.get("total") or 0):
                break
    out.sort(key=lambda r: r["posted"] or 0, reverse=True)
    return out


def fetch_apple_all(token: str, company: str, now=None, cache=None) -> list[dict]:
    """Every US internship on jobs.apple.com (Apple's own Students: Internships team), any age. The details page
    keeps Minimum and Preferred Qualifications apart, so the check reads them like Google's (cached per role)."""
    budget, out = [FULL_NEW_JDS], []

    def hydration(url):
        m = APPLE_DATA.search(get_text(url))
        if not m:
            raise ValueError("apple: no hydration data (page layout changed?)")
        return json.loads(json.loads(m.group(1))).get("loaderData") or {}

    for page in range(1, 6):
        sr = hydration("https://jobs.apple.com/en-us/search?sort=newest&location=united-states-USA"
                       f"&team=internships-STDNT-INTRN&page={page}").get("search") or {}
        rows = sr.get("searchResults") or []
        for j in rows:
            title = (j.get("postingTitle") or "").strip()
            url = f"https://jobs.apple.com/en-us/details/{j.get('id') or j.get('positionId')}/{j.get('transformedPostingTitle') or ''}"
            places = [", ".join(x for x in (l.get("city"), l.get("stateProvince")) if x) or (l.get("name") or "")
                      for l in j.get("locations") or []]

            def read(url=url, j=j):
                d = hydration(url).get("jobDetails") or {}
                d = d.get("jobsData") or d            # the fields sit one level down (2026-12-04)
                return ((d.get("minimumQualifications") or "", d.get("preferredQualifications") or "",
                         " ".join(x for x in (d.get("jobSummary"), d.get("description")) if x)),
                        iso(d.get("postDateInGMT")), None, True)
            c = cached_detail(cache, url, title, read, budget)
            posted = iso(j.get("postDateInGMT"))
            out.append({"id": str(j.get("positionId") or j.get("id")), "title": title, "url": url, "company": company,
                        "location": " · ".join(places[:3]) + (f" +{len(places) - 3}" if len(places) > 3 else ""),
                        "category": ((j.get("team") or {}).get("teamName") or ""), "posted": posted, "updated": posted,
                        "kind": classify.kind(title, []), "field": tech.title_field(title),
                        "check": c["check"] if c else _pending_check(title)})
        if len(rows) < 20 or page * 20 >= (sr.get("totalRecords") or 0):
            break
    out.sort(key=lambda r: r["posted"] or 0, reverse=True)
    return out


EIGHTFOLD_PAGE_GAP = 3   # seconds between search pages: Eightfold answers 429 to quick reads


def _patient_json(url, body=None):
    """get_json that waits out one 429 / 403 (FULL_BACKOFF) before giving up: the list pages must come through."""
    try:
        return get_json(url, body=body)
    except urllib.error.HTTPError as e:
        if e.code not in (403, 429):
            raise
        time.sleep(FULL_BACKOFF)
        return get_json(url, body=body)


def fetch_eightfold_all(token: str, company: str, now=None, cache=None, keep_place=None) -> list[dict]:
    """Every US internship on an Eightfold careers site (Microsoft, Qualcomm, Netflix): /api/pcsx, which their
    robots.txt allows. The search matches loosely ('Internal Audit' for 'intern'), so the title must say intern /
    co-op. postedTs = posted; each description read once (cached)."""
    host, domain = token.split("|")
    api = f"https://{host}/api/pcsx"
    budget, out, seen = [FULL_NEW_JDS], [], set()
    for query in ("intern", "co-op"):
        for page in range(30):
            if page or query != "intern":
                time.sleep(EIGHTFOLD_PAGE_GAP)
            d = (_patient_json(f"{api}/search?domain={domain}&query={query}&location=United%20States&start={page * 10}"
                               f"&sort_by=timestamp") or {}).get("data") or {}
            ps = d.get("positions") or []
            for p in ps:
                title, pid = (p.get("name") or "").strip(), p.get("id")
                if not title or pid in seen:
                    continue
                seen.add(pid)
                if not classify.INTERN.search(title) or classify.FOREIGN_TITLE.search(title) or STAFF_TITLE.search(title):
                    continue
                places = p.get("standardizedLocations") or p.get("locations") or []
                # "City, State, CC": the last part is a country code ("Hyderabad, TS, IN" is India, not Indiana)
                codes = [x.rsplit(",", 1)[-1].strip() for x in places if x.count(",") >= 2]
                if not (("US" in codes) if codes else classify.is_us(places, None)):
                    continue
                places = order_places([x for x in places if not codes or x.rsplit(",", 1)[-1].strip() == "US"] or places)
                if keep_place and not any(keep_place(x) for x in places):
                    continue
                url = f"https://{host}{p.get('positionUrl') or '/careers/job/' + str(pid)}"

                def read(pid=pid):
                    x = (get_json(f"{api}/position_details?position_id={pid}&domain={domain}&hl=en") or {}).get("data") or {}
                    return _strip_html(x.get("jobDescription") or ""), x.get("postedTs"), None, True
                c = cached_detail(cache, url, title, read, budget)
                posted = p.get("postedTs") or p.get("creationTs")
                out.append({"id": str(pid), "title": title, "url": url, "company": company,
                            "location": " · ".join(places[:3]) + (f" +{len(places) - 3}" if len(places) > 3 else ""),
                            "category": p.get("department") or "", "posted": posted, "updated": posted,
                            "kind": classify.kind(title, []), "field": tech.title_field(title),
                            "check": c["check"] if c else _pending_check(title)})
            if len(ps) < 10 or (page + 1) * 10 >= (d.get("count") or 0):
                break
    out.sort(key=lambda r: r["posted"] or 0, reverse=True)
    return out


ORACLE_ALL_PAGES = 40   # 25 a page; the keyword search is loose (TI: ~490 hits for "intern"), the title decides


def fetch_oracle_all(token: str, company: str, now=None, cache=None, keep_place=None) -> list[dict]:
    """Every US intern / co-op on an Oracle Cloud HCM site (Texas Instruments), any age: the site's keyword
    search, then the title must say intern / co-op and a place must be in the US. Each description read once."""
    host, site = token.split("|")
    budget, out, seen = [FULL_NEW_JDS], [], set()
    for kw in ("intern", "co-op"):
        for page in range(ORACLE_ALL_PAGES):
            if page or kw != "intern":
                time.sleep(FULL_READ_GAP)
            finder = (f"findReqs;siteNumber={site},keyword={kw},limit={ORACLE_PAGE},"
                      f"offset={page * ORACLE_PAGE},sortBy=POSTING_DATES_DESC")
            items = _patient_json(f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
                                  f"&expand=requisitionList.secondaryLocations&finder={urllib.parse.quote(finder, safe=';,=')}")
            reqs = ((items or {}).get("items") or [{}])[0].get("requisitionList") or []
            for r in reqs:
                title, rid = (r.get("Title") or "").strip(), r.get("Id")
                if not title or rid in seen:
                    continue
                seen.add(rid)
                if not classify.INTERN.search(title) or classify.FOREIGN_TITLE.search(title) or STAFF_TITLE.search(title):
                    continue
                sec = r.get("secondaryLocations") or []
                locs = [x for x in [r.get("PrimaryLocation")] + [x.get("Name") for x in sec] if x]
                ccs = [c for c in [r.get("PrimaryLocationCountry")] + [x.get("CountryCode") for x in sec] if c]
                if not classify.is_us(locs, ccs or None):
                    continue
                us_locs = order_places([l for i, l in enumerate(locs) if i >= len(ccs) or ccs[i] == "US"] or locs)
                if keep_place and not any(keep_place(x) for x in us_locs):
                    continue
                url = f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{rid}"
                detail = _oracle_detail(host, site, rid)

                def read(detail=detail):
                    text, posted, _ = detail()
                    return text, posted, None, True
                c = cached_detail(cache, url, title, read, budget)
                posted = iso(r.get("PostedDate"))
                out.append({"id": str(rid), "title": title, "url": url, "company": company,
                            "location": " · ".join(us_locs[:3]) + (f" +{len(us_locs) - 3}" if len(us_locs) > 3 else ""),
                            "category": r.get("JobFamily") or "", "posted": posted, "updated": posted,
                            "kind": classify.kind(title, []), "field": tech.title_field(title),
                            "check": c["check"] if c else _pending_check(title)})
            if len(reqs) < ORACLE_PAGE:
                break
    out.sort(key=lambda r: r["posted"] or 0, reverse=True)
    return out


JIBE_GAP = 5   # careers.amd.com robots.txt: crawl-delay 5


def fetch_jibe_all(token: str, company: str, now=None, cache=None) -> list[dict]:
    """Every US intern / co-op on a Jibe (iCIMS) careers site (AMD): /api/jobs keyword search; the description
    comes with the list, so nothing else is read. Pages wait JIBE_GAP seconds (the site's crawl-delay)."""
    host = token
    out, seen = [], set()
    for n, kw in enumerate(("intern", "internship", "co-op")):
        for page in range(1, 11):
            if n or page > 1:
                time.sleep(JIBE_GAP)
            d = _patient_json(f"https://{host}/api/jobs?keywords={kw}&page={page}&limit=100") or {}
            jobs = d.get("jobs") or []
            for j in jobs:
                x = j.get("data") or {}
                title, rid = (x.get("title") or "").strip(), x.get("req_id") or x.get("slug")
                if not title or rid in seen:
                    continue
                seen.add(rid)
                if not classify.INTERN.search(title) or classify.FOREIGN_TITLE.search(title) or STAFF_TITLE.search(title):
                    continue
                if x.get("country_code") != "US":
                    continue
                jd = _strip_html(" ".join(x.get(k) or "" for k in ("description", "qualifications", "responsibilities")))
                posted = iso(x.get("posted_date") or x.get("create_date"))
                out.append({"id": str(rid), "title": title, "url": f"https://{host}/careers-home/jobs/{x.get('slug') or rid}",
                            "company": company, "location": x.get("full_location") or x.get("location_name") or "",
                            "category": ((x.get("categories") or [{}])[0] or {}).get("name") or "", "posted": posted,
                            "updated": max(posted or 0, iso(x.get("update_date")) or 0) or None,
                            "kind": classify.kind(title, []), "field": tech.title_field(title),
                            "check": master_check("", "", NOT_THIS_ROLE.sub("", jd), title)})
            if len(jobs) < 100 or page * 100 >= (d.get("totalCount") or 0):
                break
    out.sort(key=lambda r: r["posted"] or 0, reverse=True)
    return out


def fetch_lever_all(token: str, company: str, now=None, cache=None) -> list[dict]:
    """Every US intern / co-op / student role on a Lever board, any age (description comes with the list)."""
    d = get_json(f"https://api.lever.co/v0/postings/{urllib.parse.quote(token)}?mode=json")
    out = []
    for j in d if isinstance(d, list) else []:
        cat = j.get("categories") or {}
        locs = [x for x in (cat.get("allLocations") or [cat.get("location")]) if x]
        created = int(j["createdAt"] / 1000) if j.get("createdAt") else None
        jd = " ".join([j.get("descriptionPlain") or "", j.get("additionalPlain") or ""] +
                      [_strip_html(x.get("content") or "") for x in j.get("lists") or []])
        r = _lab_row(j.get("text"), bool(re.search(r"intern|co-?op", cat.get("commitment") or "", re.I)), locs,
                     [j["country"]] if j.get("country") else None, j.get("id"), j.get("hostedUrl"), company,
                     cat.get("team") or cat.get("department"), created, created, jd)
        if r:
            out.append(r)
    out.sort(key=lambda r: r["posted"] or 0, reverse=True)
    return out


def fetch_smartrecruiters_all(token: str, company: str, now=None, cache=None, keep_place=None) -> list[dict]:
    """Every US intern / co-op on a SmartRecruiters company board, any age: its search for intern and co-op,
    the title must say so; each description read once (cached)."""
    budget, out, seen = [FULL_NEW_JDS], [], set()
    for q in ("intern", "co-op"):
        for page in range(10):
            d = get_json(f"https://api.smartrecruiters.com/v1/companies/{urllib.parse.quote(token)}/postings"
                         f"?limit=100&offset={page * 100}&q={urllib.parse.quote(q)}")
            rows = d.get("content") or []
            for j in rows:
                title, pid = (j.get("name") or "").strip(), j.get("id")
                if not title or pid in seen:
                    continue
                seen.add(pid)
                if not classify.INTERN.search(title) or classify.FOREIGN_TITLE.search(title) or STAFF_TITLE.search(title):
                    continue
                loc = j.get("location") or {}
                place = ", ".join(x for x in (loc.get("city"), loc.get("region")) if x) or ("Remote" if loc.get("remote") else "")
                if not classify.is_us([place], [loc.get("country")] if loc.get("country") else None):
                    continue
                if keep_place and not keep_place(place):
                    continue
                url = f"https://jobs.smartrecruiters.com/{token}/{pid}"
                detail = _sr_detail(token, pid)

                def read(detail=detail):
                    text, _, _ = detail()
                    return text, None, None, True
                c = cached_detail(cache, url, title, read, budget)
                posted = iso(j.get("releasedDate"))
                out.append({"id": str(pid), "title": title, "url": url, "company": company, "location": place,
                            "category": ((j.get("department") or {}).get("label") or ""), "posted": posted,
                            "updated": posted, "kind": classify.kind(title, []), "field": tech.title_field(title),
                            "check": c["check"] if c else _pending_check(title)})
            if len(rows) < 100 or (page + 1) * 100 >= (d.get("totalFound") or 0):
                break
    out.sort(key=lambda r: r["posted"] or 0, reverse=True)
    return out


# ---- small boards with a list feed and a per-role description (Boston startups, 2026-12-06) -------------------
def _feed_rows(items, company, cache, keep_place):
    """items: dicts {id, title, url, places, countries, category, posted, intern, read}; read() -> (jd, posted).
    Student titles in the US only; each description read once (cached), like the big sites."""
    budget, out = [FULL_NEW_JDS], []
    for it in items:
        title = (it.get("title") or "").strip()
        if not title or not (it.get("intern") or classify.INTERN.search(title) or LAB_STUDENT.search(title)):
            continue
        if STAFF_TITLE.search(title) or classify.FOREIGN_TITLE.search(title):
            continue
        locs = [x for x in it.get("places") or [] if x]
        if not classify.is_us(locs, [c for c in it.get("countries") or [] if c] or None):
            continue
        locs = order_places(locs)
        if keep_place and locs and not any(keep_place(x) for x in locs):
            continue

        def read(r=it["read"]):
            try:
                jd, posted = r()
            except (Gone, KeyError, AttributeError, json.JSONDecodeError) as e:   # gone or odd page: stays pending
                raise ValueError(str(e)) from None
            return jd, posted, None, True
        c = cached_detail(cache, it["url"], title, read, budget)
        posted = it.get("posted") or (c or {}).get("posted")
        out.append({"id": str(it["id"]), "title": title, "url": it["url"], "company": company,
                    "location": " · ".join(locs[:3]) + (f" +{len(locs) - 3}" if len(locs) > 3 else ""),
                    "category": it.get("category") or "", "posted": posted, "updated": posted,
                    "kind": classify.kind(title, []), "field": tech.title_field(title),
                    "check": c["check"] if c else _pending_check(title)})
    out.sort(key=lambda r: r["posted"] or 0, reverse=True)
    return out


def fetch_workable_all(token: str, company: str, now=None, cache=None, keep_place=None) -> list[dict]:
    """Every US intern / co-op on a Workable board (apply.workable.com; robots.txt allows all): the account's
    widget list, then each student role's description from the v2 job API."""
    acct = urllib.parse.quote(token)
    d = get_json(f"https://apply.workable.com/api/v1/widget/accounts/{acct}")
    items = []
    for j in d.get("jobs") or []:
        places = [", ".join(x for x in (l.get("city"), l.get("region")) if x) for l in j.get("locations") or [] if not l.get("hidden")]
        places = places or [", ".join(x for x in (j.get("city"), j.get("state")) if x)]
        if j.get("telecommuting"):
            places.append("Remote")
        sc = j.get("shortcode")

        def read(sc=sc):
            x = get_json(f"https://apply.workable.com/api/v2/accounts/{acct}/jobs/{sc}")
            jd = " ".join(_strip_html(x.get(k) or "") for k in ("description", "requirements", "benefits"))
            return jd, iso(x.get("published"))
        items.append({"id": sc, "title": j.get("title"), "url": j.get("url") or f"https://apply.workable.com/j/{sc}",
                      "places": places, "countries": [l.get("countryCode") for l in j.get("locations") or []] or None,
                      "category": j.get("department") or "", "posted": iso(j.get("published_on")),
                      "intern": bool(re.search(r"intern", j.get("employment_type") or "", re.I)), "read": read})
    return _feed_rows(items, company, cache, keep_place)


def fetch_bamboohr_all(token: str, company: str, now=None, cache=None, keep_place=None) -> list[dict]:
    """Every US intern / co-op on a BambooHR careers site (<co>.bamboohr.com; robots.txt allows all):
    /careers/list, then /careers/<id>/detail for each student role."""
    host = f"https://{urllib.parse.quote(token)}.bamboohr.com"
    d = get_json(f"{host}/careers/list")
    items = []
    for j in d.get("result") or []:
        loc, ats_loc = j.get("location") or {}, j.get("atsLocation") or {}
        place = ", ".join(x for x in (loc.get("city") or ats_loc.get("city"), loc.get("state") or ats_loc.get("state")) if x)
        if not place and str(j.get("isRemote")) in ("1", "True", "true"):
            place = "Remote"
        country = ats_loc.get("country")
        jid = j.get("id")

        def read(jid=jid):
            x = (get_json(f"{host}/careers/{jid}/detail").get("result") or {}).get("jobOpening") or {}
            return _strip_html(x.get("description") or ""), iso(x.get("datePosted"))
        items.append({"id": jid, "title": j.get("jobOpeningName"), "url": f"{host}/careers/{jid}",
                      "places": [place] if place else [], "countries": ["US" if country in (None, "United States") else country],
                      "category": j.get("departmentLabel") if j.get("departmentLabel") != "None" else "",
                      "intern": bool(re.search(r"intern", j.get("employmentStatusLabel") or "", re.I)), "read": read})
    return _feed_rows(items, company, cache, keep_place)


def fetch_rippling_all(token: str, company: str, now=None, cache=None, keep_place=None) -> list[dict]:
    """Every US intern / co-op on a Rippling board (ats.rippling.com; robots.txt blocks only /internal/): the
    board's job API, then each student role's page data for its description and date."""
    slug = urllib.parse.quote(token)
    items, page = [], 0
    while page < 20:
        d = get_json(f"https://ats.rippling.com/api/v2/board/{slug}/jobs?page={page}")
        for j in d.get("items") or []:
            locs = j.get("locations") or []
            url = j.get("url") or f"https://ats.rippling.com/{slug}/jobs/{j.get('id')}"

            def read(url=url):
                m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', get_text(url), re.S)
                jp = ((json.loads(m.group(1)) if m else {}).get("props") or {}).get("pageProps", {}).get("apiData", {}).get("jobPost") or {}
                desc = jp.get("description") or {}
                jd = " ".join(_strip_html(v or "") for v in (desc.values() if isinstance(desc, dict) else [desc]))
                return jd, iso(jp.get("createdOn"))
            items.append({"id": j.get("id"), "title": j.get("name"), "url": url,
                          "places": [l.get("name") or "" for l in locs], "countries": [l.get("countryCode") for l in locs],
                          "category": (j.get("department") or {}).get("name") or "", "read": read})
        page += 1
        if page >= (d.get("totalPages") or 1):
            break
    return _feed_rows(items, company, cache, keep_place)


FULL_FETCH = {"ashby": fetch_ashby_all, "greenhouse": fetch_greenhouse_all, "workday": fetch_workday_all,
              "apple": fetch_apple_all, "eightfold": fetch_eightfold_all, "oracle": fetch_oracle_all,
              "jibe": fetch_jibe_all, "lever": fetch_lever_all, "smartrecruiters": fetch_smartrecruiters_all,
              "workable": fetch_workable_all, "bamboohr": fetch_bamboohr_all, "rippling": fetch_rippling_all}
ONE_REQUEST = {"greenhouse", "ashby", "lever",   # a whole board in one request: outside the big-site time budget
               "workable", "bamboohr", "rippling"}   # one list request; only student roles' descriptions, read once
PLACE_FILTERED = {"workday", "eightfold", "oracle", "smartrecruiters", "workable", "bamboohr", "rippling"}   # can skip a role's description by place

# ---- Boston tab (2026-12-06): every company in Greater Boston / Massachusetts, its own board, MA roles only ----
# key -> (kind, token, company, hours). Big companies already in FULL_BOARDS (Amazon, Microsoft, Analog Devices...)
# are not repeated here: their Massachusetts roles come from their full lists.
_BOSTON = json.load(open(os.path.join(os.path.dirname(__file__), "boston_companies.json")))
BOSTON_BOARDS: dict[str, tuple] = {k: (v["kind"], v["token"], v["company"], v["hours"])
                                   for k, v in _BOSTON["boards"].items() if v["kind"] in FULL_FETCH}
BOSTON_LINKS: dict[str, dict] = _BOSTON["links"]
BOSTON_INFO: dict[str, dict] = _BOSTON["boards"]   # sector, where (HQ / office) per board key   # Boston companies with no readable board: listed with a link


def fetch_boston(kind: str, token: str, company: str, now=None, cache=None) -> list[dict]:
    """A Boston company's US intern / co-op roles that have a Massachusetts place."""
    kw = {"keep_place": classify.is_ma} if kind in PLACE_FILTERED else {}
    rows = FULL_FETCH[kind](token, company, now=now, cache=cache, **kw)
    return [r for r in rows if classify.is_ma(r.get("location") or "")]


def _amazon_search_all(now) -> list[dict]:
    out, seen = [], set()
    for q in AMAZON_QUERIES:
        for page in range(AMAZON_ALL_PAGES):
            rows = get_json(f"https://www.amazon.jobs/en/search.json?base_query={q}&country=USA&sort=recent"
                            f"&result_limit=100&offset={page * 100}").get("jobs") or []
            for j in rows:
                title, path = (j.get("title") or "").strip(), j.get("job_path") or ""
                if not path or path in seen or j.get("country_code") not in (None, "USA"):
                    continue
                if not classify.is_early_career(title, from_intern_feed=False) or classify.FOREIGN_TITLE.search(title):
                    continue
                seen.add(path)
                ago = ago_seconds(j.get("updated_time"))
                posted = day_start_pt(j.get("posted_date"))
                out.append({
                    "id": str(j.get("id_icims") or (re.search(r"/jobs/(\d+)", path) or [None, ""])[1]),
                    "title": title, "url": "https://www.amazon.jobs" + path,
                    "company": j.get("company_name") or "Amazon",
                    "location": j.get("normalized_location") or j.get("location") or "",
                    "category": j.get("job_category") or "",
                    "posted": posted, "updated": now - ago if ago is not None else posted,
                    "kind": classify.kind(title, []), "field": tech.title_field(title),
                    "_basic": _strip_html(j.get("basic_qualifications") or ""),
                    "_pref": _strip_html(j.get("preferred_qualifications") or ""),
                    "_desc": _strip_html(j.get("description") or ""),
                })
            if len(rows) < 100:
                break
    return out


def _amazon_query(q, company, now, seen):
    out = []
    for page in range(5):
        d = get_json(f"https://www.amazon.jobs/en/search.json?base_query={q}&country=USA&sort=recent"
                     f"&result_limit=100&offset={page * 100}")
        rows = d.get("jobs") or []
        oldest = now
        for j in rows:
            posted = day_start_pt(j.get("posted_date"))
            oldest = min(oldest, posted or now)
            if j.get("country_code") not in (None, "USA") or j.get("job_path") in seen:
                continue
            seen.add(j.get("job_path"))
            jd = _strip_html(" ".join(j.get(k) or "" for k in ("description", "basic_qualifications",
                                                               "preferred_qualifications")))
            row = _job("amazon", j.get("company_name") or company, j.get("title"),
                       "https://www.amazon.jobs" + (j.get("job_path") or ""),
                       [j.get("normalized_location") or j.get("location") or ""], ["US"], posted,
                       extra_intern="internship" in (j.get("primary_search_label") or ""), jd=jd or None)
            if row:
                row["posted_day"] = True
            out.append(row)
        if len(rows) < 100 or oldest < now - BIGTECH_DAYS * 86400:
            break
    return out


GOOGLE_DATA = re.compile(r"AF_initDataCallback\(\{key: 'ds:1', hash: '\d+', data:(.*?), sideChannel: \{\}\}\);</script>", re.S)


def fetch_google(token, company, now=None):
    """Google Careers search page, first page only (robots.txt disallows `page=`). The jobs are embedded as
    JSON. Google re-dates jobs when it edits them and sorts by that edit date, so we use the creation date
    (field 12): the conservative one."""
    s = get_text("https://www.google.com/about/careers/applications/jobs/results"
                 "?q=intern&location=United%20States&sort_by=date")
    m = GOOGLE_DATA.search(s)
    if not m:
        raise ValueError("google: no ds:1 data (page layout changed?)")
    out = []
    for j in (json.loads(m.group(1)) or [[]])[0] or []:
        try:
            jid, title, places = j[0], j[1], j[9] or []
            created = (j[12] or [None])[0]
        except (IndexError, TypeError):
            continue
        slug = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
        jd = _strip_html(" ".join((x[1] if isinstance(x, list) and len(x) > 1 else "") or ""
                                  for x in (j[3], j[4], j[10], j[15] if len(j) > 15 else None,
                                            j[19] if len(j) > 19 else None)))
        out.append(_job("google", company, title,
                        f"https://www.google.com/about/careers/applications/jobs/results/{jid}-{slug}",
                        [p[0] for p in places if p], [p[5] for p in places if p and len(p) > 5] or None,
                        int(created) if created else None, jd=jd or None))
    return out


APPLE_DATA = re.compile(r'__staticRouterHydrationData = JSON\.parse\((".*?")\);', re.S)


def fetch_apple(token, company, now=None):
    """jobs.apple.com Students team (internships) in the US, newest first; data embedded in the page."""
    out = []
    for page in (1, 2, 3):
        s = get_text("https://jobs.apple.com/en-us/search?sort=newest&location=united-states-USA"
                     f"&team=internships-STDNT-INTRN&page={page}")
        m = APPLE_DATA.search(s)
        if not m:
            raise ValueError("apple: no hydration data (page layout changed?)")
        sr = (json.loads(json.loads(m.group(1))).get("loaderData") or {}).get("search") or {}
        rows = sr.get("searchResults") or []
        for j in rows:
            locs = j.get("locations") or []
            countries = ["US" if "USA" in (l.get("countryID") or "") else (l.get("countryName") or "") for l in locs]
            places = [", ".join(x for x in (l.get("city"), l.get("stateProvince")) if x) or (l.get("name") or "")
                      for l in locs]
            out.append(_job("apple", company, j.get("postingTitle"),
                            f"https://jobs.apple.com/en-us/details/{j.get('id')}/{j.get('transformedPostingTitle') or ''}",
                            places or ["United States"], [c for c in countries if c] or ["US"],
                            iso(j.get("postDateInGMT")), extra_intern=True, jd=j.get("jobSummary") or None))
        if len(rows) < 20 or page * 20 >= (sr.get("totalRecords") or 0):
            break
    return out


FETCHERS = {"gh": fetch_greenhouse, "lever": fetch_lever, "ashby": fetch_ashby, "sr": fetch_smartrecruiters,
            "wd": fetch_workday, "oracle": fetch_oracle, "amazon": fetch_amazon, "google": fetch_google,
            "apple": fetch_apple}


def _spread(bid: str, every: int) -> int:
    """A stable offset in [0, every) per board, so first polls of many new boards spread over the interval."""
    return zlib.crc32(bid.encode()) % max(every, 1)


def _parse_key() -> str:
    return f"{PARSE_VERSION}|{eligibility.RULES_VERSION}"


def _slim(jobs: list[dict], since: int) -> dict:
    """What a board's result is cached as: jobs that can still be new in full, older ones as url -> date."""
    keep, old = [], {}
    for j in jobs:
        if j.get("posted") and j["posted"] < since:
            old[j["url"]] = j["posted"]
        else:
            keep.append({k: v for k, v in j.items() if k != "countries" and not k.startswith("_")})
    return {"jobs": keep, "old": old}


def _expand(cache: dict | None, bid: str) -> list[dict]:
    """Cached board result -> job rows: the full ones, plus slim {url, posted} rows for the older dates."""
    if not cache:
        return []
    rows = [{**j, "board": bid} for j in cache.get("jobs") or []]
    rows += [{"url": u, "posted": p, "board": bid, "_old": True} for u, p in (cache.get("old") or {}).items()]
    return rows


def is_hot(b: dict, now: int) -> bool:
    c = b.get("cache") or {}
    if c.get("jobs"):
        return True
    return any(p >= now - HOT_DAYS * 86400 for p in (c.get("old") or {}).values())


def next_check(bid: str, b: dict, now: int) -> int:
    if b["ats"] in ETAG_ATS or b["ats"] in ("amazon", "google", "apple") or is_hot(b, now):
        return now + HOT_EVERY
    return now + COLD_EVERY


def retry_soon(err: str) -> bool:
    """Rate limits, server trouble and network errors pass: try next run. Other 4xx (403, 410, 422: a board
    that refuses or moved) will not fix itself in 30 min: wait the cold interval."""
    if err == "gone":   # 404: 3 misses drop a board, so space them out (~9 h, as when boards were polled every 3 h)
        return False
    m = re.match(r"HTTP (\d+)", err or "")
    return not m or int(m.group(1)) in (408, 425, 429) or int(m.group(1)) >= 500


DEAD_RETRY = 7 * 86400   # a board that 404'd max_fails times is tried once a week (it may come back)


def poll(boards: dict[str, dict], max_fails: int = 3, known: dict | None = None, now: int | None = None,
         force: bool = False, window_start: int | None = None) -> tuple[list[dict], dict]:
    """Poll the boards that are due (all of them with force=True); every other live board answers from its
    cached result. Updates each board's `fails`, `next`, `etag` and `cache` in place. Returns (jobs, health).

    Rows for jobs too old to be new carry only url + posted (+ `_old`): build.py keeps them as old dates.
    `known` = JD results from earlier polls (url -> elig/jd_terms), so each JD is fetched once."""
    global KNOWN, FAILED
    KNOWN = known or {}
    FAILED = set()
    now = now or int(time.time())
    since = window_start or now - 2 * 86400
    pkey = _parse_key()
    jobs, health = [], {}
    for ats, fetch in FETCHERS.items():
        mine = [(bid, b) for bid, b in boards.items() if b["ats"] == ats]
        live = [(bid, b) for bid, b in mine if b.get("fails", 0) < max_fails]
        retry = [(bid, b) for bid, b in mine if b.get("fails", 0) >= max_fails
                 and now - b.get("dead_at", 0) >= DEAD_RETRY]
        for bid, b in live:
            if "next" not in b:   # never scheduled: spread first polls over the interval (due now if never read)
                b["next"] = 0 if not b.get("cache") else now + _spread(bid, COLD_EVERY)
        todo = [(bid, b) for bid, b in live if force or b.get("next", 0) <= now] + retry
        h = {"ok": True, "boards": len(live), "checked": len(todo), "unchanged": 0, "failed": 0, "rows": 0,
             "errors": {}}
        t0 = time.time()

        def one(item):
            bid, b = item
            fresh_etag = (b.get("etag") and b.get("pkey") == pkey and now - b.get("etag_t", 0) < ETAG_MAX_AGE
                          and b.get("cache") is not None)
            _CTX.etag = b.get("etag") if fresh_etag else None
            _CTX.new_etag = None
            try:
                takes_now = fetch in (fetch_smartrecruiters, fetch_workday, fetch_oracle, fetch_amazon)
                got = fetch(b["token"], b["company"], now=now) if takes_now else fetch(b["token"], b["company"])
                return bid, [j for j in got if j], None, _CTX.new_etag
            except NotModified:
                return bid, None, "304", None
            except Gone:
                return bid, None, "gone", None
            except urllib.error.HTTPError as e:  # e.g. 429, 5xx, 521 (Workday data center down): retry next run
                return bid, None, f"HTTP {e.code}", None
            except Exception as e:  # network trouble: try again next run, don't count as gone
                return bid, None, f"{type(e).__name__}", None

        with ThreadPoolExecutor(max_workers=WORKERS[ats]) as pool:
            for bid, got, err, etag in pool.map(one, todo):
                b = boards[bid]
                if err == "304":
                    h["unchanged"] += 1
                    b["fails"] = 0
                    b.pop("dead_at", None)
                elif err:
                    if err == "gone":
                        b["fails"] = b.get("fails", 0) + 1
                        if b["fails"] >= max_fails:
                            b["dead_at"] = now   # stops being polled; reported; retried after DEAD_RETRY
                    FAILED.add(bid)
                    h["failed"] += 1
                    h["errors"][err] = h["errors"].get(err, 0) + 1
                else:
                    b["fails"] = 0
                    b.pop("dead_at", None)
                    b["cache"] = _slim(got, since)
                    b["pkey"] = pkey
                    if etag:
                        b["etag"], b["etag_t"] = etag, now
                    else:
                        b.pop("etag", None)
                b["next"] = (next_check(bid, b, now) if err in (None, "304")
                             else now + HOT_EVERY if retry_soon(err) else now + COLD_EVERY)
        for bid, b in live:
            rows = _expand(b.get("cache"), bid)
            # a cached result can age past the window between polls: those rows become old dates too
            for r in rows:
                if not r.get("_old") and r.get("posted") and r["posted"] < since:
                    r.update({"_old": True})
            jobs.extend(rows)
            h["rows"] += sum(1 for r in rows if not r.get("_old"))
        h["seconds"] = round(time.time() - t0, 1)
        h["ok"] = h["checked"] == 0 or h["failed"] < h["checked"]
        h["hot"] = sum(1 for _, b in live if is_hot(b, now))
        # boards that stopped answering (404 x max_fails): the page lists them, so lost coverage is never silent
        h["dead"] = [{"company": b["company"], "board": bid, "since": b.get("dead_at")}
                     for bid, b in mine if b.get("fails", 0) >= max_fails]
        health[ATS_NAMES[ats]] = h
        print(f"[ats] {ATS_NAMES[ats]}: {h}", file=sys.stderr)
    return jobs, health
