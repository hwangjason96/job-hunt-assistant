"""Nothing runs at start: each search begins with its own button. Also the
careers pages set by hand in sources.yaml."""
import importlib
import json

from fastapi.testclient import TestClient

from app import config, db, discovery, jobs, people, specs
from app.sources import company as companies

from .conftest import FIXTURES
from .test_people import GITHUB, MESSAGE, PROFILE, TEAM, TEAM_REPLY, FakeLLM, FakeSearch


def test_starting_the_app_searches_nothing_and_loads_no_model(monkeypatch, web):
    """Even with setup complete and autorun not switched off."""
    monkeypatch.delenv("JHA_NO_AUTORUN", raising=False)
    db.set_state("setup_complete", "1")
    db.set_state("llm_model", "some-model")
    started, loaded = [], []
    monkeypatch.setattr(discovery, "start", lambda *a, **k: started.append((a, k)) or True)
    from app import embeddings, main
    monkeypatch.setattr(embeddings.get(), "ensure_in_background", lambda: loaded.append(1), raising=False)
    importlib.reload(main)
    main._shutdown = lambda: None
    c = TestClient(main.app)
    assert c.get("/api/state").json()["setup_complete"]
    c.get("/api/jobs?view=today"), c.get("/api/people"), c.get("/api/discover"), c.get("/api/labor")
    assert started == [] and loaded == [] and web.calls == []


def test_search_jobs_and_search_people_are_separate(monkeypatch):
    from app import main
    calls = []
    monkeypatch.setattr(discovery, "start", lambda **k: calls.append(k) or True)
    monkeypatch.setattr(main, "_unsure_rechecked", False)
    c = TestClient(main.app)
    assert c.post("/api/discover", json={"what": "people"}).json()["began"]
    c.post("/api/discover", json={"what": "jobs"})
    c.post("/api/discover", json={"what": "jobs"})
    c.post("/api/discover")                                    # no body: a job search
    assert calls == [{"recheck": False, "what": "people"},
                     {"recheck": True, "what": "jobs"},        # the session's first job search
                     {"recheck": False, "what": "jobs"}, {"recheck": False, "what": "jobs"}]


def test_a_people_search_reads_no_job_source(web, monkeypatch):
    monkeypatch.setenv("BRAVE_API_KEY", "b")
    monkeypatch.setenv("ADZUNA_APP_ID", "i")
    monkeypatch.setenv("ADZUNA_APP_KEY", "k")
    specs.save_preferences({"titles": ["Data Analyst"], "companies": ["Initech"], "areas": [], "income": 1})
    companies.save_row("Initech", feed_type="page", careers_url="https://careers.initech.test/jobs")
    web.add("https://initech.test/robots.txt", "")
    web.add("https://initech.test/team", TEAM)
    web.add("https://danareyes.test/robots.txt", "")
    web.add("https://danareyes.test", PROFILE and (FIXTURES / "personal_site_dana.html").read_text())
    web.add("https://api.github.com/users/danareyes", GITHUB)
    web.add("https://api.search.brave.com", {"web": {"results": []}})
    monkeypatch.setattr(discovery, "_llm_or_none", lambda: FakeLLM(TEAM_REPLY, PROFILE, MESSAGE))
    web.calls.clear()
    assert discovery.start(background=False, what="people")
    st = discovery.status()
    assert st["what"] == "people" and st["people_new"] == 1 and st["done"] == st["total"] == 1
    assert st["found"] == 0 and jobs.list_jobs("history") == []
    assert not any("adzuna" in u for u in web.calls)
    assert [p["name"] for p in people.list_people("new")] == ["Dana Reyes"]


def test_a_job_search_looks_for_no_people(web, monkeypatch):
    monkeypatch.setenv("BRAVE_API_KEY", "b")
    specs.save_preferences({"titles": ["Data Analyst"], "companies": ["Initech"], "areas": [], "income": 1})
    ran = []
    monkeypatch.setattr(people, "run", lambda *a, **k: ran.append(1) or 0)
    web.add("https://api.search.brave.com", {"web": {"results": []}})
    assert discovery.start(background=False)
    assert ran == [] and not any("github" in u for u in web.calls)
    assert discovery.status()["what"] == "jobs"


def test_people_search_without_web_search_says_why():
    specs.save_preferences({"titles": ["Data Analyst"], "companies": ["Initech"], "areas": [], "income": 1})
    discovery.start(background=False, what="people")
    notes = discovery.status()["notes"]
    assert notes[0] == "Web search is off: no BRAVE_API_KEY is saved."


# ---- careers pages set by hand -----------------------------------------------------

def sources_with(monkeypatch, table):
    real = config.sources()
    monkeypatch.setattr(config, "sources", lambda: {**real, "careers_pages": table})


def test_alphabet_is_skipped_as_shipped():
    assert companies.override("alphabet") == "skip" and companies.override("Apple") is None


def test_a_skipped_company_is_never_searched_for_and_loses_its_wrong_page(web, monkeypatch):
    sources_with(monkeypatch, {"Alphabet": "skip"})
    companies.save_row("Alphabet", feed_type="page", careers_url="https://www.alphabet.com/en-ww/career.html",
                       team_page_url="https://www.alphabet.com/en-ch/about-us/team.html")
    s = FakeSearch({"Alphabet": [{"title": "Alphabet careers", "url": "https://www.alphabet.com/career", "snippet": ""}]})
    row = companies.resolve("Alphabet", s)
    assert row["feed_type"] == "skip" and row["careers_url"] is None and row["team_page_url"] is None
    assert s.queries == [] and web.calls == []
    assert people.team_page("Alphabet", s) is None and s.queries == []


def test_a_skipped_company_in_a_job_search_is_explained(web, monkeypatch):
    sources_with(monkeypatch, {"Alphabet": "skip"})
    specs.save_preferences({"titles": ["Data Analyst"], "companies": ["Alphabet"], "areas": [], "income": 1})
    discovery.start(background=False)
    assert any("Alphabet: its careers page is not checked directly" in n for n in discovery.status()["notes"])
    assert web.calls == []


def test_a_careers_page_given_by_hand_is_used_and_its_feed_detected(web, monkeypatch):
    sources_with(monkeypatch, {"GitLab": "https://job-boards.greenhouse.io/gitlab",
                               "Initech": "https://www.initech.test/work-here"})
    assert companies.resolve("GitLab")["feed_type"] == "greenhouse"
    web.add("https://www.initech.test/robots.txt", "")
    web.add("https://www.initech.test/work-here", "<h1>Work at Initech</h1>")
    row = companies.resolve("Initech")
    assert row["feed_type"] == "page" and row["careers_url"] == "https://www.initech.test/work-here"
    # Taken off the list again: the company is looked up afresh.
    sources_with(monkeypatch, {})
    companies.save_row("Hooli", feed_type="skip")
    assert companies.resolve("Hooli")["feed_type"] == "none"
