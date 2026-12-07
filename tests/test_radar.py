import re
import json
import os
import urllib.error

import pytest

from radar import ats, build, classify, jdfetch, sources, store, tech

HERE = os.path.dirname(__file__)


@pytest.fixture(autouse=True)
def lenient_by_default(monkeypatch):
    """Most tests check merging, dates and sources with list-only jobs (no JD); the strict 'every check passes'
    filter has its own test below."""
    monkeypatch.setattr(build, "STRICT", False)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Tests never touch the internet: any JD page fetch fails unless a test passes its own fake."""
    def offline(url, body=None, timeout=20):
        raise jdfetch.urllib.error.URLError("offline in tests")
    monkeypatch.setattr(jdfetch, "http", offline)


def fixture(name):
    with open(os.path.join(HERE, "fixtures", name)) as f:
        return json.load(f)


def test_kind_coop_from_title_or_term():
    assert classify.kind("Software Engineering Co-op", []) == "co-op"
    assert classify.kind("ML Intern", ["Spring 2027"]) == "co-op"
    assert classify.kind("ML Intern", ["Summer 2027"]) == "intern"
    assert classify.kind("Cooperative Education Student", []) == "co-op"
    assert classify.kind("Cooperative Engineer", []) == "intern"  # plain 'cooperative' is not a co-op


def test_field_and_places():
    assert classify.field("Robotics Intern", None) == "Hardware"
    assert classify.field("x", "Software Engineering") == "Software"
    assert classify.places(["Boston, MA", "Remote in USA"]) == ["Boston/MA", "Remote"]
    assert classify.places(["Austin, TX"]) == []


def test_norm_url_drops_tracking():
    a = store.norm_url("https://Jobs.Lever.co/acme/123/?utm_source=x&lever-source=Simplify")
    assert a == "https://jobs.lever.co/acme/123"


def test_parsers_on_real_samples():
    s = sources.parse_simplify(fixture("simplify_sample.json"))
    v = sources.parse_vansh(fixture("vansh_sample.json"))
    assert s and v
    for j in s + v:
        assert j["company"] and j["title"] and j["url"]
        assert isinstance(j["posted"], int)
    assert any("Spring 2027" in j["terms"] for j in s)


def _matches(out_dir):
    """Jobs in the "My matches" view (the page also carries every other US co-op/intern role for "All roles")."""
    return [j for j in json.load(open(os.path.join(str(out_dir), "jobs.json")))["jobs"] if j.get("match", True)]


def _fake_fetch(now, simplify_rows, vansh_rows):
    def fetch(url):
        return simplify_rows if "SimplifyJobs" in url else vansh_rows
    return fetch


def _row(company, title, posted, url="https://boards.greenhouse.io/acme/jobs/1", terms=("Summer 2027",), **kw):
    r = {"company_name": company, "title": title, "date_posted": posted, "url": url,
         "locations": ["Boston, MA"], "terms": list(terms), "active": True, "is_visible": True}
    r.update(kw)
    return r


def test_first_run_does_not_flood_and_second_run_finds_new(tmp_path):
    now = 2_000_000_000
    state, out = str(tmp_path / "seen.json.gz"), str(tmp_path / "out")
    old = _row("Acme", "Data Intern", now - 30 * 86400)
    fresh = _row("Beta", "ML Co-op", now - 3600, url="https://jobs.lever.co/beta/9")
    meta = build.run(state, out, fetch=_fake_fetch(now, [old, fresh], []), poll="no", now=now)
    assert meta["bootstrap"] is True
    assert meta["count_24h"] == 1  # only the natively fresh one

    # Next run: a vansh-only job without a usable date appears -> first_seen makes it new.
    vjob = {"company_name": "Gamma", "title": "SWE Intern", "date_posted": None, "url": "https://go.vansh.nyc/abc",
            "locations": ["Remote"], "season": "Fall", "active": True, "is_visible": True}
    meta2 = build.run(state, out, fetch=_fake_fetch(now, [old, fresh], [vjob]),
                      resolve=lambda u: "https://jobs.ashbyhq.com/gamma/1", poll="no", now=now + 600)
    data = json.load(open(os.path.join(out, "jobs.json")))
    gamma = [j for j in data["jobs"] if j["company"] == "Gamma"][0]
    assert gamma["url"] == "https://jobs.ashbyhq.com/gamma/1"
    assert gamma["kind"] == "co-op" and gamma["places"] == ["Remote"]
    assert meta2["count_24h"] == 2
    assert all(j["company"] != "Acme" for j in data["jobs"])  # 30 days old is outside the 7-day window


def test_merge_dedupes_across_feeds(tmp_path):
    now = 2_000_000_000
    a = _row("Acme Inc", "Data Science Intern", now - 7200)
    b = {"company_name": "Acme Inc.", "title": "Data Science Intern", "date_posted": now - 3600,
         "url": "https://go.vansh.nyc/x", "locations": ["Remote"], "season": "Summer", "active": True, "is_visible": True}
    build.run(str(tmp_path / "s.gz"), str(tmp_path / "o"), fetch=_fake_fetch(now, [a], [b]),
              resolve=lambda u: u, poll="no", now=now)
    data = json.load(open(tmp_path / "o" / "jobs.json"))
    assert len(data["jobs"]) == 1
    j = data["jobs"][0]
    assert j["sources"] == ["Simplify", "vanshb03"]
    assert j["url"].startswith("https://boards.greenhouse.io")
    assert j["posted"] == now - 7200  # earliest date wins


def test_broken_feed_is_reported_not_fatal(tmp_path):
    def fetch(url):
        if "vanshb03" in url:
            raise TimeoutError("slow")
        return [_row("Acme", "Intern", 2_000_000_000 - 60)]
    meta = build.run(str(tmp_path / "s.gz"), str(tmp_path / "o"), fetch=fetch, poll="no", now=2_000_000_000)
    assert meta["sources"]["Simplify"]["ok"] and not meta["sources"]["vanshb03"]["ok"]


def test_us_only():
    us = ["Boston, MA", "NYC", "Remote in USA", "Melbourne, FL", "Carlsbad, Ca", "Albuquerque, New Mexico", "California"]
    non = ["Toronto, ON, Canada", "London, UK", "Remote in Canada", "Waterloo, ON", "Bengaluru, India", "Melbourne, Australia"]
    assert all(classify.loc_country(l) == "US" for l in us), [l for l in us if classify.loc_country(l) != "US"]
    assert all(classify.loc_country(l) == "X" for l in non), [l for l in non if classify.loc_country(l) != "X"]
    assert classify.is_us(["Remote"])                      # can't tell -> keep
    assert classify.is_us(["Toronto, ON", "Austin, TX"])   # any US place -> keep
    assert not classify.is_us(["Remote", "London, UK"])
    assert not classify.is_us(["Remote"], ["CA"]) and classify.is_us(["Remote"], ["US"])


def test_terms_from_title():
    assert classify.terms_from_title("SWE Intern - Summer 2027") == ["Summer 2027"]
    assert classify.terms_from_title("Co-op, Fall '26") == ["Fall 2026"]
    assert classify.terms_from_title("Data Intern") == []


def test_discover_boards():
    b = ats.discover([
        ("Stripe", "https://boards.greenhouse.io/stripe/jobs/123?gh_jid=123"),
        ("Acme", "https://job-boards.greenhouse.io/acme/jobs/9"),
        ("Plaid", "https://jobs.lever.co/plaid/abc-123/apply"),
        ("Ramp", "https://jobs.ashbyhq.com/ramp/uuid"),
        ("Visa", "https://jobs.smartrecruiters.com/Visa/7444?trid=x"),
        ("EU", "https://jobs.eu.lever.co/euco/1"),
        ("Other", "https://careers.example.com/1"),
    ])
    assert set(b) == {"gh:stripe", "gh:acme", "lever:plaid", "ashby:ramp", "sr:visa"}
    assert b["sr:visa"]["token"] == "Visa" and b["gh:stripe"]["company"] == "Stripe"


def test_ats_parsers_keep_us_interns_only(monkeypatch):
    responses = {
        "boards-api.greenhouse.io": {"jobs": [
            {"title": "Software Engineering Intern, Summer 2027", "absolute_url": "https://x.com/j/1",
             "location": {"name": "New York, NY"}, "first_published": "2026-11-13T10:00:00-05:00"},
            {"title": "Senior Engineer", "absolute_url": "https://x.com/j/2", "location": {"name": "New York, NY"},
             "first_published": "2026-11-13T10:00:00-05:00"},
            {"title": "Data Intern", "absolute_url": "https://x.com/j/3", "location": {"name": "Toronto, ON"},
             "first_published": "2026-11-13T10:00:00-05:00"},
            {"title": "International Sales Lead", "absolute_url": "https://x.com/j/4", "location": {"name": "Austin, TX"}},
        ]},
        "api.lever.co": [
            {"text": "Hardware Co-op", "hostedUrl": "https://jobs.lever.co/a/1", "createdAt": 1794500000000,
             "country": "US", "categories": {"commitment": "Full-time", "allLocations": ["Remote"]}},
            {"text": "Research Associate", "hostedUrl": "https://jobs.lever.co/a/2", "createdAt": 1794500000000,
             "country": "US", "categories": {"commitment": "Intern", "location": "Seattle, WA"}},
            {"text": "ML Intern", "hostedUrl": "https://jobs.lever.co/a/3", "createdAt": 1794500000000,
             "country": "GB", "categories": {"commitment": "Intern", "location": "Remote"}},
        ],
        "api.ashbyhq.com": {"jobs": [
            {"title": "AI Intern", "jobUrl": "https://jobs.ashbyhq.com/r/1", "location": "Remote (US)",
             "employmentType": "Intern", "publishedAt": "2026-11-13T17:12:35.753+00:00", "isListed": True,
             "address": {"postalAddress": {"addressCountry": "USA"}}},
            {"title": "Hidden Intern", "jobUrl": "https://jobs.ashbyhq.com/r/2", "isListed": False},
        ]},
        "api.smartrecruiters.com": {"content": [
            {"id": "7", "name": "Finance Intern", "releasedDate": "2026-11-13T12:00:00.000Z",
             "location": {"city": "Chicago", "region": "IL", "country": "us"}},
        ]},
    }
    monkeypatch.setattr(ats, "get_json", lambda url, **k: next(v for h, v in responses.items() if h in url))
    gh = ats.fetch_greenhouse("x", "X")
    assert [j["title"] for j in gh if j] == ["Software Engineering Intern, Summer 2027"]
    assert [j for j in gh if j][0]["terms"] == ["Summer 2027"]
    lv = [j["title"] for j in ats.fetch_lever("a", "A") if j]
    assert lv == ["Hardware Co-op", "Research Associate"]          # commitment=Intern counts; GB dropped
    assert [j["title"] for j in ats.fetch_ashby("r", "R") if j] == ["AI Intern"]
    sr = [j for j in ats.fetch_smartrecruiters("s", "S") if j]
    assert len(sr) == 1 and sr[0]["url"] == "https://jobs.smartrecruiters.com/s/7"


def test_poll_merges_with_lists_and_first_poll_is_quiet(tmp_path):
    now = 2_000_000_000
    listed = _row("Acme", "ML Intern", now - 3600, url="https://boards.greenhouse.io/acme/jobs/1")
    board_jobs = [
        # same job as the list (same URL) -> one row with two sources, earlier date wins
        {"source": "Greenhouse", "company": "Acme", "title": "Machine Learning Intern",
         "url": "https://boards.greenhouse.io/acme/jobs/1", "locations": ["Boston, MA"], "terms": [],
         "posted": now - 7200, "field": None, "sponsorship": None},
        # a co-op only the board has, with no date
        {"source": "Greenhouse", "company": "Acme", "title": "Data Platform Co-op",
         "url": "https://boards.greenhouse.io/acme/jobs/2", "locations": ["Boston, MA"], "terms": [],
         "posted": None, "field": None, "sponsorship": None},
    ]
    calls = []

    def fake_poll(boards):
        calls.append(sorted(boards))
        return list(board_jobs), {"Greenhouse": {"ok": True, "boards": 1, "failed": 0, "rows": 2}}

    st, out = str(tmp_path / "s.gz"), str(tmp_path / "o")
    build.run(st, out, fetch=_fake_fetch(now, [listed], []), poll="no", now=now)          # lists only
    build.run(st, out, fetch=_fake_fetch(now, [listed], []), poll_fn=fake_poll, now=now + 60)  # first poll
    assert calls == [sorted(["gh:acme", *ats.FIXED_BOARDS])]   # discovered boards + the big employers' sites
    data = json.load(open(tmp_path / "o" / "jobs.json"))
    acme = [j for j in data["jobs"] if j["url"].endswith("/1")]
    assert len(acme) == 1 and set(acme[0]["sources"]) == {"Simplify", "Greenhouse"} and acme[0]["posted"] == now - 7200
    assert not any(j["title"] == "Data Platform Co-op" for j in data["jobs"])  # undated + first poll -> not new

    # A later poll finds a new undated board job -> new, dated by first_seen.
    board_jobs.append({"source": "Greenhouse", "company": "Acme", "title": "Firmware Software Co-op",
                       "url": "https://boards.greenhouse.io/acme/jobs/3", "locations": ["Boston, MA"], "terms": [],
                       "posted": None, "field": None, "sponsorship": None})
    meta = build.run(st, out, fetch=_fake_fetch(now, [listed], []), poll_fn=fake_poll, poll="yes", now=now + 7200)
    data = json.load(open(tmp_path / "o" / "jobs.json"))
    fw = [j for j in data["jobs"] if j["title"] == "Firmware Software Co-op"][0]
    assert fw["posted"] == now + 7200 and fw["kind"] == "co-op"
    assert meta["boards"]["Greenhouse"] == 1 and meta["sources"]["Greenhouse"]["ok"]

    # 'auto' polls every run (each board keeps its own schedule inside ats.poll); 'no' reuses the last result.
    build.run(st, out, fetch=_fake_fetch(now, [listed], []), poll_fn=fake_poll, poll="no", now=now + 7200 + 1800)
    assert len(calls) == 2
    data = json.load(open(tmp_path / "o" / "jobs.json"))
    assert any(j["title"] == "Firmware Software Co-op" for j in data["jobs"])


def test_lists_drop_non_us(tmp_path):
    now = 2_000_000_000
    ca = _row("Maple", "Data Intern", now - 60, url="https://x.ca/1")
    ca["locations"] = ["Toronto, ON, Canada"]
    build.run(str(tmp_path / "s"), str(tmp_path / "o"), fetch=_fake_fetch(now, [ca], []), poll="no", now=now)
    assert json.load(open(tmp_path / "o" / "jobs.json"))["jobs"] == []


def test_vansh_shortlink_merges_with_board_by_url(tmp_path):
    now = 2_000_000_000
    v = {"company_name": "SharkNinja", "title": "Digital Data Technology Intern", "date_posted": now - 3600,
         "url": "https://go.vansh.nyc/q1", "locations": ["Needham, MA"], "season": "Spring", "active": True, "is_visible": True}
    board = [{"source": "Greenhouse", "company": "SharkNinja", "title": "Spring 2027: Digital Data Technology Intern",
              "url": "https://boards.greenhouse.io/sharkninja/jobs/77", "locations": ["Needham, MA, United States"],
              "terms": ["Spring 2027"], "posted": now - 7200, "field": None, "sponsorship": None}]
    build.run(str(tmp_path / "s"), str(tmp_path / "o"), fetch=_fake_fetch(now, [], [v]),
              resolve=lambda u: "https://boards.greenhouse.io/sharkninja/jobs/77?utm_source=vansh",
              poll="yes", poll_fn=lambda b: (list(board), {}), now=now)
    jobs = json.load(open(tmp_path / "o" / "jobs.json"))["jobs"]
    assert len(jobs) == 1 and set(jobs[0]["sources"]) == {"vanshb03", "Greenhouse"}


def test_discover_workday_and_oracle():
    b = ats.discover([
        ("NVIDIA", "https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/job/US-CA-Santa-Clara/Intern_JR1"),
        ("Acme", "https://wd3.myworkdaysite.com/recruiting/acme/AcmeCareers/job/Boston/X_1"),
        ("WTW", "https://eedu.fa.em3.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1003/job/202607277"),
    ])
    assert b["wd:nvidia.wd5.myworkdayjobs.com|nvidia|nvidiaexternalcareersite"]["token"] == \
        "nvidia.wd5.myworkdayjobs.com|nvidia|NVIDIAExternalCareerSite"
    assert "wd:wd3.myworkdaysite.com|acme|acmecareers" in b
    assert b["oracle:eedu.fa.em3.oraclecloud.com|cx_1003"]["token"] == "eedu.fa.em3.oraclecloud.com|CX_1003"


def test_workday_posted_text():
    now = 2_000_000_000
    assert ats.workday_posted("Posted Today", now) == now
    assert ats.workday_posted("Posted Yesterday", now) == now - 36 * 3600
    assert ats.workday_posted("Posted 3 Days Ago", now) == now - int(3.5 * 86400)
    assert ats.workday_posted("Posted 30+ Days Ago", now) == now - 31 * 86400
    assert ats.workday_posted(None, now) is None


def test_workday_uses_job_type_facet(monkeypatch):
    now = 2_000_000_000
    calls = []
    facets = [{"facetParameter": "jobFamilyGroup", "values": [{"descriptor": "Engineering", "id": "e"}]},
              {"facetParameter": "locationMainGroup", "values": [
                  {"facetParameter": "locationHierarchy1", "descriptor": "Locations",
                   "values": [{"descriptor": "China", "id": "cn"}, {"descriptor": "United States of America", "id": "us"}]}]},
              {"facetParameter": "workerSubType", "values": [
                  {"descriptor": "Regular Employee", "id": "r"}, {"descriptor": "Intern (Fixed Term)", "id": "i"},
                  {"descriptor": "New College Graduate", "id": "g"}]}]
    posts = [{"title": "Hardware Engineer - Summer 2027", "externalPath": "/job/US-CA/HW_1",
              "locationsText": "US, CA, Santa Clara", "postedOn": "Posted Today"},
             {"title": "Software Intern", "externalPath": "/job/China/SW_2", "locationsText": "China, Shanghai",
              "postedOn": "Posted Today"},
             {"title": "ML Intern", "externalPath": "/job/x/ML_3", "locationsText": "3 Locations", "postedOn": None}]

    def fake(url, body=None, **k):
        calls.append(body)
        return {"facets": facets, "total": 3} if body["limit"] == 1 else {"jobPostings": posts, "total": 3}
    monkeypatch.setattr(ats, "get_json", fake)
    jobs = [j for j in ats.fetch_workday("nvidia.wd5.myworkdayjobs.com|nvidia|Ext", "NVIDIA", now=now) if j]
    assert calls[1]["appliedFacets"] == {"workerSubType": ["i"], "locationHierarchy1": ["us"]}
    assert calls[1]["searchText"] == ""
    # trusted facets: every returned job counts (the fake server ignores facets, real Workday filters China out)
    assert [j["title"] for j in jobs] == ["Hardware Engineer - Summer 2027", "Software Intern", "ML Intern"]
    assert jobs[0]["url"] == "https://nvidia.wd5.myworkdayjobs.com/Ext/job/US-CA/HW_1" and jobs[0]["posted"] == now


def test_workday_falls_back_to_text_search(monkeypatch):
    bodies = []

    def fake(url, body=None, **k):
        if body is None:  # job detail (JD) request for a non-tech title
            return {"jobPostingInfo": {"jobDescription": "<p>Python, SQL and machine learning models</p>",
                                       "country": {"descriptor": "United States of America"}}}
        bodies.append(body)
        if body["limit"] == 1:
            return {"facets": [{"facetParameter": "timeType", "values": [{"descriptor": "Full time", "id": "f"}]}]}
        return {"jobPostings": [{"title": "Account Specialist", "externalPath": "/job/a", "locationsText": "Chicago, Illinois"},
                                {"title": "Risk Co-op", "externalPath": "/job/b", "locationsText": "Chicago, Illinois"}],
                "total": 2}
    monkeypatch.setattr(ats, "get_json", fake)
    jobs = [j for j in ats.fetch_workday("x.wd1.myworkdayjobs.com|x|S", "X") if j]
    assert [b["searchText"] for b in bodies[1:]] == ["intern", "co-op"]
    assert [j["title"] for j in jobs] == ["Risk Co-op"]  # fuzzy text hits need an intern/co-op title
    assert jobs[0]["jd_terms"] == ["machine learning", "python", "sql"]  # non-tech title -> JD fetched


def test_workday_board_without_us_is_skipped_and_no_facet_needs_us_place(monkeypatch):
    fr = [{"facetParameter": "locationMainGroup", "values": [{"facetParameter": "locationCountry",
          "descriptor": "Location Country", "values": [{"descriptor": "France", "id": "fr"}]}]}]
    monkeypatch.setattr(ats, "get_json", lambda url, body=None, **k: {"facets": fr, "total": 0})
    assert ats.fetch_workday("t.wd3.myworkdayjobs.com|t|C", "T") == []

    def fake(url, body=None, **k):
        if body["limit"] == 1:
            return {"facets": []}
        return {"jobPostings": [{"title": "Stage Intern", "externalPath": "/a", "locationsText": "Cannes"},
                                {"title": "Data Intern", "externalPath": "/b", "locationsText": "Austin, TX"}], "total": 2}
    monkeypatch.setattr(ats, "get_json", fake)
    assert [j["title"] for j in ats.fetch_workday("t.wd3.myworkdayjobs.com|t|C", "T") if j] == ["Data Intern"]


def test_oracle_stops_paging_past_window(monkeypatch):
    now = 2_000_000_000
    from datetime import datetime, timezone
    day = lambda n: datetime.fromtimestamp(now - n * 86400, timezone.utc).strftime("%Y-%m-%d")
    urls = []

    def fake(url, **k):
        urls.append(url)
        kw = "intern" if "keyword=intern" in url else "co-op"
        page = int(re.search(r"offset=(\d+)", url).group(1)) // ats.ORACLE_PAGE
        reqs = [{"Id": f"{kw}{page}{i}", "Title": f"Data Intern {kw} {page}-{i}", "PostedDate": day(page * 6 + i // 10),
                 "PrimaryLocation": "Austin, TX, United States", "PrimaryLocationCountry": "US"} for i in range(25)]
        return {"items": [{"requisitionList": reqs}]}
    monkeypatch.setattr(ats, "get_json", fake)
    jobs = [j for j in ats.fetch_oracle("h.fa.oraclecloud.com|CX_1", "H", now=now) if j]
    assert sum("keyword=intern" in u for u in urls) == 3  # pages 0-2; page 2 is 12+ days old -> stop
    assert jobs[0]["url"] == "https://h.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/intern00"


def test_foreign_codes_and_titles():
    assert classify.loc_country("MX-BCN-MEXICALI-238 ~ Blvd Venustiano Carranza") == "X"
    assert classify.loc_country("US-CA-SANTA-CLARA") == "US"
    for t in ["Werkstudent Lean Management (m/w/d)", "STAGE - Ingénieur F/H", "Working Student (m/f/d)", "Year in Industry- Engineering"]:
        assert classify.FOREIGN_TITLE.search(t), t
    assert not classify.FOREIGN_TITLE.search("Software Engineering Intern - Summer 2027")
    assert classify.kind("2027 Spring Co op Biologics Design", []) == "co-op"


def test_new_board_type_first_poll_is_quiet(tmp_path):
    now = 2_000_000_000
    st, out = str(tmp_path / "s"), str(tmp_path / "o")
    old = [_row("A", "Old Intern", now - 60 * 86400, url="https://boards.greenhouse.io/a/jobs/0")]  # gives a board
    gh = {"source": "Greenhouse", "company": "A", "title": "Data Intern", "url": "https://g/1", "locations": ["Boston, MA"],
          "terms": [], "posted": None, "field": None, "sponsorship": None}
    wd = {**gh, "source": "Workday", "company": "B", "url": "https://w/1"}
    build.run(st, out, fetch=_fake_fetch(now, old, []), poll="no", now=now)
    build.run(st, out, fetch=_fake_fetch(now, old, []), poll="yes",
              poll_fn=lambda b: ([gh], {"Greenhouse": {"ok": True}}), now=now + 60)
    # Workday is added later: its undated jobs on its first poll are known, not new; Greenhouse's new one is new.
    gh2 = {**gh, "title": "ML Intern", "url": "https://g/2"}
    build.run(st, out, fetch=_fake_fetch(now, old, []), poll="yes",
              poll_fn=lambda b: ([gh, gh2, wd], {"Greenhouse": {"ok": True}, "Workday": {"ok": True}}), now=now + 7200)
    titles = {(j["company"], j["title"]) for j in json.load(open(tmp_path / "o" / "jobs.json"))["jobs"]}
    assert ("A", "ML Intern") in titles and ("B", "Data Intern") not in titles


def test_tech_titles():
    yes = {"Inference Engineer Intern": "AI/ML", "Forward Deployed Engineer Intern": "AI/ML", "FDE Intern": "AI/ML",
           "AI Engineer Co-op": "AI/ML", "Machine Learning Intern": "AI/ML", "LLM Post-Training Research Intern": "AI/ML",
           "Model Evals Intern": "AI/ML", "Agentic AI Developer Intern": "AI/ML", "Applied Scientist Intern": "AI/ML",
           "Computer Vision Co-op": "AI/ML", "MLOps Intern": "AI/ML",
           "Data Engineer Intern": "Data", "Business Intelligence Co-op": "Data", "Analytics Engineer Intern": "Data",
           "Software Engineer Intern": "Software", "SWE Intern": "Software", "Full Stack Developer Co-op": "Software",
           "Site Reliability Engineering Intern": "Software", "Embedded Software Co-op": "Software",
           "Computational Biology Intern": "Data"}
    for t, f in yes.items():
        assert tech.title_field(t) == f, (t, tech.title_field(t))
    assert tech.title_field("Data Center Software Engineer Intern")  # still a tech job
    for t in ["Mechanical Engineering Intern", "Finance Intern", "Data Entry Intern", "Business Development Intern",
              "Insurance Agent Intern", "Marketing Intern", "Supply Chain Co-op", "Teaching Assistant - Data Structures",
              "2027 Data Center Growth & Development Intern - NYC", "Grad Intern - Computational Chemistry",
              "Product Marketing MBA Intern, AI Infrastructure — Summer 2027",
              "Technical Product Marketing MBA Intern, AI Infrastructure - Summer 2027"]:  # live audit
        assert tech.title_field(t) is None, t


def test_tech_jd_rule():
    marketing = tech.jd_terms("<p>Use AI tools and Excel to support campaigns. Python a plus.</p>")
    assert not tech.jd_is_tech(marketing)
    ml = tech.jd_terms("Build machine learning pipelines in Python with PyTorch and SQL.")
    ops = tech.jd_terms("Area manager: data analytics with Python, SQL, Tableau and Power BI.")
    assert not tech.jd_is_tech(ops)  # BI tools alone don't make a tech role
    assert tech.jd_is_tech(ml) and tech.jd_field(ml) == "AI/ML"
    assert not tech.jd_is_tech(tech.jd_terms("python sql aws docker"))  # no core term
    assert tech.classify("Research Intern", None, ml) == ("AI/ML", "JD")
    assert tech.classify("Forestry Intern", "AI/ML/Data", None) is None  # list category ignored
    assert tech.classify("Research Intern", None, None) is None
    assert tech.jd_terms(None) is None


def test_build_keeps_only_tech_and_two_days(tmp_path):
    now = 2_000_000_000
    rows = [_row("A", "Software Engineer Intern", now - 3600),
            _row("B", "Finance Intern", now - 3600, url="https://x/b"),
            _row("C", "Data Science Intern", now - 3 * 86400, url="https://x/c")]  # tech but 3 days old
    meta = build.run(str(tmp_path / "s"), str(tmp_path / "o"), fetch=_fake_fetch(now, rows, []), poll="no", now=now)
    jobs = _matches(tmp_path / "o")
    assert [j["company"] for j in jobs] == ["A"] and jobs[0]["why"] == "title"
    assert meta["not_tech_skipped"] == 1


# ---- eligibility (sentences are real, from intern JDs collected 2026-11-13) ---------------------------------
from radar import eligibility as elig


def _e(s):
    return elig.check(s)


def test_elig_auth():
    no = ["Due to the nature of our work US Citizenship is required.",
          "Eligible and able to obtain and maintain a government clearance",
          "To conform to export regulations, applicant must be a U.S. citizen, lawful permanent resident, protected individual as defined by 8 U.S.C.",
          "Applicants requiring future sponsorship for continued work authorization (for example, following F-1 OPT/CPT, or J-1 status) are not eligible.",
          "Applicants must be legally authorized to work in the United States for any employer without requiring current or future visa sponsorship (for example, employment-based visas such as H-1B, F-1/OPT, or similar)",
          "Ability to obtain a security clearance",
          # KBR Defense & Intel (Dheepak's strict list, 2026-11-14)
          "Security Requirements: Security Clearance: Ability to obtain a U.S. Government Secret Security Clearance.",
          # Sanofi co-op (Dheepak caught this one, 2026-11-14)
          "Students currently on CPT, OPT, or STEM OPT usually require future sponsorship for long term employment "
          "and do not meet the Internal requirements for this program unless eligible for an alternative long-term status.",
          "Must be permanently authorized to work in the U.S. and not require sponsorship of an employment visa "
          "(e.g., H-1B or green card) at the time of application or in the future."]
    for s in no:
        assert _e(s)["auth"] == "no", s
    cpt = ["Work authorization is required on the first day of employment including F-1 students using CPT, OPT or STEM OPT.",
           "F-1 students are eligible if they are using Curricular Practical Training (CPT)."]
    for s in cpt:
        assert _e(s)["auth"] == "cpt", s
    check = ["Applicants must be authorized to work for any employer in the U.S.",
             "We are unable to sponsor or take over sponsorship of an employment Visa at this time.",
             "Applicants must be currently authorized to work in the United States without the need for employer sponsorship now or in the future.",
             "This position is not eligible for sponsorship.",
             "Candidates must not require sponsorship of an employment visa at the time of application or in the future."]
    for s in check:  # recognised as "no sponsorship", but that passes: CPT/OPT is work authorization
        assert _e(s)["labels"]["sponsorship"] == "no_sponsorship" and _e(s)["auth"] == "ok", s
    assert _e("Comply with U.S. export laws without sponsorship for an export license.")["auth"] == "ok"
    assert _e("We consider applicants regardless of race, citizenship, or veteran status.")["auth"] == "ok"
    assert _e("Interns will not be eligible for company-sponsored benefits such as the 401(k).")["auth"] == "ok"


def test_elig_degree():
    ok = ["Currently pursuing a BS, MS, or PhD in Robotics, Computer Science, AI/ML",
          "Currently pursuing a Bachelor's or Master's degree in Mechanical Engineering",
          "Rising junior, senior, or graduate-level student preferred.",
          "All education levels (Bachelor's, Master's, or Ph.D.) welcome",
          "Completion of at least two years of an undergraduate or graduate degree program in a quantitative field",
          "Currently pursuing a BS or MS in Computer Engineering",
          "Currently pursuing a B.S. or higher in Computer Science or a related technical field",   # Ramp, live audit
          "Open to college sophomore, junior, senior, recent grad, or 1st or 2nd master's student"]  # Envita
    for s in ok:
        assert _e(s)["degree"] == "ok", s
    no = ["Currently pursuing a Bachelor's degree in Computer Science, Software Engineering, or a closely related field.",
          "Rising junior or senior standing.",
          "Currently enrolled in an Undergraduate degree program majoring in Engineering",
          "Currently enrolled in a Bachelor's program in Mechanical Engineering",
          "Must be enrolled in a PhD program",
          "Job Qualifications Undergraduate student pursuing a STEM major, with a 3.5 GPA or above",   # Encore, 2026-11-14
          "Job Qualifications Bachelor's degree in process Experience programming with C#"]
    for s in no:
        assert _e(s)["degree"] == "no", s
    # Explicit master's exclusion beats the word "Masters" (Twitch on amazon.jobs, 2026-12-04)
    for s in ["Basic Qualifications BA/BS Graduation Year: Winter 2027 or Spring/Summer 2028. No Masters/PhD Eagerness",
              "This internship is for undergraduate students at North American colleges/universities",
              "Master's students are not eligible for this program.",
              "This role is not open to graduate students.",
              "We do not accept Master's or PhD applicants; bachelor's only."]:
        assert _e(s)["degree"] == "no", s
    assert _e("No master's degree required. Pursuing a BS or MS in CS.")["degree"] == "ok"
    assert _e("Proficient in MS Excel and PowerPoint.")["degree"] == "unknown"  # MS Office is not a degree
    assert _e("Bachelor's degree preferred, any major considered.")["degree"] == "check"


def test_elig_grad_window():
    assert elig.GRAD == (2028, 5)
    ok = ["Undergraduate or master's students graduating between December 2027 and June 2028",
          "Expected to graduate by Summer 2028", "graduating in Fall 2027 or later",
          "Graduating in Summer/Fall/Winter 2027 or Spring/Summer 2028."]
    for s in ok:
        assert _e(s)["grad"] == "ok", s
    no = ["Graduating class of 2029 pursuing a Masters or Doctorate degree",
          "on track to graduate in December 2028 or Spring 2029.",
          "Recent college or university graduates from Spring/Summer/Fall/Winter 2026 with a relevant degree.",
          "Expected Date of Graduation – May 2026"]
    for s in no:
        assert _e(s)["grad"] == "no", s
    assert _e("Opportunity to transition into a full-time role upon graduation in 2027.")["grad"] is None
    # real page text (menu, no punctuation): the 2027 in the job title is not a graduation date
    menu = ("Molex Product Management Internship 2027 - Aerospace Solutions - Georgetown, Texas - Koch Skip to content "
            "Home Search Jobs Life at Koch Early Careers Recruiting Events Candidate Portal Join our Talent Community "
            "Employee Login Benefits Our Culture Students and recent graduates explore roles")
    assert _e(menu)["grad"] is None
    # ServiceNow (live audit): the same line twice, once with "or later" -> fits
    sn = ("Pursuing a Masters degree in Computer Science and graduating December 2027, or later. "
          "Requirements: Master's degree in Computer Science and graduating in December 2027.")
    assert _e(sn)["grad"] == "ok"


def test_elig_list_and_combine():
    assert elig.from_list("U.S. Citizenship is Required", ["Bachelor's"])["auth"] == "no"
    assert elig.from_list("Other", ["Bachelor's", "Master's"])["degree"] == "ok"
    assert elig.from_list("Other", ["Bachelor's"])["degree"] == "check"   # list degrees are only a hint
    jd = elig.check("Currently pursuing a Bachelor's or Master's degree. F-1 students using CPT are welcome.")
    lst = elig.from_list("Other", ["Bachelor's"])
    both = elig.with_list(jd, lst)
    assert both["auth"] == "cpt" and both["degree"] == "ok"           # the JD beats the list's hint
    assert elig.with_list(elig.check(None), lst)["degree"] == "check"  # no JD -> list hint
    assert elig.with_list(jd, elig.from_list("U.S. Citizenship is Required", None))["auth"] == "no"
    assert elig.hidden(elig.combine(jd, elig.check("US Citizenship is required.")))
    assert elig.check(None)["auth"] == "unknown"


def test_build_hides_ineligible_and_tags_the_rest(tmp_path):
    now = 2_000_000_000
    def bj(title, jd, url):
        return {"source": "Greenhouse", "company": "Acme", "title": title, "url": url, "locations": ["Boston, MA"],
                "terms": [], "posted": now - 3600, "field": None, "sponsorship": None,
                "jd_terms": tech.jd_terms(jd), "elig": elig.check(jd)}
    board = [bj("Software Engineer Intern", "US Citizenship is required.", "https://g/1"),
             bj("Data Science Intern", "Currently pursuing a Bachelor's degree in Statistics.", "https://g/2"),
             bj("ML Engineer Co-op", "Pursuing a BS or MS. F-1 students using CPT are welcome.", "https://g/3"),
             bj("AI Engineer Intern", "Must be authorized to work for any employer in the U.S.", "https://g/4")]
    old = [_row("Acme", "Old Intern", now - 60 * 86400, url="https://boards.greenhouse.io/acme/jobs/0")]
    meta = build.run(str(tmp_path / "s"), str(tmp_path / "o"), fetch=_fake_fetch(now, old, []), poll="yes",
                     poll_fn=lambda b: (list(board), {"Greenhouse": {"ok": True}}), now=now)
    jobs = {j["title"]: j for j in _matches(tmp_path / "o")}
    assert set(jobs) == {"ML Engineer Co-op", "AI Engineer Intern"}
    assert jobs["ML Engineer Co-op"]["elig"]["auth"] == "cpt" and jobs["ML Engineer Co-op"]["elig"]["degree"] == "ok"
    assert jobs["AI Engineer Intern"]["elig"]["auth"] == "ok"   # "any employer / no sponsorship": CPT/OPT is enough
    assert meta["ineligible_skipped"] == 2 and meta["check_count"] == 0


def test_jd_cache_skips_second_fetch(monkeypatch):
    calls = []

    def fake(url, body=None, **k):
        if body is None:
            calls.append(url)
            return {"jobPostingInfo": {"jobDescription": "Pursuing a BS or MS. Python, SQL, machine learning, PyTorch."}}
        if body["limit"] == 1:
            return {"facets": []}
        return {"jobPostings": [{"title": "Data Intern", "externalPath": "/a", "locationsText": "Austin, TX",
                                 "postedOn": "Posted Today"}], "total": 1}
    monkeypatch.setattr(ats, "get_json", fake)
    j1 = [j for j in ats.fetch_workday("t.wd1.myworkdayjobs.com|t|S", "T") if j][0]
    assert len(calls) == 1 and j1["elig"]["degree"] == "ok"
    ats.KNOWN = {j1["url"]: {"elig": j1["elig"], "jd_terms": j1["jd_terms"]}}
    j2 = [j for j in ats.fetch_workday("t.wd1.myworkdayjobs.com|t|S", "T") if j][0]
    assert len(calls) == 1 and j2["elig"] == j1["elig"]   # served from the cache
    ats.KNOWN = {}


def test_failed_board_keeps_last_jobs(tmp_path, monkeypatch):
    now = 2_000_000_000
    old = [_row("Acme", "Old Intern", now - 60 * 86400, url="https://boards.greenhouse.io/acme/jobs/0")]
    job = {"source": "Greenhouse", "company": "Acme", "title": "Data Science Intern", "url": "https://g/1",
           "locations": ["Boston, MA"], "terms": [], "posted": now - 3600, "field": None, "sponsorship": None,
           "jd_terms": None, "elig": None}
    state = {"fail": False}

    def fake_fetch_gh(token, company):
        if state["fail"]:
            raise ats.urllib.error.HTTPError("u", 521, "down", None, None)
        return [dict(job)]
    monkeypatch.setitem(ats.FETCHERS, "gh", fake_fetch_gh)
    for k in [k for k in ats.FETCHERS if k != "gh"]:
        monkeypatch.setitem(ats.FETCHERS, k, lambda t, c: [])
    st, out = str(tmp_path / "s"), str(tmp_path / "o")
    build.run(st, out, fetch=_fake_fetch(now, old, []), poll="yes", poll_fn=ats.poll, now=now)
    state["fail"] = True
    meta = build.run(st, out, fetch=_fake_fetch(now, old, []), poll="yes", poll_fn=ats.poll, now=now + 600)
    titles = [j["title"] for j in json.load(open(tmp_path / "o" / "jobs.json"))["jobs"]]
    assert "Data Science Intern" in titles and meta["sources"]["Greenhouse"]["errors"] == {"HTTP 521": 1}


# ---- Phase 7: JD for list-only jobs -------------------------------------------------------------------------
def test_norm_url_apply_pages_and_locale():
    assert store.norm_url("https://jobs.ashbyhq.com/acme/1234/application?embed=true") == "https://jobs.ashbyhq.com/acme/1234"
    assert store.norm_url("https://acme.wd1.myworkdayjobs.com/en-US/Ext/job/X_1") == \
        store.norm_url("https://acme.wd1.myworkdayjobs.com/Ext/job/X_1")


def test_jdfetch_adapters_and_json_ld():
    pages = {
        "apply.workable.com/api/v2/accounts/acme/jobs/AB12": json.dumps(
            {"title": "x", "description": "<p>" + "Build machine learning systems in Python and PyTorch. " * 5 + "</p>",
             "location": {"countryCode": "US"}, "published": "2026-11-13T10:00:00Z"}),
        "bamboohr.com/careers/71/detail": json.dumps({"result": {"jobOpening": {"description": "Data pipelines in SQL. " * 20}}}),
        "careers.example.com/job/9": '<html><script type="application/ld+json">' + json.dumps(
            {"@type": "JobPosting", "description": "<p>" + "US citizenship is required. Software engineering in Java. " * 5 + "</p>",
             "datePosted": "2026-11-12", "jobLocation": {"address": {"addressCountry": "US"}}}) + "</script></html>",
        "plain.example.com/j/1": "<html><body>" + "We build backend services in Go and Python for our platform. " * 30 + "</body></html>",
        "tiny.example.com/j/1": "<html><body>Apply now</body></html>",
    }

    def get(url, body=None):
        return next(v for k, v in pages.items() if k in url)
    w = jdfetch.fetch("https://apply.workable.com/acme/j/AB12/apply", get=get)
    assert w["via"] == "workable" and w["country"] == "US" and "machine learning" in w["text"]
    assert jdfetch.fetch("https://acme.bamboohr.com/careers/71", get=get)["via"] == "bamboohr"
    ld = jdfetch.fetch("https://careers.example.com/job/9", get=get)
    assert ld["via"] == "json-ld" and "citizenship" in ld["text"] and ld["posted"]
    assert jdfetch.fetch("https://plain.example.com/j/1", get=get)["via"] == "page"
    assert jdfetch.fetch("https://tiny.example.com/j/1", get=get) is None
    assert jdfetch.fetch("https://go.vansh.nyc/abc", get=get) is None
    assert jdfetch.fetch("https://careers.example.com/job/9") is None  # offline -> None, no crash

    def broken(url, body=None):
        import http.client
        raise http.client.IncompleteRead(b"")
    assert jdfetch.fetch("https://lifeattiktok.com/search/1", get=broken) is None  # real crash seen on TikTok


def test_every_list_only_job_goes_through_all_checks(tmp_path):
    """End to end: jobs that only the lists know get their JD fetched and pass the same US + tech + eligibility checks."""
    now = 2_000_000_000
    def row(company, title, url, locs=("Boston, MA",)):
        r = _row(company, title, now - 3600, url=url)
        r["locations"] = list(locs)
        return r
    rows = [
        row("A", "Research Intern", "https://a.example.com/1"),            # non-tech title, ML JD      -> shown (JD)
        row("B", "Software Engineer Intern", "https://b.example.com/1"),   # citizenship in JD          -> hidden
        row("C", "Data Science Intern", "https://c.example.com/1"),        # undergrad-only JD          -> hidden
        row("D", "Machine Learning Intern", "https://d.example.com/1"),    # no JD anywhere             -> shown, unknown
        row("E", "Finance Intern", "https://e.example.com/1"),             # non-tech title, finance JD -> hidden
        row("F", "AI Engineer Intern", "https://f.example.com/1"),         # JD says country GB         -> hidden
        row("G", "Data Engineer Intern", "https://g.example.com/1", ("Toronto, ON, Canada",)),  # non-US list -> dropped
        row("H", "SWE Intern", "https://h.example.com/1"),                 # CPT welcome, MS ok         -> shown, tags
    ]
    jds = {
        "a.example": {"text": "Train deep learning models with PyTorch, Python and SQL for machine learning research."},
        "b.example": {"text": "US Citizenship is required. Python, Java, software engineering."},
        "c.example": {"text": "Currently pursuing a Bachelor's degree in Statistics. Python, SQL, data science."},
        "e.example": {"text": "Excel, financial models, accounting."},
        "f.example": {"text": "Build LLM agents in Python.", "country": "GB"},
        "h.example": {"text": "Pursuing a BS or MS in CS. F-1 students using CPT are welcome. Python, backend."},
    }
    calls = []

    def fake_jd(url):
        calls.append(url)
        for k, v in jds.items():
            if k in url:
                return {"via": "test", "posted": None, "country": None, **v}
        return None
    st, out = str(tmp_path / "s"), str(tmp_path / "o")
    meta = build.run(st, out, fetch=_fake_fetch(now, rows, []), poll="no", jd_fetch=fake_jd, now=now)
    jobs = {j["company"]: j for j in _matches(tmp_path / "o")}
    assert set(jobs) == {"A", "D", "H"}, set(jobs)
    assert jobs["A"]["why"] == "JD" and jobs["A"]["field"] == "AI/ML"
    assert jobs["D"]["elig"]["auth"] == "unknown"
    assert jobs["H"]["elig"]["auth"] == "cpt" and jobs["H"]["elig"]["degree"] == "ok"
    assert meta["ineligible_skipped"] == 2 and meta["non_us_skipped"] == 1 and meta["not_tech_skipped"] == 1
    assert meta["jd"]["fetched"] == 6 and meta["jd"]["missed"] == 1
    assert "https://g.example.com/1" not in calls  # dropped as non-US before any fetch

    # Next run (30 min later): every JD comes from the cache; the miss is not retried yet.
    calls.clear()
    build.run(st, out, fetch=_fake_fetch(now, rows, []), poll="no", jd_fetch=fake_jd, now=now + 1800)
    assert calls == []
    assert set(j["company"] for j in _matches(tmp_path / "o")) == {"A", "D", "H"}


def test_poll_jd_results_are_cached_in_state(tmp_path, monkeypatch):
    now = 2_000_000_000
    old = [_row("Acme", "Old Intern", now - 60 * 86400, url="https://boards.greenhouse.io/acme/jobs/0")]
    job = {"source": "Greenhouse", "company": "Acme", "title": "Data Science Intern", "url": "https://g/1",
           "locations": ["Boston, MA"], "terms": [], "posted": now - 3600, "field": None, "sponsorship": None,
           "jd_terms": ["python"], "elig": elig.check("Pursuing a BS or MS.")}
    st = str(tmp_path / "s")
    build.run(st, str(tmp_path / "o"), fetch=_fake_fetch(now, old, []), poll="yes",
              poll_fn=lambda b, known=None: ([dict(job)], {"Greenhouse": {"ok": True}}), now=now)
    saved = store.load(st)["jd_cache"]["https://g/1"]
    assert saved["v"] == elig.RULES_VERSION and saved["elig"]["degree"] == "ok"


# ---- AI second reader (Groq) ------------------------------------------------------------------------------------
from radar import llm


def test_llm_verify_drops_made_up_quotes():
    ex = "Must be permanently authorized to work in the U.S. Pursuing a BS or MS in Computer Science."
    ans = {"citizenship": "not_required", "cpt": "rejected", "sponsorship": "no_sponsorship", "degree": "ms_ok",
           "grad": "misses",
           "quotes": {"cpt": "Must be permanently authorized to work in the U.S.",
                      "sponsorship": "We never sponsor visas.",          # not in the excerpt -> dropped
                      "degree": "pursuing a BS or MS in computer science",  # case/space differences are fine
                      "grad": ""}}                                       # no quote -> dropped
    lab, quo, unv = llm.verify(ans, ex)
    assert lab["cpt"] == "rejected" and lab["degree"] == "ms_ok"
    assert lab["sponsorship"] == "silent" and lab["grad"] == "not_stated"
    assert sorted(unv) == ["grad", "sponsorship"]
    bad = llm.verify({"citizenship": "maybe", "quotes": {}}, ex)[0]
    assert bad["citizenship"] == "not_required"  # invalid value -> neutral


def test_llm_ask_parses_and_handles_thinking_and_errors():
    ex = "Students currently on CPT or OPT do not meet the requirements for this program."
    def post(body, key):
        assert body["temperature"] == 0 and body["response_format"] == {"type": "json_object"}
        return {"choices": [{"message": {"content": '<think>hmm</think>{"r":[{"id":1,"citizenship":"not_required","cpt":"rejected",'
                                                    '"sponsorship":"silent","degree":"unclear","grad":"not_stated",'
                                                    '"q":{"cpt":"Students currently on CPT or OPT do not meet the requirements for this program."}}]}'}}]}
    r = llm.ask(ex, key="k", post=post)
    assert r["labels"]["cpt"] == "rejected" and r["unverified"] == []
    assert llm.ask(ex, key=None) is None or os.environ.get("GROQ_API_KEY")   # no key -> off
    def broken(body, key):
        raise llm.urllib.error.HTTPError("u", 400, "bad", None, None)
    assert llm.ask(ex, key="k", post=broken) is None


def test_merge_worse_verified_answer_wins():
    rules = elig.check("Pursuing a BS or MS in CS. Python.")
    ai = {"labels": {**elig.NEUTRAL, "cpt": "rejected", "degree": "ms_ok"},
          "quotes": {"cpt": "CPT students do not meet requirements", "degree": "Pursuing a BS or MS in CS."}}
    lab, quo, dis = llm.merge(rules, ai)
    assert lab["cpt"] == "rejected" and quo["cpt"].startswith("CPT") and dis == ["cpt"]  # readers disagreed; worse one wins
    assert elig.hidden(elig.from_labels(lab, quo))
    # The AI decides once it has read the JD (far fewer errors on the held-out set): a blocking answer only the
    # rules gave is kept as a disagreement -> the job shows as "needs a look" instead of being hidden.
    rules2 = elig.check("US Citizenship is required. Pursuing a BS or MS.")
    lab2, quo2, dis2 = llm.merge(rules2, {"labels": dict(elig.NEUTRAL, degree="ms_ok"), "quotes": {}})
    assert lab2["citizenship"] == "not_required" and dis2 == ["citizenship"] and "rules read" in quo2["citizenship"]
    e2 = {**elig.from_labels(lab2, quo2), "disagree": dis2}
    assert not elig.hidden(e2) and elig.needs_check(e2)


def test_pipeline_ai_catches_what_rules_miss(tmp_path):
    """Sanofi-style wording the rules don't know: the AI's verified quote hides the job; a made-up quote does not."""
    now = 2_000_000_000
    def bj(company, title, jd, url):
        return {"source": "Greenhouse", "company": company, "title": title, "url": url, "locations": ["Boston, MA"],
                "terms": [], "posted": now - 3600, "field": None, "sponsorship": None,
                "jd_terms": tech.jd_terms(jd), "elig": elig.check(jd), "excerpt": elig.excerpt(jd)}
    odd = "Pursuing a BS or MS in CS. Those holding student work permits tied to their studies cannot be placed in this program."
    board = [bj("A", "Software Engineer Intern", odd, "https://g/a"),
             bj("B", "Data Engineer Intern", "Pursuing a BS or MS in CS. Python and SQL.", "https://g/b")]
    def fake_ai(excerpt):
        if "cannot be placed" in excerpt:
            return {"labels": dict(elig.NEUTRAL, cpt="rejected", degree="ms_ok"),
                    "quotes": {"cpt": "Those holding student work permits tied to their studies cannot be placed in this program."},
                    "unverified": [], "model": "fake"}
        # hallucination already removed by verify(): only neutral answers survive
        return {"labels": dict(elig.NEUTRAL, degree="ms_ok"), "quotes": {}, "unverified": ["citizenship"], "model": "fake"}
    old = [_row("Z", "Old Intern", now - 60 * 86400, url="https://boards.greenhouse.io/z/jobs/0")]
    st = str(tmp_path / "s")
    meta = build.run(st, str(tmp_path / "o"), fetch=_fake_fetch(now, old, []), poll="yes",
                     poll_fn=lambda b: (list(board), {"Greenhouse": {"ok": True}}), now=now, ai=fake_ai)
    jobs = {j["company"]: j for j in _matches(tmp_path / "o")}
    assert set(jobs) == {"B"} and jobs["B"]["elig"]["ai"] == "read"
    assert meta["ai"]["answered"] == 2 and meta["ai"]["unverified"] == 1
    # cached: the next run asks nobody
    calls = []
    build.run(st, str(tmp_path / "o"), fetch=_fake_fetch(now, old, []), poll="no", now=now + 1800,
              ai=lambda e: calls.append(e))
    assert calls == []


def test_gold_dev_set_no_regressions():
    """Hand-labeled dev set (170 real JD excerpts, labeled by a reader who never saw the rules).
    The rules were tuned on it, so this guards against regressions; the honest number is the test set."""
    import subprocess, sys
    items = json.load(open(os.path.join(HERE, "gold", "dev.json")))
    fs = fh = 0
    for it in items:
        lab = elig.labels(it["excerpt"])[0]
        hid = elig.hidden(elig.from_labels(lab, {}))
        fs += it["verdict"] == "not_eligible" and not hid
        fh += it["verdict"] != "not_eligible" and hid
    assert fh == 0, f"{fh} eligible jobs would be hidden"
    assert fs <= 1, f"{fs} not-eligible jobs would be shown"



# ---- token management --------------------------------------------------------------------------------------------
def test_trim_keeps_important_sentences_first(monkeypatch):
    monkeypatch.setattr(llm, "PROFILE", "v2")
    ex = ("We love teamwork and great snacks. " * 30 + "US citizenship is required. Pursuing a BS or MS in CS. "
          "Graduating between Dec 2027 and Jun 2028.")
    t = llm.trim(ex, limit=200)
    assert "US citizenship is required." in t and "Pursuing a BS or MS in CS." in t and len(t) <= 200
    assert llm.key(ex) == llm.key(ex + " ")  and llm.key(ex) != llm.key("Pursuing a BS only.")


def test_ask_batch_one_request_for_many_and_budget(monkeypatch):
    monkeypatch.setattr(llm, "PROFILE", "v2")
    calls = []
    def post(body, key):
        calls.append(body)
        assert body["max_tokens"] == llm.OUT_BASE + llm.OUT_PER_ITEM * 3 and body["reasoning_effort"] == "low"
        assert body["messages"][1]["content"].count("[id ") == 3
        rows = [{"id": "a", "citizenship": "required", "cpt": "silent", "sponsorship": "silent", "degree": "unclear",
                 "grad": "not_stated", "q": {"citizenship": "US citizenship is required."}},
                {"id": "b", "degree": "ms_ok", "q": {"degree": "Pursuing a BS or MS."}},
                {"id": "zzz", "degree": "ug_only"}]  # unknown id is ignored; "c" missing -> not answered
        return ({"choices": [{"message": {"content": json.dumps({"r": rows})}}],
                 "usage": {"prompt_tokens": 900, "completion_tokens": 120}},
                {"x-ratelimit-remaining-tokens": "7000", "x-ratelimit-reset-tokens": "4.5s"})
    b = llm.Budget(run_tokens=5000, run_requests=5)
    got = llm.ask_batch([("a", "US citizenship is required."), ("b", "Pursuing a BS or MS."), ("c", "Python.")],
                        api_key="k", model="openai/gpt-oss-120b", budget=b, post=post)
    assert len(calls) == 1 and set(got) == {"a", "b"}
    assert got["a"]["labels"]["citizenship"] == "required" and got["b"]["labels"]["degree"] == "ms_ok"
    assert b.report()["prompt_tokens"] == 900 and b.remaining_tokens == 7000 and abs(b.reset_tokens - 4.5) < 1e-9
    assert not b.spent()
    b.prompt = 5000
    assert b.spent()


def test_budget_waits_for_the_minute_window(monkeypatch):
    slept = []
    monkeypatch.setattr(llm.time, "sleep", lambda s: slept.append(s))
    b = llm.Budget()
    b.after({}, {"x-ratelimit-remaining-tokens": "300", "x-ratelimit-reset-tokens": "12.2s"})
    b.before(need=1500)
    assert slept and 12 < slept[0] < 13.5 and b.waited > 12
    assert llm._seconds("1m2.5s") == 62.5 and llm._seconds("150ms") == 0.15


def test_pipeline_dedupes_skips_and_defers(tmp_path, monkeypatch):
    """Same excerpt on 3 jobs -> one AI answer; no eligibility words -> no call; over budget -> pending."""
    now = 2_000_000_000
    def bj(company, title, jd, url):
        return {"source": "Greenhouse", "company": company, "title": title, "url": url, "locations": ["Boston, MA"],
                "terms": [], "posted": now - 3600, "field": None, "sponsorship": None,
                "jd_terms": tech.jd_terms(jd), "elig": elig.check(jd), "excerpt": elig.excerpt(jd)}
    same = "Pursuing a BS or MS in Computer Science. Must be authorized to work in the US."
    board = [bj("A", "Software Engineer Intern", same, "https://g/1"),
             bj("A", "Data Engineer Intern", same, "https://g/2"),
             bj("A", "ML Engineer Intern", same, "https://g/3"),
             bj("B", "AI Engineer Intern", "We build robots with Python and C++ in a fun team.", "https://g/4")]
    asked = []
    def fake_ai(ex):
        asked.append(ex)
        return {"labels": dict(elig.NEUTRAL, degree="ms_ok"), "quotes": {"degree": "Pursuing a BS or MS in Computer Science."},
                "unverified": [], "model": "fake"}
    old = [_row("Z", "Old Intern", now - 60 * 86400, url="https://boards.greenhouse.io/z/jobs/0")]
    meta = build.run(str(tmp_path / "s"), str(tmp_path / "o"), fetch=_fake_fetch(now, old, []), poll="yes",
                     poll_fn=lambda b: (list(board), {"Greenhouse": {"ok": True}}), now=now, ai=fake_ai)
    assert len(asked) == 1                      # three jobs, one excerpt, one answer
    assert meta["ai"]["no_signal"] == 1         # "robots with Python and C++": no eligibility words, no call
    jobs = json.load(open(tmp_path / "o" / "jobs.json"))["jobs"]
    assert sum(j["elig"]["ai"] == "read" for j in jobs) >= 3

    # budget of 0 requests: everything new waits for the next run
    monkeypatch.setattr(build, "MAX_AI_PER_RUN", 0)
    board2 = [bj("C", "Software Engineer Intern", "Pursuing a Bachelor's or Master's degree. Visa sponsorship is not available.", "https://g/9")]
    meta2 = build.run(str(tmp_path / "s2"), str(tmp_path / "o2"), fetch=_fake_fetch(now, old, []), poll="yes",
                      poll_fn=lambda b: (list(board2), {"Greenhouse": {"ok": True}}), now=now, ai=fake_ai)
    assert meta2["ai"]["pending"] == 1
    j9 = json.load(open(tmp_path / "o2" / "jobs.json"))["jobs"][0]
    assert j9["elig"]["ai"] == "pending"


def test_strict_shows_only_jobs_that_pass_every_check(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "STRICT", True)
    now = 2_000_000_000
    def bj(company, jd, url):
        return {"source": "Greenhouse", "company": company, "title": "Software Engineer Intern", "url": url,
                "locations": ["Boston, MA"], "terms": [], "posted": now - 3600, "field": None, "sponsorship": None,
                "jd_terms": tech.jd_terms(jd) if jd else None, "elig": elig.check(jd) if jd else None,
                "excerpt": elig.excerpt(jd) if jd else None}
    board = [bj("Clean", "Pursuing a BS or MS in CS. Python.", "https://g/1"),
             bj("NoSponsor", "Pursuing a BS or MS. We are unable to sponsor visas.", "https://g/2"),
             bj("Citizen", "US citizenship is required.", "https://g/3"),
             bj("NoJD", None, "https://g/4"),
             bj("Silent", "Python, SQL and a love of building things.", "https://g/5")]  # nothing stated -> passes
    old = [_row("Z", "Old Intern", now - 60 * 86400, url="https://boards.greenhouse.io/z/jobs/0")]
    meta = build.run(str(tmp_path / "s"), str(tmp_path / "o"), fetch=_fake_fetch(now, old, []), poll="yes",
                     poll_fn=lambda b: (list(board), {"Greenhouse": {"ok": True}}), now=now)
    shown = {j["company"] for j in _matches(tmp_path / "o")}
    assert shown == {"Clean", "Silent", "NoSponsor"}   # no sponsorship is fine with CPT/OPT (Dheepak, 2026-11-14)
    assert meta["ineligible_skipped"] == 1 and meta["review_skipped"] == 0 and meta["unverified_skipped"] == 1


def test_v1_profile_is_the_measured_setup_and_stops_at_daily_limit(monkeypatch):
    monkeypatch.setattr(llm, "PROFILE", "v1")
    body = llm._body([("x", "Pursuing a BS or MS. " * 200)], "openai/gpt-oss-120b")
    assert body["messages"][0]["content"] == llm.SYSTEM_V1 and "max_tokens" not in body and "reasoning_effort" not in body
    assert body["messages"][1]["content"].endswith("Pursuing a BS or MS. ")  # full excerpt, not trimmed
    import io
    def daily(body, key):
        raise llm.urllib.error.HTTPError("u", 429, "limit", {}, io.BytesIO(b'{"error":{"message":"... tokens per day (TPD) ..."}}'))
    b = llm.Budget()
    assert llm.ask_batch([("x", "US citizenship is required.")], api_key="k", budget=b, post=daily) == {}
    assert b.daily_limit_hit and b.spent()


def test_all_roles_view_keeps_every_us_role_with_a_reason(tmp_path):
    now = 2_000_000_000
    rows = [_row("A", "Software Engineer Intern", now - 3600),
            _row("B", "Finance Intern", now - 3600, url="https://x/b")]
    build.run(str(tmp_path / "s"), str(tmp_path / "o"), fetch=_fake_fetch(now, rows, []), poll="no", now=now)
    jobs = {j["company"]: j for j in json.load(open(tmp_path / "o" / "jobs.json"))["jobs"]}
    assert set(jobs) == {"A", "B"}
    assert jobs["B"]["match"] is False and "AI/ML, Data or Software" in jobs["B"]["why_not"]


@pytest.fixture(autouse=True)
def no_agent_overrides(monkeypatch):
    monkeypatch.setattr(build, "OVERRIDES", "/nonexistent/overrides.json")


def test_review_agent_overrides_are_final(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "STRICT", True)
    now = 2_000_000_000
    def bj(company, jd, url, title="Software Engineer Intern"):
        return {"source": "Greenhouse", "company": company, "title": title, "url": url,
                "locations": ["Boston, MA"], "terms": [], "posted": now - 3600, "field": None, "sponsorship": None,
                "jd_terms": tech.jd_terms(jd), "elig": elig.check(jd), "excerpt": elig.excerpt(jd)}
    neutral = dict(elig.NEUTRAL)
    board = [bj("Missed", "Pursuing a BS or MS in CS. Python.", "https://g/1"),       # rules: match
             bj("Hidden", "US citizenship is required.", "https://g/2"),               # rules: fails
             bj("NotTech", "Pursuing a BS or MS. Python.", "https://g/3", title="Marketing Intern"),
             bj("Untouched", "Pursuing a BS or MS in CS.", "https://g/4")]
    ov = {"https://g/1": {"us": True, "tech": "Software", "labels": {**neutral, "citizenship": "required"},
                          "quotes": {"citizenship": "Must hold an active Secret clearance."}},
          "https://g/2": {"us": True, "tech": "Software", "labels": neutral, "quotes": {}},
          "https://g/3": {"us": True, "tech": "AI/ML", "labels": {**neutral, "degree": "ms_ok"}, "quotes": {}}}
    old = [_row("Z", "Old Intern", now - 60 * 86400, url="https://boards.greenhouse.io/z/jobs/0")]
    build.run(str(tmp_path / "s"), str(tmp_path / "o"), fetch=_fake_fetch(now, old, []), poll="yes",
              poll_fn=lambda b: (list(board), {"Greenhouse": {"ok": True}}), now=now, overrides=ov)
    jobs = {j["company"]: j for j in json.load(open(tmp_path / "o" / "jobs.json"))["jobs"]}
    assert jobs["Missed"]["match"] is False and "citizenship" in jobs["Missed"]["why_not"]
    assert jobs["Hidden"]["match"] is True and jobs["Hidden"]["elig"]["ai"] == "agent"
    assert jobs["NotTech"]["match"] is True and jobs["NotTech"]["field"] == "AI/ML" and jobs["NotTech"]["why"] == "agent"
    assert jobs["Untouched"]["match"] is True and jobs["Untouched"]["elig"]["ai"] != "agent"


def test_agent_audit_checks_quotes_word_for_word():
    from scripts import agent_audit as A
    text = "We hire interns.  Applicants must be U.S. citizens. Python required."
    a = {"us": True, "tech": "Software", "citizenship": "required", "cpt": "silent", "sponsorship": "silent",
         "degree": "unclear", "grad": "not_stated", "confidence": 97,
         "quotes": {"citizenship": "Applicants must be U.S. citizens."}}
    ok = A.check_answer(a, text)
    assert ok["confidence"] == 97 and A.agent_verdict(ok) == (False, "fails: citizenship")
    made_up = A.check_answer({**a, "quotes": {"citizenship": "Only US citizens may apply."}}, text)
    assert made_up["confidence"] < A.MIN_CONF and made_up["unverified"] == ["citizenship"]


# ---- review contract: cloud <-> local agent <-> Dheepak (radar/review.py) -----------------------------------
from radar import review  # noqa: E402

NOW = 2_000_000_000


def _bj(company, jd, url, title="Software Engineer Intern"):
    return {"source": "Greenhouse", "company": company, "title": title, "url": url,
            "locations": ["Boston, MA"], "terms": [], "posted": NOW - 3600, "field": None, "sponsorship": None,
            "jd_terms": tech.jd_terms(jd), "elig": elig.check(jd), "excerpt": elig.excerpt(jd)}


def _run_board(tmp_path, board, **kw):
    old = [_row("Z", "Old Intern", NOW - 60 * 86400, url="https://boards.greenhouse.io/z/jobs/0")]
    build.run(str(tmp_path / "s"), str(tmp_path / "o"), fetch=_fake_fetch(NOW, old, []), poll="yes",
              poll_fn=lambda b: (list(board), {"Greenhouse": {"ok": True}}), now=NOW, **kw)
    jobs = {j["company"]: j for j in json.load(open(tmp_path / "o" / "jobs.json"))["jobs"]}
    queue = json.load(open(tmp_path / "o" / "review-queue.json"))
    return jobs, queue


def test_override_tied_to_jd_hash_stale_one_is_not_applied_and_goes_first(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "STRICT", True)
    jd = "Pursuing a BS or MS in CS. Python."
    board = [_bj("Fresh", jd, "https://g/1"), _bj("Stale", jd, "https://g/2")]
    neutral = {**elig.NEUTRAL, "citizenship": "required"}
    ov = {"https://g/1": {"jd_hash": review.jd_hash(elig.excerpt(jd)), "us": True, "tech": "Software",
                          "labels": neutral, "quotes": {"citizenship": "x"}, "now": "fails: citizenship"},
          "https://g/2": {"jd_hash": "0000", "us": True, "tech": "Software", "labels": neutral,
                          "quotes": {"citizenship": "x"}, "now": "fails: citizenship"}}
    jobs, queue = _run_board(tmp_path, board, overrides=ov, decisions={})
    assert jobs["Fresh"]["match"] is False and jobs["Fresh"]["by"] == "agent"
    assert jobs["Fresh"]["base"] == {"match": True, "why_not": None}        # what the rules said, for the agent
    assert jobs["Stale"]["match"] is True and jobs["Stale"]["by"] is None   # description changed: not applied
    q = {x["company"]: x for x in queue["jobs"]}
    assert q["Stale"]["p"] == review.P_UNSURE and "changed" in q["Stale"]["why"]
    assert queue["jobs"][0]["company"] == "Stale"                           # most important first


def test_your_decision_is_final_and_leaves_the_queue(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "STRICT", True)
    board = [_bj("Hidden", "US citizenship is required.", "https://g/1"),
             _bj("Shown", "Pursuing a BS or MS in CS.", "https://g/2"),
             _bj("Other", "Pursuing a BS or MS in CS.", "https://g/3")]
    ov = {"https://g/2": {"us": True, "tech": "Software", "labels": elig.NEUTRAL, "quotes": {}}}
    dec = {"https://g/1": {"show": True, "note": "CPT ok", "t": NOW}, "https://g/2": {"show": False, "note": "hw"}}
    jobs, queue = _run_board(tmp_path, board, overrides=ov, decisions=dec)
    assert jobs["Hidden"]["match"] is True and jobs["Hidden"]["by"] == "you"
    assert jobs["Shown"]["match"] is False and jobs["Shown"]["why_not"] == "hidden by you: hw"   # beats the agent
    assert {x["company"] for x in queue["jobs"]} == {"Other"}


def test_agent_hidden_non_us_job_stays_in_the_queue(tmp_path):
    board = [_bj("Abroad", "Pursuing a BS or MS in CS.", "https://g/1")]
    ov = {"https://g/1": {"us": False, "tech": "Software", "labels": elig.NEUTRAL, "quotes": {}}}
    jobs, queue = _run_board(tmp_path, board, overrides=ov, decisions={})
    assert "Abroad" not in jobs                                              # not on the page
    (q,) = queue["jobs"]
    assert q["company"] == "Abroad" and q["base_match"] is True              # but its correction keeps its anchor


def test_queue_priorities_and_agent_heartbeat(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "STRICT", True)
    board = [_bj("Match", "Pursuing a BS or MS in CS.", "https://g/1"),
             _bj("Review", "Bachelor's students preferred. Python.", "https://g/2"),
             _bj("Mkt", "Pursuing a BS or MS.", "https://g/3", title="Marketing Intern")]
    status = {"t": NOW - 3600, "reviewed": {"https://g/1": review.jd_hash(elig.excerpt("Pursuing a BS or MS in CS."))}}
    jobs, queue = _run_board(tmp_path, board, overrides={}, decisions={}, agent_status=status)
    p = {x["company"]: x["p"] for x in queue["jobs"]}
    assert p["Match"] == review.P_MATCH and p["Mkt"] == review.P_NOT_TECH
    assert jobs["Match"]["checked"] is True and jobs["Review"]["checked"] is False
    meta = json.load(open(tmp_path / "o" / "jobs.json"))["meta"]["agent"]
    assert meta["last_run"] == NOW - 3600 and meta["checked"] == 1


def _q(key, base_match, h="h1", **kw):
    return {"key": key, "url": key, "company": "C", "title": "T", "jd_hash": h, "base_match": base_match,
            "base_why_not": None if base_match else "needs review: degree", "match": base_match, "by": None, **kw}


def _rv(agent_match, conf, h="h1"):
    a = {"us": True, "tech": "Software", **elig.NEUTRAL, "quotes": {}, "confidence": conf}
    from scripts import agent_audit as A
    return {"t": NOW, "jd": True, "jd_hash": h, "agent_match": agent_match, "v": A.AGENT_VERSION,
            "agent_reason": None if agent_match else "fails: citizenship", "answer": a, "note": ""}


def test_agent_corrections_are_a_pure_function_of_queue_and_reviews():
    from scripts import agent_audit as A
    queue = [_q("a", False), _q("b", False), _q("c", True), _q("d", False, h="new"), _q("e", False)]
    reviews = {"a": _rv(True, 95), "b": _rv(True, 60), "c": _rv(True, 99), "d": _rv(True, 99, h="old")}
    ov, unsure = A.corrections(queue, reviews)
    assert set(ov) == {"a"} and ov["a"]["jd_hash"] == "h1" and ov["a"]["now"] == "match"
    assert [u["key"] for u in unsure] == ["b"]
    assert A.corrections(queue, reviews) == (ov, unsure)    # same input -> same file -> no empty commits
    # a crash after reading but before pushing loses nothing: the next run derives the same corrections
    assert A.needs_read(queue[0], reviews["a"], NOW) is False
    assert A.needs_read(queue[3], reviews["d"], NOW) is True        # description changed: read again
    assert A.needs_read(queue[4], None, NOW) is True
    assert A.needs_read(queue[4], {"t": NOW - 100, "jd": False, "jd_hash": "h1"}, NOW) is False   # no JD: retry later
    assert A.needs_read(queue[4], {"t": NOW - 7 * 3600, "jd": False, "jd_hash": "h1"}, NOW) is True
    assert A.needs_read(queue[4], {"t": NOW, "jd": False, "jd_hash": None}, NOW) is True   # build found a JD


def test_agent_live_state_only_alarms_when_the_build_had_this_file():
    from scripts import agent_audit as A
    ov = {"a": {"now": "match"}, "b": {"now": "match"}}
    queue = [{**_q("a", False), "by": "agent", "match": True}, _q("b", False)]
    assert A.live_state(ov, queue, review.overrides_sha(ov)) == {"a": "reflected", "b": "NOT live"}
    # the build that made this queue started before the push: not an alarm
    assert A.live_state(ov, queue, "older")["b"] == "waiting for the next build"


def test_agent_retries_unreadable_postings_with_backoff_then_stops():
    from scripts import agent_audit as A
    q = _q("a", False)
    h = A.NO_JD_RETRY
    rv = {"jd": False, "jd_hash": "h1"}
    assert A.needs_read(q, {**rv, "t": NOW - h + 1, "tries": 1}, NOW) is False
    assert A.needs_read(q, {**rv, "t": NOW - h, "tries": 1}, NOW) is True
    assert A.needs_read(q, {**rv, "t": NOW - h, "tries": 2}, NOW) is False      # waits 2x longer
    assert A.needs_read(q, {**rv, "t": NOW - 99 * h, "tries": A.NO_JD_MAX_TRIES}, NOW) is False
    # blocked for good, until the description changes: then it is read again
    assert A.needs_read({**q, "jd_hash": "h2"}, {**rv, "t": NOW, "tries": A.NO_JD_MAX_TRIES}, NOW) is True


def test_page_says_when_claude_code_tried_but_could_not_read(tmp_path):
    board = [_bj("Blocked", "Pursuing a BS or MS in CS.", "https://g/1"), _bj("Read", "Pursuing a BS or MS in CS.", "https://g/2")]
    h = review.jd_hash(elig.excerpt("Pursuing a BS or MS in CS."))
    status = {"t": NOW, "reviewed": {"https://g/2": h}, "tried": {"https://g/1": {"t": NOW, "why": "blocked", "tries": 1}}}
    jobs, _ = _run_board(tmp_path, board, overrides={}, decisions={}, agent_status=status)
    assert jobs["Blocked"]["cc_tried"]["why"] == "blocked" and jobs["Blocked"]["checked"] is False
    assert jobs["Read"]["cc_tried"] is None and jobs["Read"]["checked"] is True


def test_agent_survives_malformed_confidence():
    from scripts import agent_audit as A
    text = "Applicants must be U.S. citizens."
    base = {"us": True, "tech": "Software", "citizenship": "required", "cpt": "silent", "sponsorship": "silent",
            "degree": "unclear", "grad": "not_stated", "quotes": {"citizenship": text}}
    assert A.check_answer(base, text)["confidence"] == 0                       # missing
    assert A.check_answer({**base, "confidence": None}, text)["confidence"] == 0
    assert A.check_answer({**base, "confidence": "90", "degree": "bogus"}, text)["confidence"] == 50
    assert A.check_answer({**base, "confidence": 140, "quotes": "x"}, text)["confidence"] <= 100
    # a stored null confidence never crashes the corrections
    rv = _rv(True, None)
    assert A.corrections([_q("a", False)], {"a": rv})[1][0]["confidence"] == 0


def test_agent_verdicts_feed_the_page_honestly():
    from scripts import agent_audit as A
    assert A.verdict(_q("a", False), _rv(False, 40)) == "agree"
    assert A.verdict(_q("a", False), _rv(True, 95)) == "correction"
    assert A.verdict(_q("a", False), _rv(True, 60)) == "unsure"
    assert A.verdict(_q("a", False, h="new"), _rv(True, 95)) is None              # read an older description
    assert review.cc_state(None, {"h": "h1", "verdict": "unsure"}, None, "h1") == {"state": "unsure"}
    assert review.cc_state(None, {"h": "h1", "verdict": "correction"}, None, "h1") == {"state": "pending"}
    assert review.cc_state("agent", None, None, "h1") == {"state": "corrected"}
    assert review.cc_state(None, {"h": "old", "verdict": "agree"}, {"t": 1, "why": "blocked"}, "h1")["state"] == "tried"


def test_unsure_ids_are_stable():
    from scripts import agent_audit as A
    q1, q2 = _q("acme|ml intern", False), _q("beta|data intern", False)
    reviews = {q1["key"]: _rv(True, 60), q2["key"]: _rv(True, 60)}
    ids1 = {u["key"]: u["id"] for u in A.corrections([q1, q2], reviews)[1]}
    ids2 = {u["key"]: u["id"] for u in A.corrections([q2], reviews)[1]}   # list changed under the user
    assert ids2[q2["key"]] == ids1[q2["key"]] and len(set(ids1.values())) == 2


def test_jobs_keep_their_corrections_and_decisions_when_the_url_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "STRICT", True)
    board = [_bj("Acme", "US citizenship is required.", "https://g/new-url")]
    key = store.job_key("Acme", "Software Engineer Intern")
    ov = {key: {"us": True, "tech": "Software", "labels": elig.NEUTRAL, "quotes": {}}}
    jobs, queue = _run_board(tmp_path, board, overrides=ov, decisions={})
    assert jobs["Acme"]["match"] is True and jobs["Acme"]["key"] == key and queue["jobs"][0]["key"] == key


def test_your_show_beats_an_agent_not_us_hide(tmp_path):
    board = [_bj("Abroad", "Pursuing a BS or MS in CS.", "https://g/1")]
    ov = {"https://g/1": {"us": False, "tech": "Software", "labels": elig.NEUTRAL, "quotes": {}}}
    jobs, _ = _run_board(tmp_path, board, overrides=ov, decisions={"https://g/1": {"show": True}})
    assert jobs["Abroad"]["match"] is True and jobs["Abroad"]["by"] == "you"


def test_non_web_links_are_never_published(tmp_path):
    board = [_bj("Evil", "Pursuing a BS or MS in CS.", "javascript:alert(1)"), _bj("Ok", "Pursuing a BS or MS in CS.", "https://g/2")]
    jobs, queue = _run_board(tmp_path, board, overrides={}, decisions={})
    assert set(jobs) == {"Ok"} and {q["company"] for q in queue["jobs"]} == {"Ok"}


def test_corrections_live_counts_only_rows_the_agent_changed(tmp_path):
    board = [_bj("A", "Pursuing a BS or MS in CS.", "https://g/1"), _bj("B", "Pursuing a BS or MS in CS.", "https://g/2")]
    ov = {"https://g/1": {"us": True, "tech": "Software", "labels": elig.NEUTRAL, "quotes": {}},
          "https://g/2": {"us": True, "tech": "Software", "labels": elig.NEUTRAL, "quotes": {}}}
    _run_board(tmp_path, board, overrides=ov, decisions={"https://g/2": {"show": False}})
    meta = json.load(open(tmp_path / "o" / "jobs.json"))["meta"]["agent"]
    assert meta["applied"] == 1        # B is decided by you, not counted as an agent correction


def test_push_file_commits_onto_the_newest_main_from_a_private_worktree(tmp_path, monkeypatch):
    import subprocess
    from scripts import agent_audit as A
    def git(*a, cwd):
        subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True,
                       env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                            "GIT_COMMITTER_EMAIL": "t@t"})
    origin, work, other = tmp_path / "origin.git", tmp_path / "work", tmp_path / "other"
    git("init", "-q", "--bare", "-b", "main", str(origin), cwd=tmp_path)
    git("clone", "-q", str(origin), str(work), cwd=tmp_path)
    (work / "README").write_text("x")
    git("add", "README", cwd=work); git("commit", "-qm", "init", cwd=work); git("push", "-q", "origin", "HEAD:main", cwd=work)
    (work / "dirty.txt").write_text("my uncommitted work")             # the developer's checkout
    git("clone", "-q", str(origin), str(other), cwd=tmp_path)           # someone else pushes meanwhile
    (other / "b.txt").write_text("b"); git("add", "b.txt", cwd=other); git("commit", "-qm", "b", cwd=other)
    git("push", "-q", "origin", "HEAD:main", cwd=other)
    real_root = A.ROOT
    real_git = A._git
    def guarded(*a, cwd=None, stdin=None):   # this test must never run git in the real repository
        assert (cwd or A.ROOT) != real_root and not str(cwd or A.ROOT).startswith(real_root + "/"), "real repo touched"
        return real_git(*a, cwd=cwd, stdin=stdin)
    monkeypatch.setattr(A, "_git", guarded)
    monkeypatch.setattr(A, "ROOT", str(work))
    monkeypatch.setattr(A, "DIR", str(tmp_path / "agentdir"))
    monkeypatch.setattr(A, "WT", str(tmp_path / "agentdir" / "wt"))
    monkeypatch.setattr(A, "WT_LOCK", str(tmp_path / "agentdir" / "wt.lock"))
    for k in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(k, "t")
    for k in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(k, "t@t")
    assert A.push_file("agent/overrides.json", "{}\n", "agent: test") == "pushed"
    assert A.push_file("agent/overrides.json", "{}\n", "agent: test") == "no change"
    log = subprocess.run(["git", "log", "--format=%s", "main"], cwd=origin, capture_output=True, text=True).stdout.split()
    assert log[:2] == ["agent:", "test"] and "b" in log                  # on top of the other push
    assert (work / "dirty.txt").read_text() == "my uncommitted work"      # working checkout untouched


def test_review_agent_uses_claude_code_login_never_an_api_key(monkeypatch):
    from scripts import agent_audit as A
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-pass")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "x")
    env = A.claude_env()
    assert "ANTHROPIC_API_KEY" not in env and "ANTHROPIC_AUTH_TOKEN" not in env and "PATH" in env


# ---- KBR / Trinzic R2130067 (2026-11-15): US residency + federal credential, and a list date that was too new ------
def _kbr():
    info = fixture("workday_kbr_r2130067.json")["jobPostingInfo"]
    return info, jdfetch._text(info["jobDescription"])


@pytest.fixture
def in_us_under_a_year(monkeypatch):
    monkeypatch.setattr(elig, "years_in_us", lambda now=None: 0.87)   # Dheepak in Nov 2026 (in the US since 2026-01)


def test_kbr_residency_blocks_with_quote(in_us_under_a_year):
    _, jd = _kbr()
    e = elig.check(jd)
    assert e["auth"] == "no" and elig.hidden(e)
    assert e["labels"]["citizenship"] == "required"
    assert "three years of continuous residency in the U.S." in e["quotes"]["citizenship"]
    assert e["residency"]["years"] == 3 and e["residency"]["block"] is True
    assert e["notes"][0].startswith("US residency 3 yrs: you have <1")
    # the excerpt (what the AI reader and the gold set read) now carries the residency + credential lines
    ex = elig.excerpt(jd)
    assert "continuous residency in the U.S." in ex and "national agency check" in ex


def test_kbr_federal_credential_tag(in_us_under_a_year):
    _, jd = _kbr()
    tags = {t["tag"]: t for t in elig.check(jd)["tags"]}
    assert "Federal credential: check" in tags and "Government Security credential" in tags["Federal credential: check"]["quote"]


@pytest.mark.parametrize("line", [
    "Selected candidates must be able to obtain a PIV card (HSPD-12) to access the facility.",
    "This position requires a public trust suitability determination and a national agency check with inquiries (NACI).",
])
def test_federal_credential_alone_is_a_tag_not_a_block(line, in_us_under_a_year):
    e = elig.check("Pursuing a BS or MS in Computer Science. " + line)
    assert e["auth"] == "ok" and not elig.hidden(e)
    assert [t["tag"] for t in e["tags"]] == ["Federal credential: check"]


@pytest.mark.parametrize("line", [
    "Candidates must be authorized to work in the US.",
    "A background check is required for all hires.",
    "You will work with physicians in our internal medicine residency program.",
    "Applicants must have two years of residency in Ireland.",
    "Must reside in the United States during the internship.",
])
def test_residency_negatives_do_not_block(line, in_us_under_a_year):
    e = elig.check("Pursuing a master's degree in Computer Science. " + line)
    assert e["auth"] == "ok" and not elig.hidden(e), e
    assert "residency" not in e or e["residency"] is None


@pytest.mark.parametrize("line,years", [
    ("Must have resided in the United States for at least 5 years.", 5),
    ("Applicants must have lived in the U.S. for the past two (2) years.", 2),
    ("U.S. residency of at least 1 year is required for the credential.", 1),
    ("Candidates must have 3+ years of U.S. residency.", 3),
])
def test_residency_variants_block(line, years, in_us_under_a_year):
    e = elig.check("Pursuing a master's degree. " + line)
    assert e["auth"] == "no" and e["residency"]["years"] == years


def test_residency_needs_more_years_than_you_have(monkeypatch):
    monkeypatch.setattr(elig, "years_in_us", lambda now=None: 1.1)   # from 2027-02 on, "1 year" is met
    e = elig.check("Pursuing a master's degree. U.S. residency of at least 1 year is required.")
    assert e["auth"] == "ok" and e["residency"]["block"] is False


def test_summer_only_term_tag_is_off_by_default(monkeypatch, in_us_under_a_year):
    _, jd = _kbr()
    assert all(t["tag"] != "Term: summer" for t in elig.check(jd)["tags"])
    monkeypatch.setattr(elig, "TERM_TAG", True)
    e = elig.check(jd)
    assert "Term: summer" in [t["tag"] for t in e["tags"]] and e["auth"] == "no"   # tag only, never the reason
    co = elig.check("Pursuing an MS. Summer or Fall 2027 co-op, Python.")
    assert all(t["tag"] != "Term: summer" for t in co["tags"]) and not elig.hidden(co)
    assert not elig.hidden(elig.check("Pursuing an MS. This summer internship uses Python."))


def test_profile_has_the_residency_fact():
    from radar import llm
    from scripts import agent_audit as A
    assert "In the US since 2026-01" in llm.SYSTEM_V1 and "In the US since 2026-01" in A.SYSTEM
    assert llm.LLM_VERSION >= 3 and A.AGENT_VERSION >= 2 and elig.RULES_VERSION >= 11


def test_ai_reader_cannot_overrule_a_residency_block(in_us_under_a_year):
    _, jd = _kbr()
    rules = elig.check(jd)
    ai = {"labels": dict(elig.NEUTRAL, degree="ms_ok"), "quotes": {}}
    e = build._elig_base({"sources": ["vanshb03"], "elig": rules}, ai, True)
    assert e["auth"] == "no" and e["labels"]["citizenship"] == "required" and e["residency"]["years"] == 3


def test_workday_detail_gives_the_real_posted_date():
    info, _ = _kbr()
    now = ats.iso("2026-11-15T12:00:00Z")
    url = "https://trinzic.wd115.myworkdayjobs.com/trinzic_careers/job/Sioux-Falls-South-Dakota/Image-Processing-Software-Engineer-Intern_R2130067"
    r = jdfetch.fetch(url, get=lambda u, body=None: json.dumps({"jobPostingInfo": info}), now=now)
    assert r["via"] == "workday" and r["posted"] <= now - 30 * 86400
    assert r["posted"] == min(ats.iso("2026-10-08"), now - 31 * 86400)


def test_page_text_and_json_ld_dates():
    now = 2_000_000_000
    words = " ".join(["python"] * 200)
    r = jdfetch.fetch("https://x.example.com/j/1", get=lambda u, body=None: f"<p>Posted 30+ Days Ago</p><p>{words}</p>", now=now)
    assert r["via"] == "page" and r["posted"] == now - 31 * 86400
    ld = ('<script type="application/ld+json">{"@type":"JobPosting","datePosted":"2026-10-01",'
          f'"description":"{words}"}}</script>')
    assert jdfetch.fetch("https://x.example.com/j/2", get=lambda u, body=None: ld, now=now - 0)["posted"] is None  # 2026 < now-180d
    now2 = ats.iso("2026-11-15T12:00:00Z")
    assert jdfetch.fetch("https://x.example.com/j/2", get=lambda u, body=None: ld, now=now2)["posted"] == ats.iso("2026-10-01")


def test_fake_template_dates_are_ignored():
    """IDEMIA's iCIMS page (2026-11-15) says datePosted = now - 2 years, to the second, for a live 2027 internship."""
    now = ats.iso("2026-11-15T20:24:35Z")
    words = " ".join(["python"] * 200)
    ld = ('<script type="application/ld+json">{"@type":"JobPosting","datePosted":"2024-11-15T20:24:35.662Z",'
          f'"validThrough":"2027-11-15T20:24:35.662Z","description":"{words}"}}</script>')
    r = jdfetch.fetch("https://uscareers-idemia.icims.com/jobs/8708/full-stack/job", get=lambda u, body=None: ld, now=now)
    assert r["via"] == "icims" and r["posted"] is None


KBR_URL = "https://trinzic.wd115.myworkdayjobs.com/trinzic_careers/job/Sioux-Falls-South-Dakota/Image-Processing-Software-Engineer-Intern_R2130067"


def _vansh_kbr(now):
    return {"company_name": "KBR Wyle Services", "title": "Image Processing Software Engineer Intern",
            "date_posted": now - 2 * 86400 + 600, "url": "https://go.vansh.nyc/1zx", "locations": ["Sioux Falls, SD"],
            "season": "Summer", "active": True, "is_visible": True}


def _shown(out):
    """(fresh rows for the job, meta). A reposted row is not fresh: it lives in its own tab."""
    d = json.load(open(os.path.join(str(out), "jobs.json")))
    return [j for j in d["jobs"] if "Image Processing" in j["title"] and not j.get("reposted")], d["meta"]


def _reposted(out):
    d = json.load(open(os.path.join(str(out), "jobs.json")))
    return [j for j in d["jobs"] if "Image Processing" in j["title"] and j.get("reposted")]


def test_list_date_is_only_an_upper_bound_board_date_wins(tmp_path):
    """The board copy is 30+ days old (outside the window); the list added it 2 days ago -> not new, now and later."""
    now = 2_000_000_000
    board = [{"source": "Workday", "company": "KBR Wyle Services", "title": "Image Processing Software Engineer Intern",
              "url": KBR_URL, "locations": ["Sioux Falls, South Dakota"], "terms": [], "posted": now - 31 * 86400,
              "field": None, "sponsorship": None, "board": "wd:trinzic"}]
    st, out = str(tmp_path / "s"), tmp_path / "o"
    build.run(st, str(out), fetch=_fake_fetch(now, [], []), poll="no", now=now - 86400)   # not a bootstrap run
    build.run(st, str(out), fetch=_fake_fetch(now, [], [_vansh_kbr(now)]), resolve=lambda u: KBR_URL,
              poll="yes", poll_fn=lambda b: (list(board), {"Workday": {"ok": True}}), now=now)
    rows, meta = _shown(out)
    assert rows == [] and meta["count_all_24h"] == 0 and meta["count_reposted"] == 1
    rp = _reposted(out)
    assert len(rp) == 1 and rp[0]["reposted"] == now - 31 * 86400          # its real date, shown in the Reposted tab
    assert rp[0]["posted"] == now - 2 * 86400 + 600                         # when it showed up again (the list)
    # between polls the old date is still known
    build.run(st, str(out), fetch=_fake_fetch(now, [], [_vansh_kbr(now)]), resolve=lambda u: KBR_URL,
              poll="auto", poll_fn=lambda b: ([], {}), now=now + 300)
    assert _shown(out)[0] == [] and len(_reposted(out)) == 1


def test_list_only_job_gets_its_real_date_from_the_jd_fetch(tmp_path):
    now = 2_000_000_000
    st, out = str(tmp_path / "s"), tmp_path / "o"
    build.run(st, str(out), fetch=_fake_fetch(now, [], []), poll="no", now=now - 86400)
    fake_jd = lambda url: {"text": "Pursuing an MS in CS. Python, C++, software development.", "via": "workday",
                           "posted": now - 38 * 86400, "country": "United States of America"}
    for t in (now, now + 300):           # first run fetches, the next one reads the cache
        build.run(st, str(out), fetch=_fake_fetch(now, [], [_vansh_kbr(now)]), resolve=lambda u: KBR_URL,
                  poll="no", jd_fetch=fake_jd, now=t)
        assert _shown(out)[0] == []
        assert [j["reposted"] for j in _reposted(out)] == [now - 38 * 86400]


MILLIMAN_URL = ("https://recruiting2.ultipro.com/mil1017/JobBoard/f54234e9-dfde-b183-fd20-4fbdb19cba7a/"
                "OpportunityDetail?opportunityId=4f353716-eb67-4f11-a274-efee2100be07")


def test_ultipro_gives_its_posted_date():
    """Milliman 'AI Product Engineer Intern, CMH Health' (2026-11-15): posted 2026-10-02, a list added it today."""
    now = ats.iso("2026-11-15T22:00:00Z")
    desc = "Develop software and GenAI agents. " * 20
    page = ('{"Title":"AI Product Engineer Intern","Description":"' + desc + '","PostedDate":"2026-10-02T18:22:50.706Z",'
            '"UpdatedDate":"2026-10-02T18:22:43.467Z","ExternalPostedDate":"2026-10-02T18:22:50.704Z"}')
    r = jdfetch.fetch(MILLIMAN_URL, get=lambda u, body=None: page, now=now)
    assert r["via"] == "ultipro" and r["posted"] == ats.iso("2026-10-02T18:22:50.704Z")


def test_reposted_job_gets_its_own_tab_not_the_24h_view(tmp_path):
    now = ats.iso("2026-11-15T22:00:00Z")
    row = {"company_name": "Milliman", "title": "AI Product Engineer Intern, CMH Health", "date_posted": now - 5400,
           "url": MILLIMAN_URL, "locations": ["Chicago, IL"], "season": "Spring", "active": True, "is_visible": True}
    fake_jd = lambda url: {"text": "Undergraduate and graduate students. Python, GenAI agents, software development.",
                           "via": "ultipro", "posted": ats.iso("2026-10-02T18:22:50Z"), "country": None}
    st, out = str(tmp_path / "s"), tmp_path / "o"
    build.run(st, str(out), fetch=_fake_fetch(now, [], []), poll="no", now=now - 86400)
    meta = build.run(st, str(out), fetch=_fake_fetch(now, [], [row]), poll="no", jd_fetch=fake_jd, now=now)
    jobs = json.load(open(out / "jobs.json"))["jobs"]
    assert len(jobs) == 1 and jobs[0]["reposted"] == ats.iso("2026-10-02T18:22:50Z") and jobs[0]["posted"] == now - 5400
    assert meta["count_24h"] == 0 and meta["count_all_24h"] == 0 and meta["count_reposted"] == 1
    # a really new job is not marked
    fresh = dict(row, title="ML Engineer Intern", url="https://boards.greenhouse.io/m/jobs/1", date_posted=now - 600)
    build.run(st, str(out), fetch=_fake_fetch(now, [], [fresh]), poll="no", jd_fetch=lambda u: None, now=now + 60)
    j = [x for x in json.load(open(out / "jobs.json"))["jobs"] if x["title"] == "ML Engineer Intern"][0]
    assert j.get("reposted") is None


# ---- Faster, more precise polling (ideas from github.com/hemnaath04/job-os, 2026-11-15) -------------------

def _gh_job(i, posted_iso, title="Software Engineer Intern"):
    return {"id": i, "title": title, "absolute_url": f"https://boards.greenhouse.io/acme/jobs/{i}",
            "location": {"name": "Boston, MA"}, "first_published": posted_iso, "content": "Python. US work."}


def test_poll_uses_etag_and_304_reuses_cached_board(monkeypatch):
    now = 2_000_000_000
    sent = []

    class Resp:
        def __init__(self, body, etag):
            self.body, self.headers = body, {"ETag": etag}
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self):
            return self.body

    def urlopen(req, timeout=25):
        sent.append(req.get_header("If-none-match"))
        if req.get_header("If-none-match") == 'W/"v1"':
            raise ats.urllib.error.HTTPError(req.full_url, 304, "Not Modified", {}, None)
        body = json.dumps({"jobs": [_gh_job(1, "2033-05-18T03:00:00Z")]}).encode()
        return Resp(body, 'W/"v1"')

    monkeypatch.setattr(ats.json, "load", lambda r: json.loads(r.read()))
    monkeypatch.setattr(ats.urllib.request, "urlopen", urlopen)
    boards = {"gh:acme": {"ats": "gh", "token": "acme", "company": "Acme"}}
    jobs, h = ats.poll(boards, now=now)
    assert sent == [None] and boards["gh:acme"]["etag"] == 'W/"v1"'
    assert [j["title"] for j in jobs] == ["Software Engineer Intern"]
    # next run: the board is due again (ETag boards are checked every run), answers 304, cached jobs come back
    jobs2, h2 = ats.poll(boards, now=now + 1800)
    assert sent == [None, 'W/"v1"'] and h2["Greenhouse"]["unchanged"] == 1
    assert [j["url"] for j in jobs2] == [j["url"] for j in jobs]
    # a day later the ETag is not trusted any more: a full read (catches parser / rule changes)
    ats.poll(boards, now=now + ats.ETAG_MAX_AGE + 60)
    assert sent[-1] is None


def test_cold_boards_wait_hot_boards_and_force_poll_every_run(monkeypatch):
    now = 2_000_000_000
    calls = []

    def wd(token, company):
        calls.append(token)
        return [ats._job("wd", company, "Data Intern", f"https://x/{token}", ["Boston, MA"], ["US"], now - 3600)] \
            if token == "hot" else []
    monkeypatch.setitem(ats.FETCHERS, "wd", wd)
    for k in [k for k in ats.FETCHERS if k != "wd"]:
        monkeypatch.setitem(ats.FETCHERS, k, lambda t, c: [])
    boards = {"wd:hot": {"ats": "wd", "token": "hot", "company": "H"},
              "wd:cold": {"ats": "wd", "token": "cold", "company": "C"}}
    ats.poll(boards, now=now)                       # never read: both due
    assert sorted(calls) == ["cold", "hot"]
    calls.clear()
    ats.poll(boards, now=now + 1800)                # 30 min later: only the hot board (recent intern job)
    assert calls == ["hot"]
    calls.clear()
    ats.poll(boards, now=now + 1800 + ats.COLD_EVERY)   # ~3 h later the cold one too
    assert sorted(calls) == ["cold", "hot"]
    calls.clear()
    ats.poll(boards, now=now + 1800 + ats.COLD_EVERY + 60, force=True)
    assert sorted(calls) == ["cold", "hot"]


def test_failed_board_keeps_cached_jobs_and_old_jobs_become_dates(monkeypatch):
    now = 2_000_000_000
    state = {"fail": False}

    def gh(token, company):
        if state["fail"]:
            raise ats.urllib.error.HTTPError("u", 503, "down", None, None)
        return [ats._job("gh", company, "ML Intern", "https://x/new", ["Boston, MA"], None, now - 3600),
                ats._job("gh", company, "Data Intern", "https://x/old", ["Boston, MA"], None, now - 9 * 86400)]
    monkeypatch.setitem(ats.FETCHERS, "gh", gh)
    for k in [k for k in ats.FETCHERS if k != "gh"]:
        monkeypatch.setitem(ats.FETCHERS, k, lambda t, c: [])
    boards = {"gh:a": {"ats": "gh", "token": "a", "company": "A"}}
    jobs, _ = ats.poll(boards, now=now)
    assert {j["url"]: bool(j.get("_old")) for j in jobs} == {"https://x/new": False, "https://x/old": True}
    assert "title" not in [j for j in jobs if j.get("_old")][0]    # old ones are just url + date
    state["fail"] = True
    jobs2, h = ats.poll(boards, now=now + 1800)
    assert h["Greenhouse"]["failed"] == 1 and {j["url"] for j in jobs2} == {"https://x/new", "https://x/old"}


def test_day_only_date_uses_first_sighting_inside_that_day():
    day = 2_000_000_000 - 2_000_000_000 % 86400 + 8 * 3600
    j = {"posted": day, "posted_day": True, "posted_src": "day"}
    assert build.dated(j, {"first": day + 15 * 3600, "boot": False}) == (day + 15 * 3600, "seen")
    # seen days later = the job was already up: the day date stays (never newer than it is)
    assert build.dated(j, {"first": day + 5 * 86400, "boot": False}) == (day, "day")
    # bootstrap sighting means nothing
    assert build.dated(j, {"first": day + 3600, "boot": True}) == (day, "day")
    # exact board time / list time / only our sighting
    assert build.dated({"posted": day, "posted_src": "board"}, {"first": day + 60}) == (day, "board")
    assert build.dated({"posted": day, "posted_src": "list"}, {"first": day + 60}) == (day, "list")
    assert build.dated({"posted": None}, {"first": day + 60}) == (day + 60, "seen")


def test_build_reports_basis_and_speed(tmp_path):
    now = 2_000_000_000
    listed = _row("Acme", "ML Intern", now - 3600, url="https://boards.greenhouse.io/acme/jobs/1")
    board = [{"source": "Greenhouse", "company": "Beta", "title": "Data Intern", "board": "gh:beta",
              "url": "https://boards.greenhouse.io/beta/jobs/2", "locations": ["Boston, MA"], "terms": [],
              "posted": now - 1200, "field": None, "sponsorship": None},
             {"url": "https://boards.greenhouse.io/acme/jobs/1", "posted": now - 40 * 86400, "board": "gh:acme",
              "_old": True}]
    st, out = str(tmp_path / "s"), str(tmp_path / "o")
    seed = _row("Old Co", "Data Intern", now - 30 * 86400, url="https://jobs.lever.co/old/1")
    build.run(st, out, fetch=_fake_fetch(now - 7200, [seed], []), poll="yes",               # bootstrap run
              poll_fn=lambda b: ([], {"Greenhouse": {"ok": True}}), now=now - 7200)
    meta = build.run(st, out, fetch=_fake_fetch(now, [listed], []), poll="yes",
                     poll_fn=lambda b: (list(board), {"Greenhouse": {"ok": True}}), now=now)
    data = json.load(open(tmp_path / "o" / "jobs.json"))
    rows = {j["company"]: j for j in data["jobs"]}
    # the list says 1 h ago, but the board's own (old) date says 40 days: not new -> the Reposted tab
    assert rows["Acme"]["reposted"] == now - 40 * 86400 and meta["count_all_24h"] == 1
    assert rows["Beta"]["posted_basis"] == "board"
    assert meta["speed"]["n"] == 1 and meta["speed"]["median_min"] == 20
    assert meta["speed"]["found_by"] == {"Greenhouse": 1, "Simplify": 1}


def test_bigtech_parsers(monkeypatch):
    now = 2_000_000_000
    amazon = {"jobs": [{"title": "Software Dev Engineer Intern", "company_name": "Amazon.com Services LLC",
                        "job_path": "/en/jobs/1/sde-intern", "normalized_location": "Seattle, Washington, USA",
                        "country_code": "USA", "posted_date": "May 17, 2033", "description": "Python. Java.",
                        "primary_search_label": "studentprograms.team-internships-for-students"},
                       {"title": "SDE Intern - Finland", "job_path": "/en/jobs/2/x", "country_code": "FIN",
                        "posted_date": "May 17, 2033", "location": "FI, Tampere"}]}
    monkeypatch.setattr(ats, "get_json", lambda url, **k: amazon)
    a = [j for j in ats.fetch_amazon("us", "Amazon", now=now) if j]
    assert [j["url"] for j in a] == ["https://www.amazon.jobs/en/jobs/1/sde-intern"]
    assert a[0]["posted"] == ats.day_start_pt("May 17, 2033") and a[0]["posted_day"]

    gjob = ["123", "Software Engineering Intern, BS/MS, Summer 2027", "https://x", [None, "<p>Build things</p>"],
            [None, "<li>Python</li>"], "p", None, "Google", "en-US",
            [["Mountain View, CA, USA", [], "Mountain View", "94043", "CA", "US"]], [None, ""], [3],
            [1999990000, 0], [1999999000, 0], [1999999000, 0]]
    page = ("<script>AF_initDataCallback({key: 'ds:1', hash: '2', data:" + json.dumps([[gjob], None, 1, 20])
            + ", sideChannel: {}});</script>")
    monkeypatch.setattr(ats, "get_text", lambda url, **k: page)
    g = [j for j in ats.fetch_google("us", "Google") if j]
    assert g[0]["posted"] == 1999990000   # creation date, not the later edit date Google sorts by
    assert g[0]["url"].endswith("/123-software-engineering-intern-bs-ms-summer-2027")

    apple = {"loaderData": {"search": {"totalRecords": 1, "searchResults": [
        {"id": "200-1", "postingTitle": "Software Engineering Masters Internships",
         "transformedPostingTitle": "software-engineering-masters-internships", "postDateInGMT": "2033-05-18T00:00:00Z",
         "jobSummary": "Swift.", "locations": [{"countryID": "iso-country-USA", "city": "Cupertino",
                                                "stateProvince": "California"}]}]}}}
    page = '<script>window.__staticRouterHydrationData = JSON.parse(' + json.dumps(json.dumps(apple)) + ');</script>'
    monkeypatch.setattr(ats, "get_text", lambda url, **k: page)
    ap = [j for j in ats.fetch_apple("us", "Apple") if j]
    assert ap[0]["url"] == "https://jobs.apple.com/en-us/details/200-1/software-engineering-masters-internships"
    assert ap[0]["locations"] == ["Cupertino, California"]


def test_only_passing_errors_retry_next_run():
    assert ats.retry_soon("HTTP 429") and ats.retry_soon("HTTP 503") and ats.retry_soon("URLError")
    assert not ats.retry_soon("HTTP 422") and not ats.retry_soon("HTTP 403") and not ats.retry_soon("gone")


def test_a_late_find_is_not_a_repost(tmp_path):
    """Posted 3 days ago, a list adds it today: older than the window but no repost (gap < 7 days) -> not shown."""
    now = 2_000_000_000
    row = {"company_name": "Late", "title": "Data Engineer Intern", "date_posted": now - 3600, "url": "https://late.example.com/1",
           "locations": ["Boston, MA"], "season": "Spring", "active": True, "is_visible": True}
    fake_jd = lambda url: {"text": "Pursuing an MS. Python, SQL, data pipelines.", "via": "page", "posted": now - 3 * 86400}
    st, out = str(tmp_path / "s"), tmp_path / "o"
    build.run(st, str(out), fetch=_fake_fetch(now, [], []), poll="no", now=now - 86400)
    meta = build.run(st, str(out), fetch=_fake_fetch(now, [], [row]), poll="no", jd_fetch=fake_jd, now=now)
    assert json.load(open(out / "jobs.json"))["jobs"] == [] and meta["count_reposted"] == 0


# ---- 2026-11-15: Claude Code doubts on a match, Lever dates, dates nobody confirmed -----------------------------
def test_low_confidence_agree_on_a_match_goes_to_your_list():
    """KBR R2130067: Claude Code agreed 'match' at 65 with a worried note; that must not show as a plain agree."""
    from scripts import agent_audit as A
    assert A.verdict(_q("a", True), _rv(True, 65)) == "doubt"
    assert A.verdict(_q("a", True), _rv(True, 95)) == "agree"
    assert A.verdict(_q("a", False), _rv(False, 40)) == "agree"     # both say 'not a match': nothing to check
    rv = dict(_rv(True, 65), note="Requires three years continuous US residency; likely disqualifying.")
    ov, unsure = A.corrections([_q("a", True)], {"a": rv})
    assert ov == {} and len(unsure) == 1
    u = unsure[0]
    assert u["was"] == "match" and u["now"] == "match (not sure)" and "residency" in u["note"] and u["id"] == A.short_id("a")
    assert review.cc_state(None, {"h": "h1", "verdict": "doubt"}, None, "h1") == {"state": "doubt"}


def test_lever_posting_gives_its_created_date():
    d = {"text": "ML Intern", "createdAt": 1_999_000_000_000, "descriptionPlain": "Python " * 40, "country": "US"}
    r = jdfetch.fetch("https://jobs.lever.co/acme/0b1e4c2a-1111-2222-3333-444455556666",
                      get=lambda u, body=None: json.dumps(d), now=2_000_000_000)
    assert r["via"] == "lever" and r["posted"] == 1_999_000_000


def test_date_confirmed_only_when_a_board_or_the_posting_dates_it(tmp_path):
    now = 2_000_000_000
    rows = [_row("A", "Data Intern", now - 3600, url="https://a.example.com/1"),           # posting gives a date
            _row("B", "ML Intern", now - 3600, url="https://b.example.com/1"),             # posting has no date
            _row("C", "SWE Intern", now - 3600, url="https://boards.greenhouse.io/c/jobs/1")]  # board dates it
    board = [{"source": "Greenhouse", "company": "C", "title": "SWE Intern", "url": "https://boards.greenhouse.io/c/jobs/1",
              "locations": ["Boston, MA"], "terms": [], "posted": now - 1800, "field": None, "sponsorship": None, "board": "gh:c"}]
    jds = {"a.example": now - 7200, "b.example": None}

    def fake_jd(url):
        for k, p in jds.items():
            if k in url:
                return {"text": "Pursuing an MS. Python, SQL, machine learning.", "via": "page", "posted": p}
    st, out = str(tmp_path / "s"), tmp_path / "o"
    build.run(st, str(out), fetch=_fake_fetch(now, [], []), poll="no", now=now - 86400)
    build.run(st, str(out), fetch=_fake_fetch(now, rows, []), poll="yes", poll_fn=lambda b: (list(board), {}),
              jd_fetch=fake_jd, now=now)
    got = {j["company"]: j["date_confirmed"] for j in json.load(open(out / "jobs.json"))["jobs"]}
    assert got == {"A": True, "B": False, "C": True}


def test_ai_no_sponsorship_line_is_not_a_cpt_rejection():
    """Milliman (2026-11-15): Groq read 'without the need for immigration support or sponsorship ... now or in the
    future' as CPT rejected. For an internship on CPT that is only 'no sponsorship'."""
    from radar import llm
    line = ("Individual(s) must be legally authorized to work in the United States without the need for immigration "
            "support or sponsorship from Milliman now or in the future.")
    ex = "Undergraduate and graduate students. " + line
    lab, quo, unv = llm.verify({"cpt": "rejected", "sponsorship": "no_sponsorship",
                                "q": {"cpt": line, "sponsorship": line}}, ex)
    assert lab["cpt"] == "silent" and lab["sponsorship"] == "no_sponsorship" and "cpt" not in quo
    # a real rejection stays
    real = "Students on F-1 visas, including CPT and OPT, are not eligible for this position."
    lab2, _, _ = llm.verify({"cpt": "rejected", "q": {"cpt": real}}, "Pursuing an MS. " + real)
    assert lab2["cpt"] == "rejected"
    assert "not a CPT rejection" in llm.SYSTEM_V1 and llm.LLM_VERSION >= 4


def test_graduate_students_is_not_a_graduation_date():
    """Milliman: 'undergraduate and graduate students ... for Spring 2027' is about who can apply, not when you graduate."""
    t = ("Milliman's CMH Health Practice is seeking motivated undergraduate and graduate students pursuing degrees in "
         "mathematics, computer science, or related fields to join the Products team for Spring 2027.")
    assert elig.labels(t)[0]["grad"] == "not_stated"
    assert elig.labels("Must be graduating between December 2027 and June 2028.")[0]["grad"] == "fits"
    assert elig.labels("Expected graduation date: May 2026.")[0]["grad"] == "misses"
    assert elig.labels("Graduate students graduating in December 2026 only.")[0]["grad"] == "misses"


@pytest.mark.parametrize("text,iso_date", [
    ("Requisition ID 137221 - Posted 11/13/2026 - RTP, North Carolina", "2026-11-13"),      # SuccessFactors
    ("Reviewing applications Open date: 11/10/2026 Closed date: 11/15/2026", "2026-11-10"),  # USAJOBS
    ("Job Details Posting Details Posted on October 2, 2026 Locations", "2026-10-02"),       # UltiPro page text
    ("Date posted: 2026-11-12 · Full time", "2026-11-12"),
])
def test_page_dates_in_more_formats(text, iso_date):
    jdfetch._NOW[0] = ats.iso("2026-11-16T00:00:00Z")
    assert jdfetch.page_posted(text) == ats.iso(iso_date)


def test_agent_page_dates_reach_the_build(tmp_path):
    """A posting only Claude Code's browser could read (SuccessFactors): its date comes back in the heartbeat."""
    now = 2_000_000_000
    row = _row("NetApp", "Data Analyst Intern", now - 3600, url="https://career4.successfactors.com/career?x=1")
    st, out = str(tmp_path / "s"), tmp_path / "o"
    build.run(st, str(out), fetch=_fake_fetch(now, [], []), poll="no", now=now - 86400)
    key = "netapp|data analyst intern"
    hb = {"t": now, "reviewed": {key: {"h": None, "verdict": "agree", "posted": now - 20 * 86400}}}
    meta = build.run(st, str(out), fetch=_fake_fetch(now, [row], []), poll="no", jd_fetch=lambda u: None, now=now,
                     agent_status=hb)
    j = json.load(open(out / "jobs.json"))["jobs"][0]
    assert j["reposted"] == now - 20 * 86400 and j["date_confirmed"] is True and meta["count_all_24h"] == 0


def test_dead_boards_are_reported_and_retried_weekly(monkeypatch):
    """36 boards had silently stopped (3 x 404) on 2026-11-16: the page must say so, and they get a weekly retry."""
    now = 2_000_000_000
    calls = []

    def gone(token, company):
        calls.append(token)
        raise ats.Gone(token)
    monkeypatch.setattr(ats, "FETCHERS", {"gh": gone})
    boards = {"gh:moved": {"ats": "gh", "token": "moved", "company": "Moved Co", "fails": 2, "next": 0}}
    _, h = ats.poll(boards, now=now)
    assert boards["gh:moved"]["fails"] == 3 and boards["gh:moved"]["dead_at"] == now
    assert h["Greenhouse"]["dead"] == [{"company": "Moved Co", "board": "gh:moved", "since": now}]
    calls.clear()
    ats.poll(boards, now=now + 86400)                 # dead: not polled the next day ...
    assert calls == []
    ats.poll(boards, now=now + 8 * 86400)             # ... but tried again after a week
    assert calls == ["moved"]
    monkeypatch.setattr(ats, "FETCHERS", {"gh": lambda token, company: []})
    _, h = ats.poll(boards, now=now + 16 * 86400)      # it came back
    assert boards["gh:moved"]["fails"] == 0 and "dead_at" not in boards["gh:moved"] and h["Greenhouse"]["dead"] == []


def test_gold_review_adds_only_what_you_accept(tmp_path, monkeypatch):
    from scripts import gold_review as G
    g = tmp_path / "gold"
    g.mkdir()
    lab = dict(elig.NEUTRAL, degree="ms_ok")
    cands = [{"company": c, "title": "Intern", "url": None, "excerpt": "Pursuing a BS or MS.", "gold": dict(lab),
              "quotes": {"degree": "Pursuing a BS or MS."}, "confidence": 90, "base": "needs review: degree"}
             for c in ("A", "B", "C", "Old")]
    (g / "candidates.json").write_text(json.dumps(cands))
    (g / "dev.json").write_text(json.dumps([{"id": 7, "company": "Old", "title": "Intern", "excerpt": "x",
                                             "gold": lab, "verdict": "eligible"}]))
    (g / "test.json").write_text("[]")
    monkeypatch.setattr(G, "GOLD", str(g))
    monkeypatch.setattr(G, "SEEN", str(tmp_path / "seen.json"))
    answers = iter(["a", "e", "degree=bogus", "e", "degree=ug_only", "s"])
    G.main(inp=lambda prompt: next(answers))
    dev = json.loads((g / "dev.json").read_text())
    assert [(x["id"], x["company"], x["gold"]["degree"], x["verdict"]) for x in dev] == [
        (7, "Old", "ms_ok", "eligible"), (8, "A", "ms_ok", "eligible"), (9, "B", "ug_only", "not_eligible")]
    G.main(inp=lambda prompt: (_ for _ in ()).throw(AssertionError("asked again")))   # nothing left to ask


# ---- Closed postings (Altice USA "Data Analyst Intern - Modernization Program BSS/OSS Migration", 2026-11-16) -----
ALTICE_URL = ("https://www.optimumcareers.com/job/Bethpage-Intern-Data-Analyst,-Modernization-Program-BSSOSS-Migration"
              "-NY-11714/1450883000/?ats=successfactors")


def test_closed_posting_page_is_seen_as_closed_not_as_a_jd():
    """Simplify still listed it, but the page said 'no longer accepting applications': its menus were read as the JD."""
    page = open(os.path.join(os.path.dirname(__file__), "fixtures", "successfactors_altice_closed.html")).read()
    r = jdfetch.fetch(ALTICE_URL, get=lambda u, body=None: page, now=ats.iso("2026-11-16T20:00:00Z"))
    assert r["closed"] is True and r["text"] == ""
    # its sister posting (Software Developer Intern) is open: a real JD, dated by <meta itemprop="datePosted">
    page = open(os.path.join(os.path.dirname(__file__), "fixtures", "successfactors_altice_open.html")).read()
    r = jdfetch.fetch(ALTICE_URL.replace("Data-Analyst", "SD"), get=lambda u, body=None: page,
                      now=ats.iso("2026-11-16T20:00:00Z"))
    assert not r.get("closed") and "Software" in r["text"] and r["posted"] == ats.iso("2026-11-16T00:00:00+00:00")


@pytest.mark.parametrize("text,closed", [
    ("Sorry, we are no longer accepting applications for this role at this time.", True),
    ("This job is no longer available.", True),
    ("The position has been filled.", True),
    ("This job posting has expired", True),
    ("Applications for this role are now closed.", True),
    ("Applications are accepted until the position is filled.", False),       # a normal JD line
    ("We will review applications until the position is no longer open.", False),
    ("Positions are filled on a rolling basis.", False),
])
def test_closed_wording(text, closed):
    assert jdfetch.page_closed(text) is closed


def test_open_page_with_a_description_is_not_closed():
    desc = "Build data pipelines in Python and SQL for our intern program. " * 30
    page = f'<html><body><meta itemprop="datePosted" content="Mon Nov 16 00:00:00 UTC 2026"><div>{desc}</div></body></html>'
    r = jdfetch.fetch("https://careers.example.com/job/1", get=lambda u, body=None: page, now=ats.iso("2026-11-16T20:00:00Z"))
    assert not r.get("closed") and r["via"] == "page" and r["posted"] == ats.iso("2026-11-16T00:00:00+00:00")


def test_closed_job_is_hidden_and_a_later_close_is_caught(tmp_path):
    now = 2_000_000_000
    rows = [_row("Altice USA", "Data Analyst Intern", now - 3600, url="https://careers.example.com/job/1"),
            _row("Altice USA", "Software Developer Intern", now - 3600, url="https://careers.example.com/job/2")]
    jd = "Data analysis with SQL and Python for students in a bachelor's or master's program. " * 20
    state = {"closed": {"https://careers.example.com/job/1"}}
    fake_jd = lambda u: ({"closed": True, "text": "", "posted": None} if u in state["closed"]
                         else {"text": jd, "via": "page", "posted": None, "country": None})
    st, out = str(tmp_path / "s"), tmp_path / "o"
    build.run(st, str(out), fetch=_fake_fetch(now, [], []), poll="no", now=now - 86400)
    meta = build.run(st, str(out), fetch=_fake_fetch(now, rows, []), poll="no", jd_fetch=fake_jd, now=now)
    titles = [j["title"] for j in json.load(open(out / "jobs.json"))["jobs"]]
    assert titles == ["Software Developer Intern"] and meta["closed_skipped"] == 1
    # the open one closes later: the 12-hour re-read catches it
    state["closed"].add("https://careers.example.com/job/2")
    t = now + build.RECHECK + 60
    build.run(st, str(out), fetch=_fake_fetch(t, rows, []), poll="no", jd_fetch=fake_jd, now=t)
    assert json.load(open(out / "jobs.json"))["jobs"] == []
    # a re-read that fails (network) keeps the old reading
    t2 = t + 600
    state["closed"].discard("https://careers.example.com/job/2")
    st2, out2 = str(tmp_path / "s2"), tmp_path / "o2"
    build.run(st2, str(out2), fetch=_fake_fetch(now, [], []), poll="no", now=now - 86400)
    build.run(st2, str(out2), fetch=_fake_fetch(now, rows[1:], []), poll="no", jd_fetch=fake_jd, now=now)
    build.run(st2, str(out2), fetch=_fake_fetch(t2, rows[1:], []), poll="no", jd_fetch=lambda u: None, now=t2)
    assert [j["title"] for j in json.load(open(out2 / "jobs.json"))["jobs"]] == ["Software Developer Intern"]


def test_ats_query_param_does_not_split_a_job():
    """Simplify's link has ?ats=successfactors, vanshb03's doesn't: same job, two rows (Altice / Optimum)."""
    a = "https://www.optimumcareers.com/job/Bethpage-Intern-Software-Developer-NY-11714/1450884000/?ats=successfactors"
    b = "https://www.optimumcareers.com/job/Bethpage-Intern-Software-Developer-NY-11714/1450884000"
    assert store.norm_url(a) == store.norm_url(b)


# ---- 2026-11-16: Pacific Fusion "HPC/DevOps Engineering Intern" showed in My matches though it is U.S.-persons only ----
PF_JD = ("<p>What You Bring</p><p>Junior or Senior standing in a 4-year Computer Science program, or current enrollment "
         "in a related Master's program. Programming experience in Python.</p><p>U.S. EXPORT CONTROL COMPLIANCE</p>"
         "<p>This position may require access to information or technology that is subject to U.S. export control laws, "
         "such as ITAR or EAR. Under these regulations, we are required to ensure that such access is provided only to "
         "individuals who are classified as 'U.S. Persons.'This status includes U.S. citizens, U.S. nationals, lawful "
         "permanent residents (green card holders), and asylees and refugees with such status granted, not pending.</p>")


def test_us_person_only_access_blocks_across_sentences():
    from radar import eligibility as E
    e = E.check(PF_JD)
    assert e["auth"] == "no" and e["labels"]["citizenship"] == "required"
    assert "U.S. Persons" in e["quotes"]["citizenship"]
    assert E.check("Our policy is to only hire “U.S. persons” who may access export-controlled items.")["auth"] == "no"
    assert E.check("Degree in CS. U.S. person required (ITAR).")["auth"] == "no"
    # softer wording stays open (the company applies for a license, or it only asks your status)
    for ok in ("This position requires access to information that is subject to U.S. export controls. All applicants "
               "are asked to provide documentation that legally establishes status as a U.S. person or non-U.S. "
               "person (and nationalities in the case of a non-U.S. person).",
               "Export Control Regulations: For positions requiring access to controlled technology subject to the "
               "U.S. Export Administration Regulations, the company may need to obtain an export license.",
               "Candidates should have capacity to comply with the federally mandated requirements of U.S. export "
               "control laws.",
               "We only consider candidates who live near the office; U.S. persons and others welcome."):
        assert E.check(ok)["labels"]["citizenship"] == "not_required", ok


def test_merge_keeps_board_excerpt_and_labels_for_the_ai_reader():
    from radar import eligibility as E
    lst = {"company": "Pacific Fusion", "title": "HPC/DevOps Engineering Intern", "url": "https://x/1",
           "locations": ["San Leandro, CA"], "terms": ["Summer"], "posted": 1}
    board = {**lst, "title": "Summer 2027 HPC/DevOps Engineering Intern", "terms": ["Summer 2027"],
             "elig": E.check(PF_JD), "excerpt": E.excerpt(PF_JD), "jd_terms": []}
    m = build.merge({"vanshb03": [lst], "Greenhouse": [board]})
    (j,) = m.values()
    assert j["excerpt"] and "U.S. Persons" in j["excerpt"]
    assert j["elig"]["labels"]["citizenship"] == "required"
    # two board copies, both read: the labels must survive combine()
    other = {**board, "source": "Lever", "elig": E.check("Open to Master's students.")}
    third = {"company": "Pacific Fusion", "title": "Data Intern", "url": "https://x/2", "locations": [], "terms": [],
             "posted": 5}   # a later row of the same source
    m2 = build.merge({"Greenhouse": [board], "Lever": [other, third]})
    j2 = m2[store.job_key("Pacific Fusion", board["title"])]
    assert j2["elig"]["auth"] == "no" and j2["elig"]["labels"]["citizenship"] == "required"
    assert m2[store.job_key("Pacific Fusion", "Data Intern")]["posted_src"] == "board"   # loop variable intact


def test_list_plus_board_job_reaches_ai_reader_and_is_hidden(tmp_path):
    """End to end: vanshb03 lists the job under a shorter title, the board has the JD. The merged row must keep the
    JD excerpt (so the AI reader reads it) and be hidden from the matches."""
    from radar import eligibility as E
    now = 2_000_000_000
    v = {"company_name": "Pacific Fusion", "title": "HPC/DevOps Engineering Intern", "date_posted": now - 600,
         "url": "https://go.vansh.nyc/1Ao", "locations": ["San Leandro, CA"], "season": "Summer", "active": True,
         "is_visible": True}
    board = [{"source": "Greenhouse", "company": "Pacific Fusion", "title": "Summer 2027 HPC/DevOps Engineering Intern",
              "url": "https://job-boards.greenhouse.io/pacificfusion/jobs/4505668009", "locations": ["San Leandro, CA"],
              "terms": ["Summer 2027"], "posted": now - 1200, "field": None, "sponsorship": None,
              "jd_terms": tech.jd_terms(PF_JD), "elig": E.check(PF_JD), "excerpt": E.excerpt(PF_JD)}]
    seen = []
    build.run(str(tmp_path / "s"), str(tmp_path / "o"), fetch=_fake_fetch(now, [], [v]),
              resolve=lambda u: "https://job-boards.greenhouse.io/pacificfusion/jobs/4505668009",
              poll="yes", poll_fn=lambda b: (list(board), {}), ai=lambda ex: seen.append(ex) or None, now=now)
    assert seen and "U.S. Persons" in seen[0]
    jobs = json.load(open(tmp_path / "o" / "jobs.json"))["jobs"]
    assert not any(j["match"] for j in jobs if j["company"] == "Pacific Fusion")


def test_amazon_full_list(monkeypatch):
    """Amazon tab: every US intern/co-op of any age, merged across the search words, newest update first."""
    now = 2_000_000_000
    assert ats.ago_seconds("less than a minute") == 0
    assert ats.ago_seconds("about 6 hours") == 6 * 3600
    assert ats.ago_seconds("1 day") == 86400 and ats.ago_seconds("about 1 month") == 30 * 86400
    assert ats.ago_seconds("over 1 year") == 365 * 86400 and ats.ago_seconds("soon") is None
    pages = {
        "intern": [{"title": "SDE Intern", "job_path": "/en/jobs/1/a", "country_code": "USA",
                    "posted_date": "January 1, 2020", "updated_time": "about 2 hours"},
                   {"title": "Senior Manager, Internal Comms", "job_path": "/en/jobs/2/b", "country_code": "USA",
                    "posted_date": "May 1, 2033", "updated_time": "1 day"}],
        "internship": [{"title": "2027 Quantum Science Internship - Masters", "job_path": "/en/jobs/3/c",
                        "country_code": "USA", "posted_date": "May 10, 2033", "updated_time": "9 days"},
                       {"title": "SDE Intern", "job_path": "/en/jobs/1/a", "country_code": "USA",
                        "posted_date": "January 1, 2020", "updated_time": "about 2 hours"}],
        "co-op": [{"title": "Embedded Firmware Co-op", "job_path": "/en/jobs/4/d", "country_code": "CAN",
                   "posted_date": "May 10, 2033", "updated_time": "1 day"}],
    }
    for rows in pages.values():
        for j in rows:
            j["id_icims"] = j["job_path"].split("/")[3]
    atoz = {"found": 2, "searchHits": [
        {"jobId": "3", "title": "2027 Quantum Science Internship - Masters", "postedDate": "2033-05-10T12:00:00Z",
         "updatedDate": "2033-05-18T09:30:00Z", "locations": [{"city": "Boston", "countrySubdivision": "MA", "country": "USA"}]},
        {"jobId": "9", "title": "Quality Assurance Engineer, Summer US 2027", "companyName": "Amazon.com Services LLC",
         "postedDate": "2033-05-17T08:00:00Z", "updatedDate": "2033-05-17T08:00:00Z",
         "locations": [{"city": "Seattle", "countrySubdivision": "WA", "country": "USA"}]}]}

    def fake(url, **k):
        if url == ats.ATOZ_SEARCH:
            return atoz
        return {"jobs": pages[re.search(r"base_query=([^&]+)", url).group(1)]}
    monkeypatch.setattr(ats, "get_json", fake)
    rows = ats.fetch_amazon_all(now=now)
    by = {r["id"]: r for r in rows}
    assert set(by) == {"1", "3", "9"}         # old job kept; no dup, no non-intern, US only; atoz adds a no-"intern" title
    assert by["1"]["updated"] == now - 7200   # not in atoz: "about 2 hours" made absolute
    assert by["3"]["updated"] == ats._iso("2033-05-18T09:30:00Z")   # atoz: exact time wins
    assert by["9"]["location"] == "Seattle, WA, USA" and by["9"]["url"].endswith("/jobs/9")
    assert [r["id"] for r in rows] == sorted(by, key=lambda i: -max(by[i]["updated"], by[i]["posted"] or 0))

    def atoz_down(url, **k):
        if url == ats.ATOZ_SEARCH:
            raise OSError("down")
        return fake(url)
    monkeypatch.setattr(ats, "get_json", atoz_down)
    assert {r["id"] for r in ats.fetch_amazon_all(now=now)} == {"1", "3"}   # atoz down: the word search still works


def test_build_writes_amazon_list(tmp_path):
    out = tmp_path / "site"
    now = 2_000_000_000
    build.run(str(tmp_path / "s.json.gz"), str(out), fetch=_fake_fetch(now, [], []), poll="yes", now=now,
              jd_fetch=lambda u: None, poll_fn=lambda boards: ([], {}),
              amazon_fn=lambda now: [{"title": "SDE Intern", "posted": 1, "updated": 2}])
    d = json.load(open(out / "amazon.json"))
    assert d["jobs"][0]["title"] == "SDE Intern" and d["at"]


@pytest.mark.parametrize("basic,pref,degree,verdict", [
    ("- Currently enrolled in a bachelor's degree program with a graduation conferral date between December 2027 and June 2028",
     "", "ug_only", "no"),
    ("- Are enrolled in a PhD - Can relocate to where the internship is based", "", "phd_only", "no"),
    ("- 3rd year or greater PhD student in Economics or related field", "", "phd_only", "no"),
    ("- Currently enrolled in MBA program with expected graduation conferral date between December 2027 – June 2028",
     "", "mba_only", "no"),
    ("- Currently enrolled in a Bachelor or greater degree program (e.g. Bachelor degree, Master degree) in a STEM field",
     "", "ms_ok", "ok"),
    ("- Are enrolled in or have completed a Bachelor's degree in computer science", "", "ms_ok", "ok"),
    ("- Are enrolled in a Bachelor's degree or above in Computer Science", "", "ms_ok", "ok"),
    ("- Currently working towards a Master's Degree in Electrical Engineering", "", "ms_only", "ok"),
    ("- Are enrolled in a Bachelor's degree or above in Computer Science", "- Currently pursuing a Master's degree in CS",
     "ms_preferred", "ok"),
    ("- Are 18 years of age or older - Work 40 hours/week", "", "unclear", "check"),
    ("- Currently working towards a Bachelor's Degree in Electrical Engineering, with an expected conferral date between "
     "December 2027 and June 2028", "- Currently working towards a Master's Degree in Electrical Engineering",
     "ms_preferred", "ok"),
    # a required MBA is not undone by "master's" in the preferred list (2027 MBA Marketing Manager, 2026-12-04)
    ("- Currently enrolled in MBA program with expected graduation conferral date between December 2027 – June 2028",
     "- 3-5 years of experience after your undergraduate program and prior to starting your MBA or master's program",
     "mba_only", "no"),
])
def test_amazon_master_check(basic, pref, degree, verdict):
    c = ats.amazon_check(basic, pref, "")
    assert (c["degree"], c["verdict"]) == (degree, verdict)
    assert degree == "unclear" or c["quotes"]["degree"]          # every label shows the line it came from


def test_google_full_list(monkeypatch):
    """Google tab: every US intern role from Google's own filter (title need not say intern), word-search noise
    dropped, created / latest-update times, master's check from Minimum vs Preferred qualifications."""
    def gj(jid, title, quals, created, edited, place=("Mountain View, CA, USA", "US")):
        return [jid, title, "https://x", [None, "<p>Do research</p>"], [None, quals], "p", None, "Google", "en-US",
                [[place[0], [], "", "", "", place[1]]], [None, ""], [3],
                [created, 0], [edited, 0], [edited, 0]]
    sr = gj("1", "Student Researcher, BS/MS, Winter-Summer 2027",
            "<h3>Minimum qualifications:</h3><ul><li>Currently enrolled in a Bachelor's or Master's degree in Computer "
            "Science.</li></ul><h3>Preferred qualifications:</h3><ul><li>Experience in ML.</li></ul>", 1_000, 5_000)
    phd = gj("2", "Software Engineering Intern, PhD, Summer 2027",
             "<h3>Minimum qualifications:</h3><ul><li>Pursuing a PhD program in Computer Science.</li></ul>", 2_000, 2_000)
    capg = gj("3", "Open Engineering Career Opportunities, CapitalG Portfolio Companies", "", 100, 100)
    noise = gj("4", "Senior Leadership Technical Program Manager", "", 9_000, 9_000)
    uk = gj("5", "Research Intern, PhD, Summer 2027", "", 3_000, 3_000, place=("London, UK", "GB"))
    pages = {"target_level": [sr, phd, capg, uk], "q=co-op": [noise, sr]}

    def page(url, **k):
        jobs = next((v for key, v in pages.items() if key in url), [])
        return ("<script>AF_initDataCallback({key: 'ds:1', hash: '2', data:" + json.dumps([jobs, None, len(jobs), 20])
                + ", sideChannel: {}});</script>")
    monkeypatch.setattr(ats, "get_text", page)
    rows = ats.fetch_google_all(now=10_000)
    assert [r["id"] for r in rows] == ["1", "2"]          # newest update first; no CapitalG, no noise, no UK, no dup
    assert rows[0]["posted"] == 1_000 and rows[0]["updated"] == 5_000
    assert (rows[0]["check"]["degree"], rows[0]["check"]["verdict"]) == ("ms_ok", "ok")
    assert (rows[1]["check"]["degree"], rows[1]["check"]["verdict"]) == ("phd_only", "no")


def test_amazon_check_no_masters_is_final():
    # Twitch on amazon.jobs (2026-12-04): explicit exclusion wins over a preferred-list master's mention
    b = "BA/BS Graduation Year: Winter 2027 or Spring/Summer 2028. No Masters/PhD Eagerness to learn"
    r = ats.master_check(b, "Master's degree in CS preferred", "This internship is for undergraduate students at US schools.")
    assert r["verdict"] == "no" and r["degree"] == "ug_only"


def test_audit_2026_12_04():
    # veterans program for U.S. citizens (Amazon SDE Apprentice)
    assert _e("This apprenticeship opportunity is for U.S. citizens who have served in the U.S. Armed Forces.")["auth"] == "no"


def test_tab_check_reads_description_and_role():
    lim = "Export Control Requirement: Due to applicable export control laws and regulations, candidates must be a U.S. citizen or national, U.S. permanent resident (i.e., current Green Card holder), or lawfully admitted into the U.S. as a refugee or granted asylum."
    b = "Are enrolled in a Bachelor's degree or above in Computer Science"
    assert ats.master_check(b, "", lim, "Software Development Engineer Intern, Amazon Leo")["verdict"] == "no"
    assert ats.master_check(b, "", "Build services.", "Software Development Engineer Intern")["verdict"] == "ok"
    # not a tech role -> no, even when the degree fits
    r = ats.master_check(b, "", "Build services.", "UX Designer Intern \u2013 Summer 2027")
    assert r["verdict"] == "no" and r["tech"] is False
    assert ats.master_check(b, "", "", "Data Center Infrastructure Engineer Intern")["tech"] is False
    # curly apostrophe in the preferred list (Amazon Security Engineer)
    r = ats.master_check("Currently working towards a Bachelor's Degree in Computer Science",
                         "Enrolled in a Master\u2019s Degree in Computer Science, with an expected conferral date between October 2027 \u2013 December 2030.",
                         "", "Security Engineer Internship \u2013 2027 (US)")
    assert r["verdict"] == "ok" and r["degree"] == "ms_preferred"


# ---- 2026-12-04 full Amazon audit (docs/amazon-audit.md) --------------------------------------------------------
def test_amazon_title_names_the_level():
    b = "Are enrolled in a Bachelor's degree or above"
    r = ats.master_check(b, "", "", "2027 Frontier AI & Robotics Internship (Undergraduate) - United States")
    assert r["degree"] == "ug_only" and r["verdict"] == "no" and r["quotes"]["degree"].startswith("Title:")
    r = ats.master_check("Are enrolled in a PhD", "", "", "2027 Applied Science Internship - Computer Vision, PhD Student Science Recruiting")
    assert r["degree"] == "phd_only"
    r = ats.master_check("", "", "", "2027 Data Science Internship - United States, PhD or Masters Student")
    assert r["degree"] == "ms_ok" and r["verdict"] != "no"
    assert ats.title_degree("Software Development Engineer Intern")[0] is None


@pytest.mark.parametrize("text,grad", [
    ("Currently working towards a Bachelor's Degree with an expected conferral date between October 2027 – December 2030.", "fits"),
    ("Currently enrolled in a bachelor's degree program with all requirements anticipated to be completed between December 2027 and August 2028.", "fits"),
    ("Currently enrolled in a Bachelor's degree with an expected completion date between December 2027 and August 2028", "fits"),
    ("Currently enrolled in MBA program with anticipated graduation dates between December 1, 2027 and June 30, 2028", "fits"),
    ("Currently enrolled pursuing a Bachelor's degree with a conferral date between December 2026 and August 2027", "misses"),
])
def test_amazon_graduation_window(text, grad):
    assert ats.master_check(text, "", "")["grad"] == grad


def test_amazon_audit_degree_rules():
    ux = "Currently working towards a Master's Degree or above in Human-Centered Interaction, with an expected conferral date between December 2027 – June 2028."
    assert ats.master_check(ux, "", "")["degree"] == "ms_only"
    afrp = ("Currently enrolled in a bachelor's degree program in Accounting (or a dual degree/sub-matriculation master's degree program "
            "completed concurrently with your bachelor's degree at the same institution) with a graduation conferral date between December 2027 and June 2028")
    assert ats.master_check(afrp, "", "")["degree"] == "ug_only"
    ops = ("Currently enrolled in a bachelor's degree program with all requirements anticipated to be completed between December 2027 and August 2028. "
           "Pursuing a Bachelor's degree or above in Industrial, Mechanical, Civil Engineering")
    r = ats.master_check(ops, "", "")
    assert r["degree"] == "mixed" and r["verdict"] == "check"
    # "or above" / "or Master's" right after bachelor's is not a bachelor's-only line
    assert ats.master_check("Are enrolled in a Bachelor's degree or above in Computer Science", "", "")["degree"] == "ms_ok"
    assert ats.tab_tech("Quality Assurance Engineer, Summer US 2027")


def test_openai_ashby_full_list(monkeypatch):
    """OpenAI tab (2026-12-04): Ashby board, intern by type or by title (residency / fellowship / student too),
    'International' is not 'intern', US only, newest first, master's check from the description."""
    def aj(i, title, etype="FullTime", country="United States", loc="San Francisco", pub="2026-12-01T00:00:00Z",
           desc="Pursuing a Bachelor's or Master's degree in Computer Science."):
        return {"id": i, "title": title, "employmentType": etype, "location": loc, "isListed": True,
                "address": {"postalAddress": {"addressCountry": country}}, "secondaryLocations": [],
                "publishedAt": pub, "jobUrl": f"https://jobs.ashbyhq.com/openai/{i}", "department": "Research",
                "descriptionPlain": desc}
    board = {"jobs": [aj("1", "Research Resident"), aj("2", "Applied AI Engineer, International"),
                      aj("3", "Software Engineer", etype="Intern", pub="2026-12-03T00:00:00Z"),
                      aj("4", "Research Intern", country="United Kingdom", loc="London"),
                      aj("5", "Member of Technical Staff")]}
    monkeypatch.setattr(ats, "get_json", lambda url, **k: board)
    rows = ats.fetch_ashby_all("openai", "OpenAI")
    assert [r["id"] for r in rows] == ["3", "1"]
    assert rows[0]["company"] == "OpenAI" and rows[0]["posted"] == rows[0]["updated"]
    assert rows[1]["check"]["degree"] == "ms_ok"


def test_build_writes_full_fns_list(tmp_path):
    out = tmp_path / "site"
    now = 2_000_000_000
    build.run(str(tmp_path / "s.json.gz"), str(out), fetch=_fake_fetch(now, [], []), poll="yes", now=now,
              jd_fetch=lambda u: None, poll_fn=lambda boards: ([], {}), full_fns={"openai": lambda now: []})
    d = json.load(open(out / "openai.json"))
    assert d["jobs"] == [] and d["at"] == now


def test_anthropic_greenhouse_full_list(monkeypatch):
    """Anthropic tab (2026-12-04 audit): Fellows roles count as student roles, US places first, the full-time
    policies the posting says 'do NOT apply to the Fellows Program' are not read, 'not currently able to sponsor
    visas' is shown but does not block, a non-tech workstream is 'no'."""
    jd = ("<p>Fellows program. Candidates must be: Fluent in Python. Visa Sponsorship: We are not currently able to "
          "sponsor visas for fellows.</p><p>The below are Anthropic's policies for full-time roles. These do NOT apply "
          "to the Fellows Program. Minimum education: Bachelor's degree or an equivalent combination.</p>")
    def gj(i, title, loc="London, UK; Remote-Friendly, United States; San Francisco, CA"):
        return {"id": i, "title": title, "location": {"name": loc}, "absolute_url": f"https://gh/{i}",
                "first_published": "2026-04-09T20:28:23-04:00", "updated_at": "2026-12-01T13:29:50-05:00",
                "departments": [{"name": "AI Research"}], "content": jd.replace("<", "&lt;").replace(">", "&gt;")}
    board = {"jobs": [gj(1, "Anthropic Fellows Program, ML Systems & Reinforcement Learning"),
                      gj(2, "Anthropic Fellows Program, The Anthropic Institute (Economics & Policy)"),
                      gj(3, "Research Engineer, Interpretability"), gj(4, "Research Intern", loc="London, UK")]}
    monkeypatch.setattr(ats, "get_json", lambda url, **k: board)
    rows = ats.fetch_greenhouse_all("anthropic", "Anthropic")
    assert [r["id"] for r in rows] == ["1", "2"]
    ml, econ = rows
    assert ml["location"].startswith("Remote-Friendly, United States") and ml["updated"] > ml["posted"]
    assert (ml["check"]["degree"], ml["check"]["verdict"], ml["check"]["no_sponsor"]) == ("unclear", "check", True)
    assert "not currently able to sponsor" in ml["check"]["quotes"]["sponsorship"]
    assert econ["check"]["verdict"] == "no" and econ["check"]["tech"] is False


# ---- 2026-12-04 API publish (scripts/publish.py) ---------------------------------------------------------------
def test_publish_holds_back_bad_files(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("publish", "scripts/publish.py")
    pub = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pub)
    assert pub.verdict("{broken", None)[0] is False
    assert pub.verdict('{"rows": []}', None)[0] is False
    assert pub.verdict('{"jobs": []}', None)[0] is True                       # first publish, nothing live
    assert pub.verdict('{"jobs": []}', {"jobs": [1, 2]})[0] is True           # a short list may empty (OpenAI)
    assert pub.verdict('{"jobs": []}', {"jobs": list(range(104))})[0] is False   # Amazon emptying: held back
    assert pub.verdict('{"jobs": [1]}', {"jobs": list(range(104))})[0] is True
    (tmp_path / "amazon.json").write_text('{"at": 2, "jobs": []}')
    (tmp_path / "google.json").write_text('{"at": 2, "jobs": [{"id": "1"}]}')
    calls = []

    def req(url, token=None, data=None, method="GET"):
        calls.append((method, url.rsplit("/", 1)[1]))
        return 200, json.dumps({"jobs": list(range(50))}).encode()
    out = pub.publish(str(tmp_path), "https://w.dev/", "t", req=req)
    assert ("PUT", "google.json") in calls and ("PUT", "amazon.json") not in calls
    assert "held back" in out["amazon.json"] and "jobs.json" not in out   # only files that were built



def test_publish_skips_unchanged_files(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("publish", "scripts/publish.py")
    pub = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pub)
    live = {"at": 5, "jobs": [{"id": "1"}]}
    (tmp_path / "apple.json").write_text(json.dumps(live))
    (tmp_path / "intel.json").write_text('{"at": 9, "jobs": [{"id": "1"}]}')
    calls = []

    def req(url, token=None, data=None, method="GET"):
        calls.append((method, url.rsplit("/", 1)[1]))
        return 200, json.dumps(live).encode()
    out = pub.publish(str(tmp_path), "https://w.dev", "t", req=req)
    assert ("PUT", "apple.json") not in calls and ("PUT", "intel.json") in calls
    assert out["apple.json"].startswith("unchanged")


def test_greenhouse_places_come_from_offices(monkeypatch):
    def job(i, title, loc, offices):
        return {"id": i, "title": title, "location": {"name": loc}, "offices": offices, "absolute_url": f"u{i}",
                "first_published": "2026-12-01T00:00:00Z", "updated_at": "2026-12-01T00:00:00Z", "content": ""}
    board = {"jobs": [
        job(1, "Software Engineer Intern (2027)", "In-Office", [{"name": "Lisbon, Portugal", "location": "Lisboa, Lisboa, Portugal"}]),
        job(2, "Software Engineer Intern (2027) - Austin, TX", "In-Office", [{"name": "Austin, TX", "location": "Austin, TX, United States"}]),
        job(3, "Software Engineer, Intern", "Bucharest", [{"name": "RO-Bucharest", "location": None}]),
        job(4, "Software Engineer, Intern (Summer)", "San Francisco, Seattle", [{"name": "US", "location": None}]),
        job(5, "High School Internship, Software Engineering", "Seattle", [{"name": "US-SF-HQ", "location": "San Francisco, California, United States"}]),
        job(6, "Product Design New Grad (2027 Start)", "San Francisco, California", []),
    ]}
    monkeypatch.setattr(ats, "get_json", lambda url, **k: board)
    assert sorted(r["id"] for r in ats.fetch_greenhouse_all("x", "X")) == ["2", "4"]


def test_agent_reads_the_newest_queue():
    import importlib.util
    spec = importlib.util.spec_from_file_location("agent_audit", "scripts/agent_audit.py")
    aa = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(aa)
    copies = {"api": {"meta": {"generated": 5}, "jobs": []}, "raw": {"meta": {"generated": 9}, "jobs": [1]},
              "pages": {"meta": {"generated": 1}, "jobs": []}}

    def get(u):
        if u == "down":
            raise OSError("timeout")
        return copies[u]
    assert aa.fetch_queue(["down", "api", "raw", "pages"], get)["meta"]["generated"] == 9
    with pytest.raises(ValueError):
        aa.fetch_queue(["down"], get)


def test_workday_full_list_reads_each_description_once(monkeypatch):
    """NVIDIA tab (2026-12-04): Workday Intern job type + US facet; each description read once and cached;
    a 429 stops reading for this time (rows stay 'not read yet'); non-US pages dropped."""
    monkeypatch.setattr(ats, "FULL_READ_GAP", 0)
    monkeypatch.setattr(ats, "FULL_BACKOFF", 0)
    facets = [{"facetParameter": "workerSubType", "values": [{"id": "INT", "descriptor": "Intern"},
                                                               {"id": "FT", "descriptor": "Regular"}]},
              {"facetParameter": "locationMainGroup", "values": [{"facetParameter": "locationHierarchy1", "descriptor": "Country",
                                                                  "values": [{"id": "US1", "descriptor": "United States of America"}]}]}]
    posts = [{"title": "AI Compiler and Kernel Intern – Summer 2027", "externalPath": "/job/US-TX-Austin/AI-Compiler_JR1",
              "locationsText": "US, TX, Austin", "postedOn": "Posted 9 Days Ago"},
             {"title": "Research Intern, Spatial Intelligence", "externalPath": "/job/Taiwan/RI_JR3",
              "locationsText": "Taipei", "postedOn": "Posted Today"},
             {"title": "Deep Learning Scientist Intern", "externalPath": "/job/US-CA/DL_JR2", "locationsText": "2 Locations",
              "postedOn": "Posted Today"}]
    details = {"JR1": ("Pursuing a BS or MS in Computer Science. ", "United States of America"),
               "JR3": ("Pursuing a degree.", "Taiwan")}
    reads, limited = [], {"on": False}

    def gj(url, body=None, **k):
        if url.endswith("/jobs"):
            assert body is None or body["limit"] == 1 or body["appliedFacets"] == {"workerSubType": ["INT"], "locationHierarchy1": ["US1"]}
            return {"facets": facets, "total": 3, "jobPostings": posts if body["limit"] != 1 else []}
        jr = url.rsplit("_", 1)[1]
        reads.append(jr)
        if limited["on"] or jr not in details:
            raise urllib.error.HTTPError(url, 429, "slow down", None, None)
        jd, country = details[jr]
        return {"jobPostingInfo": {"jobDescription": f"<p>{jd}</p>", "startDate": "2026-11-25",
                                   "location": "US, TX, Austin", "country": {"descriptor": country}}}
    monkeypatch.setattr(ats, "get_json", gj)
    cache = {}
    rows = ats.fetch_workday_all("nvidia.wd5.myworkdayjobs.com|nvidia|Site", "NVIDIA", now=2_000_000_000, cache=cache)
    by = {r["id"]: r for r in rows}
    assert by["JR1"]["check"]["degree"] == "ms_ok" and by["JR1"]["check"]["verdict"] == "ok"
    assert by["JR1"]["posted"] == ats.iso("2026-11-25")
    assert by["JR2"]["check"]["pending"] and by["JR2"]["check"]["verdict"] == "check"   # 429: not read yet
    assert "JR3" not in by                                       # its page says Taiwan: dropped
    n = len(reads)
    rows = ats.fetch_workday_all("nvidia.wd5.myworkdayjobs.com|nvidia|Site", "NVIDIA", now=2_000_000_000, cache=cache)
    assert "JR1" not in reads[n:]                                # cached: not read again


def test_build_reads_big_company_every_n_hours_unless_pending(tmp_path):
    now = 2_000_000_000
    calls = []

    def fn(now, cache=None):
        calls.append(now)
        return [{"url": "u1", "check": {"pending": len(calls) == 1}}]
    fn.every, fn.cached = 6 * 3600, True
    run = lambda t: build.run(str(tmp_path / "s.json.gz"), str(tmp_path / "site"), fetch=_fake_fetch(t, [], []),
                              poll="yes", now=t, jd_fetch=lambda u: None, poll_fn=lambda boards: ([], {}),
                              full_fns={"nvidia": fn})
    run(now)                 # first read: one description pending
    run(now + 1800)          # pending: read again 30 min later
    run(now + 3600)          # all read: not due for 6 h
    run(now + 7 * 3600)      # due
    assert calls == [now, now + 1800, now + 7 * 3600]


def test_apple_full_list_reads_minimum_and_preferred(monkeypatch):
    """Apple tab (2026-12-04): Students: Internships team in the US; the details page keeps the fields under
    jobDetails.jobsData with Minimum / Preferred Qualifications apart; the title's level (Masters / PhD) wins."""
    monkeypatch.setattr(ats, "FULL_READ_GAP", 0)
    def page(data):
        return "<script>window.__staticRouterHydrationData = JSON.parse(" + json.dumps(json.dumps({"loaderData": data})) + ");</script>"
    search = {"search": {"totalRecords": 2, "searchResults": [
        {"id": "1-01", "positionId": "1", "postingTitle": "Applied Data Solutions Program, Internships – Summer 2027",
         "transformedPostingTitle": "ads", "postDateInGMT": "2026-08-27T20:41:24.044Z",
         "locations": [{"city": "Austin", "stateProvince": "Texas"}], "team": {"teamName": "Internships"}},
        {"id": "2-01", "positionId": "2", "postingTitle": "Software PhD Internships", "transformedPostingTitle": "sw",
         "postDateInGMT": "2026-08-01T00:00:00Z", "locations": [{"name": "United States"}]}]}}
    details = {"1-01": {"minimumQualifications": "<p>Pursuing an undergraduate or graduate degree in Computer Science.</p>",
                        "preferredQualifications": "", "description": "Data work.", "postDateInGMT": "2026-08-27T20:41:24.044Z"},
               "2-01": {"minimumQualifications": "Pursuing a PhD.", "preferredQualifications": "", "description": ""}}

    def get_text(url, **k):
        if "/search?" in url:
            return page(search)
        return page({"jobDetails": {"jobsData": details[url.split("/details/")[1].split("/")[0]]}})
    monkeypatch.setattr(ats, "get_text", get_text)
    rows = {r["id"]: r for r in ats.fetch_apple_all("", "Apple", cache={})}
    assert rows["1"]["check"]["verdict"] == "ok" and "undergraduate or graduate" in rows["1"]["check"]["quotes"]["degree"]
    assert rows["1"]["location"] == "Austin, Texas"
    assert rows["2"]["check"]["degree"] == "phd_only"


def test_eightfold_full_list(monkeypatch):
    """Microsoft / Qualcomm / Netflix tabs (2026-12-04): /api/pcsx search (robots.txt allows it) matches loosely,
    so 'Director of Internal Audit' is dropped by the title; US places only; each description read once."""
    monkeypatch.setattr(ats, "FULL_READ_GAP", 0)
    monkeypatch.setattr(ats, "EIGHTFOLD_PAGE_GAP", 0)
    pos = lambda i, name, loc: {"id": i, "name": name, "standardizedLocations": [loc], "postedTs": 1_796_000_000 + i,
                                "positionUrl": f"/careers/job/{i}", "department": "Research"}
    pages = {("intern", 0): [pos(1, "Research Intern - Cryptography", "Redmond, WA, US"),
                             pos(2, "Director of Internal Audit", "Redmond, WA, US"),
                             pos(3, "Software Engineering Intern", "Hyderabad, TS, IN")]}
    reads = []

    def gj(url, **k):
        if "/search?" in url:
            q = url.split("query=")[1].split("&")[0]
            start = int(url.split("start=")[1].split("&")[0])
            ps = pages.get((q, start), [])
            return {"data": {"positions": ps, "count": len(ps)}}
        reads.append(url)
        return {"data": {"jobDescription": "<p>Currently enrolled in a PhD program in computer science.</p>",
                         "postedTs": 1_796_000_001}}
    monkeypatch.setattr(ats, "get_json", gj)
    cache = {}
    rows = ats.fetch_eightfold_all("apply.careers.microsoft.com|microsoft.com", "Microsoft", cache=cache)
    assert [r["id"] for r in rows] == ["1"]
    assert rows[0]["url"] == "https://apply.careers.microsoft.com/careers/job/1"
    assert rows[0]["check"]["degree"] == "phd_only" and rows[0]["check"]["verdict"] == "no"
    ats.fetch_eightfold_all("apply.careers.microsoft.com|microsoft.com", "Microsoft", cache=cache)
    assert len(reads) == 1


def test_build_big_company_reads_share_a_time_budget(tmp_path, monkeypatch):
    """Over FULL_RUN_SECONDS the rest wait for the next run, which starts with them (oldest list first)."""
    monkeypatch.setattr(build, "FULL_RUN_SECONDS", 0)     # the budget is used up after the first big company
    now, calls = 2_000_000_000, []

    def mk(name):
        def fn(now, cache=None):
            calls.append(name)
            return []
        fn.every, fn.cached = 6 * 3600, True
        return fn
    fns = {"a": mk("a"), "b": mk("b")}
    run = lambda t: build.run(str(tmp_path / "s.json.gz"), str(tmp_path / "site"), fetch=_fake_fetch(t, [], []),
                              poll="yes", now=t, jd_fetch=lambda u: None, poll_fn=lambda boards: ([], {}), full_fns=fns)
    ticks = iter(range(10_000))
    monkeypatch.setattr(build, "_clock", lambda: next(ticks))
    run(now)
    run(now + 1800)
    assert calls == ["a", "b"]          # run 1 read a, then the budget was gone; run 2 read b first (never read)



def test_fast_boards_skip_the_budget_and_failed_sites_go_last(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "FULL_RUN_SECONDS", 0)
    now, calls = 2_000_000_000, []

    def mk(name, fast=False, fail=False):
        def fn(now, cache=None):
            calls.append(name)
            if fail:
                raise OSError("429")
            return []
        fn.every, fn.cached, fn.fast = 6 * 3600, True, fast
        return fn
    fns = {"slow1": mk("slow1", fail=True), "slow2": mk("slow2"), "gh1": mk("gh1", True), "gh2": mk("gh2", True)}
    run = lambda t: build.run(str(tmp_path / "s.json.gz"), str(tmp_path / "site"), fetch=_fake_fetch(t, [], []),
                              poll="yes", now=t, jd_fetch=lambda u: None, poll_fn=lambda boards: ([], {}), full_fns=fns)
    ticks = iter(range(10_000))
    monkeypatch.setattr(build, "_clock", lambda: next(ticks))
    run(now)
    assert calls == ["slow1", "gh1", "gh2"]     # budget gone after slow1, but one-request boards still read
    calls.clear()
    run(now + 1800)
    assert calls[0] == "slow2"                  # slow1 failed last run: it goes behind the never-read slow2


@pytest.mark.parametrize("text,degree,citizen", [
    # Microsoft Research interns (2026-12-04): "Doctorate" is PhD
    ("Required Qualifications Currently enrolled in a Doctorate Degree program in Computer Science", "phd_only", "not_required"),
    # Microsoft CTJ - TS: "U.S." inside the clearance sentence, and citizenship verification
    ("The successful candidate must have an active U.S. Government Top Secret Security Clearance.", "unclear", "required"),
    ("Citizenship & Citizenship Verification: This position requires verification of U.S. citizenship.", "unclear", "required"),
    ("Microsoft is an equal opportunity employer, without regard to age, ancestry, citizenship, color.", "unclear", "not_required"),
])
def test_microsoft_audit_rules(text, degree, citizen):
    r = elig.check(text)
    assert (r["labels"]["degree"], r["labels"]["citizenship"]) == (degree, citizen)


def test_jobs_about_the_intern_program_are_not_internships():
    assert ats.STAFF_TITLE.search("Senior Program Manager, Intern Program Innovation")
    assert ats.STAFF_TITLE.search("Business Program Manager, Global Intern Experience & Innovation")
    assert not ats.STAFF_TITLE.search("Program Manager Intern")
    assert ats.tab_tech("Researcher Intern, CoreAI")


def test_ms_phd_title_is_masters_ok():
    assert ats.title_degree("Digital IC Design Engineering Intern - MS/PhD")[0] == "ms_ok"
    assert ats.title_degree("Systems Engineering Intern - MEMS")[0] is None
    assert ats.title_degree("PhD Machine Learning Engineer, Intern")[0] == "phd_only"


def test_oracle_full_list_keeps_us_intern_titles(monkeypatch):
    reqs = [{"Id": "1", "Title": "Systems Engineering Intern - Edge AI", "PrimaryLocation": "Dallas, TX, United States",
             "PrimaryLocationCountry": "US", "PostedDate": "2026-11-30"},
            {"Id": "2", "Title": "Analog IC Design Engineer", "PrimaryLocation": "Dallas, TX, United States",
             "PrimaryLocationCountry": "US", "PostedDate": "2026-11-30"},
            {"Id": "3", "Title": "Software Engineering Intern", "PrimaryLocation": "Ra'anana, Israel",
             "PrimaryLocationCountry": "IL", "PostedDate": "2026-12-04"}]
    monkeypatch.setattr(ats, "_patient_json", lambda url, body=None: {"items": [{"requisitionList": reqs}]})
    monkeypatch.setattr(ats, "get_json", lambda url, **k: {"items": [{"ExternalQualificationsStr":
                        "Currently pursuing a Master's degree in Electrical Engineering"}]})
    monkeypatch.setattr(ats.time, "sleep", lambda s: None)
    rows = ats.fetch_oracle_all("h|CX", "Texas Instruments", cache={})
    assert [r["id"] for r in rows] == ["1"] and rows[0]["check"]["degree"] == "ms_only"


def test_jibe_full_list_reads_inline_descriptions(monkeypatch):
    jobs = [{"data": {"req_id": "7", "slug": "7", "title": "Software Engineering Intern", "country_code": "US",
                      "full_location": "Austin, Texas", "posted_date": "2026-11-01T00:00:00+0000",
                      "description": "Pursuing a Master's degree in Computer Science", "categories": [{"name": "Engineering"}]}},
            {"data": {"req_id": "8", "title": "Software Engineering Intern", "country_code": "SG"}},
            {"data": {"req_id": "9", "title": "University Relations Recruiter (Contract)", "country_code": "US"}}]
    monkeypatch.setattr(ats, "_patient_json", lambda url, body=None: {"jobs": jobs, "totalCount": 3})
    monkeypatch.setattr(ats.time, "sleep", lambda s: None)
    rows = ats.fetch_jibe_all("careers.amd.com", "AMD")
    assert [r["id"] for r in rows] == ["7"] and rows[0]["url"].endswith("/careers-home/jobs/7")
    assert rows[0]["posted"] == ats.iso("2026-11-01T00:00:00+00:00")


@pytest.mark.parametrize("place,ma", [
    ("Boston, MA", True), ("US-MA-Boston", True), ("Cambridge, Massachusetts, United States", True),
    ("Waltham (In-Office)", True), ("Austin, TX · Boston, MA", True), ("Andover, MA", True),
    ("Cambridge, UK", False), ("Cambridge, ON", False), ("Lexington, KY", False), ("Bedford, NH", False),
    ("Somerville, NJ", False), ("Remote", False), ("Casablanca, MA, Morocco", False), ("Andover", False),
])
def test_is_ma(place, ma):
    assert classify.is_ma(place) is ma


def test_places_put_massachusetts_first():
    assert ats.order_places(["London, UK", "Austin, TX", "Boston, MA"]) == ["Boston, MA", "Austin, TX", "London, UK"]


def test_lever_full_list(monkeypatch):
    posts = [{"id": "a", "text": "Software Engineering Co-op", "hostedUrl": "https://jobs.lever.co/x/a", "createdAt": 1796000000000,
              "country": "US", "categories": {"commitment": "Co-op", "allLocations": ["Boston, MA"], "team": "Eng"},
              "descriptionPlain": "Pursuing a Master's degree in Computer Science", "lists": []},
             {"id": "b", "text": "Account Executive", "hostedUrl": "u", "categories": {"commitment": "Full-time"}, "lists": []}]
    monkeypatch.setattr(ats, "get_json", lambda url, **k: posts)
    rows = ats.fetch_lever_all("x", "X")
    assert [r["id"] for r in rows] == ["a"] and rows[0]["kind"] == "co-op" and rows[0]["check"]["degree"] == "ms_only"


def _feeds(monkeypatch, pages):
    monkeypatch.setattr(ats, "FULL_READ_GAP", 0)
    monkeypatch.setattr(ats, "get_json", lambda url, **k: next(v for key, v in pages.items() if key in url))


def test_workable_full_list(monkeypatch):
    _feeds(monkeypatch, {
        "/v2/accounts/x/jobs/A1": {"description": "<p>Pursuing a Master's degree in Computer Science</p>", "published": "2026-11-20T00:00:00Z"},
        "/v1/widget/accounts/x": {"jobs": [
            {"title": "Machine Learning Intern", "shortcode": "A1", "url": "https://apply.workable.com/j/A1", "published_on": "2026-11-20",
             "department": "R&D", "locations": [{"city": "Watertown", "region": "Massachusetts", "countryCode": "US"}]},
            {"title": "Senior Engineer", "shortcode": "B2", "locations": [{"city": "Boston", "region": "Massachusetts", "countryCode": "US"}]},
            {"title": "Software Intern", "shortcode": "C3", "locations": [{"city": "Berlin", "region": "", "countryCode": "DE"}]}]}})
    rows = ats.fetch_workable_all("x", "X", cache={})
    assert [r["id"] for r in rows] == ["A1"] and rows[0]["location"] == "Watertown, Massachusetts"
    assert rows[0]["check"]["degree"] == "ms_only" and classify.is_ma(rows[0]["location"])


def test_bamboohr_full_list(monkeypatch):
    _feeds(monkeypatch, {
        "/careers/7/detail": {"result": {"jobOpening": {"description": "<p>Master's students in Data Science</p>", "datePosted": "2026-11-01"}}},
        "/careers/list": {"result": [
            {"id": "7", "jobOpeningName": "Data Science Co-op", "employmentStatusLabel": "Intern", "departmentLabel": "None",
             "location": {"city": "Bedford", "state": "Massachusetts"}, "atsLocation": {"country": "United States"}},
            {"id": "8", "jobOpeningName": "Join our Talent Community", "location": {"city": "Boston", "state": "Massachusetts"}, "atsLocation": {}}]}})
    rows = ats.fetch_bamboohr_all("y", "Y", cache={})
    assert [r["id"] for r in rows] == ["7"] and rows[0]["kind"] == "co-op" and rows[0]["url"] == "https://y.bamboohr.com/careers/7"
    assert rows[0]["posted"] and rows[0]["category"] == ""


def test_rippling_full_list(monkeypatch):
    page = ('<script id="__NEXT_DATA__" type="application/json">{"props": {"pageProps": {"apiData": {"jobPost": '
            '{"description": {"role": "<p>Open to master\'s students</p>"}, "createdOn": "2026-11-03T12:43:03-08:00"}}}}}</script>')
    _feeds(monkeypatch, {"/board/z/jobs": {"items": [
        {"id": "u1", "name": "Robotics Software Intern", "url": "https://ats.rippling.com/z/jobs/u1",
         "locations": [{"name": "Devens, MA", "countryCode": "US"}], "department": {"name": "Eng"}},
        {"id": "u2", "name": "Facility Manager", "url": "x", "locations": [{"name": "Devens, MA", "countryCode": "US"}]}], "totalPages": 1}})
    monkeypatch.setattr(ats, "get_text", lambda url, **k: page)
    rows = ats.fetch_rippling_all("z", "Z", cache={})
    assert [r["id"] for r in rows] == ["u1"] and rows[0]["posted"] and not rows[0]["check"].get("pending")


def test_feed_description_gone_stays_pending(monkeypatch):
    def gone(url, **k):
        raise ats.Gone(url)
    monkeypatch.setattr(ats, "FULL_READ_GAP", 0)
    monkeypatch.setattr(ats, "get_text", gone)
    monkeypatch.setattr(ats, "get_json", lambda url, **k: {"items": [{"id": "u1", "name": "SWE Intern", "url": "https://r/u1",
                                                                       "locations": [{"name": "Boston, MA", "countryCode": "US"}]}]})
    rows = ats.fetch_rippling_all("z", "Z", cache={})
    assert len(rows) == 1 and rows[0]["check"]["pending"]


def test_boston_keeps_only_massachusetts_roles(monkeypatch):
    rows = [{"title": "SWE Intern", "location": "Boston, MA", "url": "1"}, {"title": "SWE Intern", "location": "Austin, TX", "url": "2"}]
    seen = {}

    def fake(token, company, now=None, cache=None, **kw):
        seen.update(kw)
        return rows
    monkeypatch.setitem(ats.FULL_FETCH, "workday", fake)
    assert [r["url"] for r in ats.fetch_boston("workday", "t", "X")] == ["1"]
    assert seen.get("keep_place") is classify.is_ma        # big sites skip non-MA descriptions before reading


def test_boston_file_lists_every_company(monkeypatch):
    from radar import build
    monkeypatch.setattr(ats, "BOSTON_BOARDS", {"hubspot": ("greenhouse", "hubspot", "HubSpot", 2),
                                               "quiet": ("lever", "quiet", "Quiet Co", 2)})
    state = {"amazon_all": {"at": 5, "jobs": [{"title": "a", "location": "North Reading, Massachusetts, USA", "url": "x"},
                                              {"title": "b", "location": "Seattle, WA", "url": "y"}]},
             "bos-hubspot_all": {"at": 6, "jobs": [{"title": "c", "location": "Cambridge, MA", "url": "z"}]}}
    b = build.boston_file(state, 9)
    assert {c["key"]: c["n"] for c in b["companies"]} == {"amazon": 1, "hubspot": 1, "quiet": 0}
    assert sorted(j["co"] for j in b["jobs"]) == ["amazon", "hubspot"]


def test_boston_file_lists_a_company_on_both_lists_once(monkeypatch):
    """Lightmatter is a full-list company and a Boston board (same key): the Boston tab shows its roles once."""
    from radar import build
    monkeypatch.setattr(ats, "BOSTON_BOARDS", {"lightmatter": ("greenhouse", "lightmatter", "Lightmatter", 2)})
    job = {"title": "Photonics Intern", "location": "Boston, MA", "url": "u"}
    state = {"lightmatter_all": {"at": 5, "jobs": [job]}, "bos-lightmatter_all": {"at": 6, "jobs": [job]}}
    b = build.boston_file(state, 9)
    assert [(c["key"], c["n"]) for c in b["companies"]] == [("lightmatter", 1)]
    assert len(b["jobs"]) == 1 and "big" not in b["companies"][0]


def test_full_boards_are_on_the_companies_page():
    """Every full-list company has a card (and a category) on the Companies page."""
    import pathlib
    js = (pathlib.Path(__file__).parent.parent / "site" / "companies.js").read_text()
    for k in ats.FULL_BOARDS:
        assert f'["{k}", ' in js, k
        assert re.search(rf'(^|[\s{{,"]){re.escape(k)}"?: \["', js, re.M), f"{k} has no category"
