"""Milestone 2: sources against recorded responses, deduplication, the online
run, the Unsure recheck, and the exit warning. No live network anywhere."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import db, discovery, geo, jobs, search, specs
from app.search import brave
from app.sources import adzuna, company, feeds

from .conftest import FIXTURES, FakeResponse

GH = "https://boards-api.greenhouse.io/v1/boards/gitlab/jobs"
ADZ = "https://api.adzuna.com/v1/api/jobs/us/search/1"


def load(name):
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture(autouse=True)
def no_map_lookups(monkeypatch):
    monkeypatch.setattr(geo, "geocode", lambda place, **k: None)


def prefs(titles=("Technology Analyst",), companies=(), areas=()):
    specs.save_preferences({"titles": list(titles), "companies": list(companies),
                            "areas": list(areas), "income": 100000})


def stored():
    with db.connect() as con:
        return [dict(r) for r in con.execute("SELECT * FROM jobs ORDER BY id")]


# ---- parsers, against recorded responses -------------------------------------

def test_adzuna_parse_marks_estimated_salaries_and_strips_markup():
    a, b = adzuna.parse(load("adzuna_search.json"))
    assert a["title"] == "Data Analyst" and a["company"] == "Acme Corp"
    assert a["location"] == "Austin, Travis County" and a["lat"] == 30.2672
    assert a["salary_is_estimated"] is True and a["salary_min"] == 90000
    assert b["salary_is_estimated"] is False and b["salary_min"] is None
    assert a["url"].startswith("https://www.adzuna.com/land/ad/")


def test_adzuna_keys_are_sent_but_never_cached(monkeypatch, web):
    monkeypatch.setenv("ADZUNA_APP_ID", "my-id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "my-secret")
    web.add(ADZ, load("adzuna_search.json"))
    assert len(adzuna.search("data analyst", "Austin, TX")) == 2
    assert "app_key=my-secret" in web.calls[0] and "what=data+analyst" in web.calls[0]
    with db.connect() as con:
        cached = [r["url"] for r in con.execute("SELECT url FROM page_cache")]
    assert cached and not any("my-secret" in u or "my-id" in u for u in cached)


def test_adzuna_without_keys_is_simply_off(web):
    assert adzuna.search("data analyst") == [] and web.calls == []


def test_brave_parse_and_request(monkeypatch):
    seen = {}

    def get(url, headers=None, timeout=None, follow_redirects=None):
        seen.update(url=url, headers=headers)
        return FakeResponse(200, load("brave_search.json"))
    monkeypatch.setattr(httpx, "get", get)
    out = brave.BraveSearch("k-123").search('"Initech" careers jobs', 5)
    assert out[0] == {"title": "Careers at Initech", "url": "https://www.initech.test/careers",
                      "snippet": "Join Initech. See open roles."}
    assert seen["headers"]["X-Subscription-Token"] == "k-123"
    assert seen["url"].startswith("https://api.search.brave.com/res/v1/web/search?q=")


def test_search_provider_is_off_without_a_key_and_stubs_are_not_offered(monkeypatch):
    p, why = search.provider()
    assert p is None and "BRAVE_API_KEY" in why
    monkeypatch.setenv("SEARCH_PROVIDER", "serper")
    monkeypatch.setenv("SERPER_API_KEY", "x")
    p, why = search.provider()
    assert p is None and "not built" in why


def test_greenhouse_parse_recorded_feed():
    out = feeds.parse_greenhouse(load("greenhouse_gitlab.json"), "Gitlab")
    assert [j["title"] for j in out][0] == "People Technology Analyst - Workday"
    j = out[0]
    assert j["company"] == "GitLab" and j["location"] == "Remote, United States"
    assert j["url"].startswith("https://job-boards.greenhouse.io/gitlab/jobs/")
    assert j["description"].startswith("GitLab is") and "<" not in j["description"][:200]


def test_lever_parse_recorded_feed():
    out = feeds.parse_lever(load("lever_palantir.json"), "Palantir")
    assert [j["title"] for j in out] == ["Compliance Analyst",
                                         "Backend Software Engineer - Application Development",
                                         "International Tax Manager"]
    assert out[0]["location"] == "Washington, D.C." and len(out[0]["description"]) > 500
    assert out[0]["url"].startswith("https://jobs.lever.co/palantir/")


def test_ashby_parse_recorded_feed_reads_yearly_salary():
    out = feeds.parse_ashby(load("ashby_ramp.json"), "Ramp")
    assert out[0]["title"] == "HRIS Analyst (Workday)"
    assert (out[0]["salary_min"], out[0]["salary_max"]) == (110000, 155000)
    assert out[0]["salary_is_estimated"] is False and out[0]["url"].startswith("https://jobs.ashbyhq.com/ramp/")


def test_detect_board_links():
    assert feeds.detect("https://job-boards.greenhouse.io/gitlab/jobs/1") == ("greenhouse", "gitlab")
    assert feeds.detect('<iframe src="https://boards.greenhouse.io/embed/job_board?for=acme">') == ("greenhouse", "acme")
    assert feeds.detect("see https://jobs.lever.co/palantir/abc") == ("lever", "palantir")
    assert feeds.detect("https://jobs.ashbyhq.com/ramp") == ("ashby", "ramp")
    assert feeds.detect("https://example.com/careers") is None


def test_guess_prefers_the_board_with_the_most_postings(web):
    one = load("greenhouse_gitlab.json")
    one = {"jobs": [{**one["jobs"][0], "company_name": "Ramp"}]}
    web.add("https://boards-api.greenhouse.io/v1/boards/ramp/jobs", one)     # stale leftover
    web.add("https://api.ashbyhq.com/posting-api/job-board/ramp", load("ashby_ramp.json"))
    assert feeds.guess("Ramp") == ("ashby", "ramp")
    assert feeds.guess("Some Other Co") is None


def test_job_locations_are_looked_up_worldwide(monkeypatch):
    seen = []
    monkeypatch.setattr(geo, "geocode", lambda place, **k: seen.append((place, k)) or None)
    prefs()
    jobs.ingest({**OWN, "location": "Warsaw, Poland"})
    assert seen == [("Warsaw, Poland", {"restrict": False})]


# ---- deduplication (SPEC section 6) ------------------------------------------

AGG = {"source": "adzuna", "company": "Acme Corp", "title": "Data Analyst",
       "location": "Austin, Travis County", "description": "short snippet",
       "url": "https://www.adzuna.com/land/ad/1", "salary_min": 90000, "salary_max": 110000,
       "salary_is_estimated": True}
OWN = {"source": "greenhouse", "company": "Acme", "title": "Data Analyst",
       "location": "Austin, TX", "description": "the full description " * 20,
       "url": "https://job-boards.greenhouse.io/acme/jobs/1"}


@pytest.mark.parametrize("order", [(AGG, OWN), (OWN, AGG)])
def test_same_posting_from_two_sources_merges(order):
    prefs()
    (id1, new1), (id2, new2) = jobs.ingest(dict(order[0])), jobs.ingest(dict(order[1]))
    assert id1 == id2 and new1 and not new2
    (row,) = stored()
    assert row["url"] == OWN["url"] and row["source"] == "greenhouse"   # employer's own link
    assert row["description"] == OWN["description"].strip()            # fullest description
    assert row["salary_min"] == 90000 and row["salary_is_estimated"] == 1


def test_different_city_or_title_is_a_different_posting():
    prefs()
    jobs.ingest(dict(OWN))
    jobs.ingest({**OWN, "location": "Remote"})
    jobs.ingest({**OWN, "title": "Senior Data Analyst"})
    assert len(stored()) == 3


def test_discarded_posting_never_resurfaces_from_another_source():
    prefs()
    job_id, _ = jobs.ingest(dict(AGG))
    jobs.set_status(job_id, "discarded")
    assert jobs.ingest(dict(OWN)) == (None, False)
    (row,) = stored()
    assert row["status"] == "discarded" and row["source"] == "adzuna"


# ---- the online run ----------------------------------------------------------

def test_run_merges_adzuna_and_a_guessed_company_feed(monkeypatch, web):
    monkeypatch.setenv("ADZUNA_APP_ID", "i")
    monkeypatch.setenv("ADZUNA_APP_KEY", "k")
    prefs(titles=["Technology Analyst"], companies=["GitLab"])
    web.add(ADZ, load("adzuna_search.json"))
    web.add(GH, load("greenhouse_gitlab.json"))
    assert discovery.start(background=False) is True
    st = discovery.status()
    assert st["running"] is False and st["finished"] and st["done"] == st["total"] == 3
    rows = stored()
    # Two from Adzuna; from the feed only the title close to a preferred title.
    assert sorted(r["title"] for r in rows) == ["Data Analyst",
                                                "People Technology Analyst - Workday",
                                                "Senior Data Analyst"]
    assert st["new"] == 3 and all(r["status"] == "new" and r["total"] is not None for r in rows)
    gitlab = company.get_row("gitlab")
    assert gitlab["feed_type"] == "greenhouse" and gitlab["feed_token"] == "gitlab"
    assert any("Web search is off" in n for n in st["notes"])
    assert not any("linkedin" in u or "indeed" in u for u in web.calls)

    # A second run finds the same postings and reports nothing new.
    discovery.start(background=False)
    assert discovery.status()["new"] == 0 and len(stored()) == 3


def test_run_without_any_keys_still_checks_companies(web):
    prefs(companies=["GitLab"])
    web.add(GH, load("greenhouse_gitlab.json"))
    discovery.start(background=False)
    st = discovery.status()
    assert st["new"] == 1 and any("Adzuna is off" in n for n in st["notes"])


def test_run_survives_every_source_failing(monkeypatch, web):
    monkeypatch.setenv("ADZUNA_APP_ID", "i")
    monkeypatch.setenv("ADZUNA_APP_KEY", "k")
    prefs(companies=["Nowhere Corp"])
    discovery.start(background=False)                 # every request is a 404
    st = discovery.status()
    assert st["running"] is False and st["new"] == 0
    assert any("Adzuna could not be reached" in n for n in st["notes"])
    assert any("Nowhere Corp" in n for n in st["notes"])
    assert company.get_row("Nowhere Corp")["feed_type"] == "none"


class FakeSearcher:
    def __init__(self, results):
        self.results, self.queries = results, []

    def search(self, query, n=10):
        self.queries.append(query)
        return self.results


def test_company_found_through_search_and_blocked_sites_are_never_fetched(web):
    results = brave.parse(load("brave_search.json"))
    web.add("https://api.lever.co/v0/postings/initech", load("lever_palantir.json"))
    row = company.resolve("Initech", FakeSearcher(results))
    assert (row["feed_type"], row["feed_token"]) == ("lever", "initech")
    assert not any("linkedin.com" in u for u in web.calls)
    assert company.blocked("https://www.linkedin.com/jobs/1") and company.blocked("https://indeed.com/x")
    assert company.blocked("https://www.google.com/search?q=x") and not company.blocked("https://acme.com/jobs")


def test_fallback_keeps_only_postings_that_still_show_the_job(web):
    live = "https://initech.test/jobs/42"
    stale = "https://initech.test/jobs/7"
    s = FakeSearcher([
        {"title": "x", "url": "https://www.linkedin.com/jobs/view/1", "snippet": ""},
        {"title": "Old role - Initech", "url": stale, "snippet": ""},
        {"title": "Data Analyst - Initech Careers", "url": live, "snippet": ""}])
    web.add(stale, "<html><body>Initech: this position has been filled.</body></html>")
    web.add(live, "<html><body><h1>Data Analyst</h1><p>Initech is hiring in Austin.</p></body></html>")
    out = company.fallback("Initech", ["Data Analyst"], s)
    assert s.queries == ['"Initech" "Data Analyst" careers']
    assert [(j["source"], j["title"], j["url"]) for j in out] == [("search", "Data Analyst", live)]
    assert not any("linkedin" in u for u in web.calls)


def test_a_web_search_hit_is_embedded_once(web, monkeypatch):
    """The fallback embeds the page to compare it with the example descriptions;
    storing the job reuses that vector instead of embedding the text again."""
    from app import embeddings, jobs, specs
    specs.add_example("Data Analyst at a software company in Austin, building dashboards")
    live = "https://initech.test/jobs/42"
    web.add(live, "<html><body><h1>Data Analyst</h1><p>Initech is hiring a Data Analyst "
                  "in Austin to build dashboards.</p></body></html>")
    s = FakeSearcher([{"title": "Data Analyst - Initech Careers", "url": live, "snippet": ""}])
    embedded = []
    real = embeddings.embed_long
    monkeypatch.setattr(embeddings, "embed_long", lambda t: embedded.append(t) or real(t))
    out = company.fallback("Initech", ["Data Analyst"], s, example_vecs=specs.example_vectors())
    assert len(out) == 1 and out[0]["_embedding"] is not None and len(embedded) == 1
    out[0]["description"] = "  " + out[0]["description"] + "\n"     # trimmed by ingest: same words
    job_id, new = jobs.ingest(out[0], ctx=jobs.context())
    assert new and len(embedded) == 1                                  # no second pass
    row = jobs.get(job_id)
    assert row["description"] == out[0]["description"].strip()
    # Changed words mean a stale vector, so the text is embedded again.
    jobs.ingest({**out[0], "description": out[0]["description"] + " Hybrid, 3 days a week."},
                ctx=jobs.context())
    assert len(embedded) == 2


def test_careers_page_listings_drop_what_the_llm_invents(web):
    url = "https://initech.test/careers"
    web.add(url, '<html><body><a href="/jobs/1">Data Analyst</a> Austin'
                 '<a href="/jobs/2">Office Manager</a></body></html>')

    class LLM:
        def complete(self, system, prompt, json_schema=None):
            assert "<https://initech.test/jobs/1>" in prompt
            return {"jobs": [
                {"title": "Data Analyst", "location": "Austin", "url": "https://initech.test/jobs/1"},
                {"title": "Office Manager", "url": "https://elsewhere.test/made-up"},
                {"title": "Chief Vibes Officer", "url": "https://initech.test/jobs/9"}]}
    out = company.page_listings("Initech", url, LLM())
    assert [(j["title"], j["url"]) for j in out] == [
        ("Data Analyst", "https://initech.test/jobs/1"), ("Office Manager", url)]


# ---- Unsure bucket recheck (SPEC 7.1) ----------------------------------------

def test_recheck_marks_feed_jobs_open_or_not_found_and_never_removes_them(web):
    prefs(companies=["GitLab"])
    feed = load("greenhouse_gitlab.json")
    web.add(GH, feed)
    discovery.start(background=False)
    (row,) = stored()
    jobs.set_status(row["id"], "unsure")

    assert discovery.recheck_unsure() == 1
    j = jobs.get(row["id"])
    assert j["availability"] == "open" and j["last_checked"]

    web.add(GH, {"jobs": feed["jobs"][1:]})           # the posting has left the feed
    discovery.recheck_unsure()
    j = jobs.list_jobs("unsure")[0]
    assert j["availability"] == "not_found" and j["status"] == "unsure"
    assert j["search_query"] == '"GitLab" "People Technology Analyst - Workday" careers'
    assert j["careers_url"] == "https://job-boards.greenhouse.io/gitlab"

    web.add(GH, "boom", status=500)                   # a site problem is not a removal
    discovery.recheck_unsure()
    assert jobs.list_jobs("unsure")[0]["availability"] == "not_found"


def test_recheck_by_posting_page(web):
    prefs()
    url = "https://initech.test/jobs/42"
    job_id, _ = jobs.ingest({"title": "Data Analyst", "company": "Initech", "location": "",
                             "description": "x", "url": url}, source="manual")
    nolink, _ = jobs.ingest({"title": "Other", "company": "Initech", "description": "x"}, source="manual")
    jobs.set_status(job_id, "unsure")
    jobs.set_status(nolink, "unsure")
    web.add(url, "<h1>Data Analyst</h1> at Initech")
    discovery.recheck_unsure()
    assert jobs.get(job_id)["availability"] == "open"
    assert jobs.get(nolink)["availability"] is None       # nothing to check against
    web.add(url, "<h1>Page not found</h1>")
    discovery.recheck_unsure()
    assert jobs.get(job_id)["availability"] == "not_found"


# ---- seen tracking and the exit warning --------------------------------------

@pytest.fixture
def client(monkeypatch):
    from app import main
    monkeypatch.setattr(main.os, "kill", lambda *a: None)   # do not stop the test run
    return TestClient(main.app)


def test_undecided_openings_carry_over_unless_exit_is_confirmed(client):
    prefs()
    a, _ = jobs.ingest(dict(OWN))
    b, _ = jobs.ingest({**OWN, "title": "Other Role"})
    assert client.get("/api/discover").json()["undecided"] == 0     # not shown yet
    shown = client.get("/api/jobs?view=today").json()
    assert len(shown) == 2 and not shown[0]["carried_over"]
    assert client.get("/api/discover").json()["undecided"] == 2
    client.post(f"/api/jobs/{a}/status", json={"status": "unsure"})
    assert client.get("/api/discover").json()["undecided"] == 1

    # Quit without the warning having been answered: nothing is discarded.
    assert client.post("/api/quit", json={}).json()["discarded"] == 0
    assert jobs.get(b)["status"] == "new"
    # "Exit anyway": the undecided one is discarded; the Unsure one is kept.
    assert client.post("/api/quit", json={"discard": True}).json()["discarded"] == 1
    assert jobs.get(b)["status"] == "discarded" and jobs.get(a)["status"] == "unsure"


def test_search_again_endpoint_reports_progress(client, web, monkeypatch):
    prefs(companies=["GitLab"])
    web.add(GH, load("greenhouse_gitlab.json"))
    monkeypatch.setattr(discovery.threading, "Thread", lambda target, args, daemon: type(
        "T", (), {"start": lambda self: target(*args)})())
    r = client.post("/api/discover").json()
    assert r["began"] is True
    st = client.get("/api/discover").json()
    assert st["running"] is False and st["new"] == 1 and st["undecided"] == 0


# ---- the Stop button -----------------------------------------------------------

def test_stop_ends_the_search_and_keeps_what_was_found(monkeypatch, web):
    monkeypatch.setenv("ADZUNA_APP_ID", "i")
    monkeypatch.setenv("ADZUNA_APP_KEY", "k")
    prefs(titles=["Technology Analyst"], companies=["GitLab"])
    web.add(ADZ, load("adzuna_search.json"))
    web.add(GH, load("greenhouse_gitlab.json"))
    real = jobs.ingest
    stored_before_stop = []

    def ingest_then_stop(job, **kw):          # the user presses Stop after the first job
        out = real(job, **kw)
        stored_before_stop.append(out[0])
        assert discovery.stop() is True
        assert discovery.status()["stopping"] is True
        return out
    monkeypatch.setattr(jobs, "ingest", ingest_then_stop)
    discovery.start(background=False)
    st = discovery.status()
    assert st["running"] is False and st["stopped"] is True and st["stopping"] is False
    assert len(stored_before_stop) == 1 and len(stored()) == 1     # kept, and nothing after it
    assert not any(u.startswith(GH) for u in web.calls)            # the company step never ran
    assert any("You stopped this search" in n for n in st["notes"])
    assert db.get_state("last_discovery") is None

    # The next search is a normal, complete one.
    monkeypatch.setattr(jobs, "ingest", real)
    discovery.start(background=False)
    st = discovery.status()
    assert st["stopped"] is False and st["done"] == st["total"] and len(stored()) == 3


def test_stop_with_nothing_running_does_nothing():
    from app.main import app
    r = TestClient(app).post("/api/discover/stop").json()
    assert r["stopping"] is False and r["running"] is False
    # a stale Stop must not cut the next search short, nor block other page reads
    discovery._stop.set()
    discovery._check_stop()


def test_stop_interrupts_between_page_requests(web):
    """A stop lands before the next request, even inside one long step."""
    import threading
    from app import fetch
    prefs()
    discovery._run_thread = threading.get_ident()
    discovery._stop.set()
    try:
        with pytest.raises(discovery.Stopped):
            fetch.get("https://example.com/page")
    finally:
        discovery._run_thread = None
        discovery._stop.clear()
    assert web.calls == []
