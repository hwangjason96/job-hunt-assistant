"""The People Module (SPEC section 10) against saved pages. No live network
and no live LLM."""
import json

import pytest
from fastapi.testclient import TestClient

from app import db, discovery, people
from app.search.brave import BraveSearch  # noqa: F401 - the interface FakeSearch copies
from app.sources import company as companies

from .conftest import FIXTURES

TEAM = (FIXTURES / "team_page_initech.html").read_text()
SITE = (FIXTURES / "personal_site_dana.html").read_text()
GITHUB = json.loads((FIXTURES / "github_user_dana.json").read_text())


class FakeSearch:
    """Canned results keyed by a word in the query."""
    def __init__(self, by_word=None):
        self.by_word, self.queries = by_word or {}, []

    def search(self, query, n=10):
        self.queries.append(query)
        return next((v for k, v in self.by_word.items() if k in query), [])


class FakeLLM:
    def __init__(self, people_reply=None, profile=None, message=None):
        self.people_reply, self.profile, self.message, self.calls = people_reply, profile, message, []

    def complete(self, system, prompt, schema=None):
        self.calls.append((system, prompt))
        if "team or about page" in system:
            return self.people_reply
        if "person's own website" in system:
            return self.profile
        return self.message


TEAM_REPLY = {"people": [
    {"name": "Dana Reyes", "title": "Senior Data Analyst", "links": ["https://github.com/danareyes"]},
    {"name": "Bill Lumbergh", "title": "Vice President of Operations"},
    {"name": "Samir Nagheenanajar", "title": "Data Analyst"},
    {"name": "Peter Gibbons", "title": "Data Analyst"},            # not on the page
    {"name": "Dana Reyes", "title": "Chief Data Analyst"}]}        # title not on the page
PROFILE = {"summary": "Dana is a Senior Data Analyst at Initech who builds SQL reporting pipelines.",
           "experience": ["Senior Data Analyst, Initech, 2023 to now",
                          "Head of Research, NASA Jet Propulsion Laboratory"],   # second is invented
           "qualifications": ["B.S. Statistics, University of Texas at Austin"],
           "email": "dana@danareyes.test", "phone": "512-555-0199",              # phone is invented
           "contact_form_url": "https://danareyes.test/contact"}
MESSAGE = {"subject": "A question about analytics at Initech",
           "message": "Hi Dana, I read that you build SQL reporting pipelines at Initech. "
                      "I am an analyst with similar work behind me. Could I ask you one question "
                      "about how your team is set up?\n\nSam"}


@pytest.fixture
def initech(web):
    companies.save_row("Initech", feed_type="page", careers_url="https://careers.initech.test/jobs")
    web.add("https://initech.test/robots.txt", "")
    web.add("https://initech.test/team", TEAM)
    web.add("https://danareyes.test/robots.txt", "")
    web.add("https://danareyes.test", SITE)
    web.add("https://api.github.com/users/danareyes", GITHUB)
    return web


def test_team_page_is_found_on_the_usual_paths_and_cached(initech):
    assert people.team_page("Initech") == "https://initech.test/team"
    assert companies.get_row("Initech")["team_page_url"] == "https://initech.test/team"
    before = len(initech.calls)
    assert people.team_page("Initech") == "https://initech.test/team"
    assert len(initech.calls) == before                       # cached: nothing fetched again


def test_team_page_falls_back_to_search(web):
    web.add("https://www.globex.test/robots.txt", "")
    web.add("https://www.globex.test/who-we-are", "<h1>Globex</h1>" + "<p>We are Globex people.</p>" * 20)
    s = FakeSearch({"team": [
        {"title": "Globex | LinkedIn", "url": "https://www.linkedin.com/company/globex", "snippet": ""},
        {"title": "Who we are", "url": "https://www.globex.test/who-we-are", "snippet": ""}]})
    assert people.team_page("Globex", s) == "https://www.globex.test/who-we-are"
    assert not any("linkedin" in u for u in web.calls)        # never fetched


def test_only_people_really_on_the_page_with_a_close_title(initech):
    got = people.from_team_page("Initech", "https://initech.test/team", FakeLLM(TEAM_REPLY),
                                ["Data Analyst"])
    assert [(p["name"], p["title"]) for p in got] == [
        ("Samir Nagheenanajar", "Data Analyst"), ("Dana Reyes", "Senior Data Analyst")]
    assert got[1]["links"] == ["https://github.com/danareyes"]


def test_github_login_reads_only_profile_addresses():
    assert people.github_login("https://github.com/danareyes") == "danareyes"
    assert people.github_login("https://github.com/danareyes/") == "danareyes"
    assert people.github_login("https://github.com/danareyes/some-repo") is None
    assert people.github_login("https://github.com/topics") is None
    assert people.github_login("https://gist.github.com/danareyes") is None


def test_mentions_compares_whole_words():
    assert people.mentions("I work at Initech, Inc. in Austin", "Initech")
    assert people.mentions("Engineer @ Google", "Alphabet", ["Google"])
    assert not people.mentions("I love Applebee's", "Apple")


def test_person_confirmed_on_two_pages_is_kept_with_checked_contact(initech):
    cand = people.from_team_page("Initech", "https://initech.test/team", FakeLLM(TEAM_REPLY),
                                 ["Data Analyst"])[1]
    person = people.enrich(cand, FakeSearch(), FakeLLM(profile=PROFILE))
    assert person["confidence"] == "high"
    assert "GitHub profile shows the title" not in person["details"]["confirmed"]  # bio: "Data analyst"
    assert "GitHub profile names the company" in person["details"]["confirmed"]
    assert "personal site names the company" in person["details"]["confirmed"]
    assert person["sources"] == ["https://initech.test/team", "https://github.com/danareyes",
                                 "https://danareyes.test"]
    c = person["contact"]
    assert c["email"] == "dana@danareyes.test"                # on the page
    assert c["phone"] is None                                 # the LLM's number is not on the page
    assert c["form"] == "https://danareyes.test/contact"
    assert person["details"]["experience"] == ["Senior Data Analyst, Initech, 2023 to now"]
    assert person["details"]["qualifications"] == ["B.S. Statistics, University of Texas at Austin"]


def test_person_with_no_second_page_is_dropped(initech):
    cand = {"name": "Samir Nagheenanajar", "title": "Data Analyst", "company": "Initech",
            "sources": ["https://initech.test/team"], "links": [], "origin": "team"}
    assert people.enrich(cand, FakeSearch(), FakeLLM(profile=PROFILE)) is None


def test_github_profile_of_a_different_person_is_ignored(initech):
    other = dict(GITHUB, name="Daniel Ray")
    initech.add("https://api.github.com/users/danareyes", other)
    cand = {"name": "Dana Reyes", "title": "Senior Data Analyst", "company": "Initech",
            "sources": ["https://initech.test/team"], "origin": "team",
            "links": ["https://github.com/danareyes"]}
    assert people.enrich(cand, FakeSearch(), None) is None


def test_site_that_does_not_name_the_person_confirms_nothing(initech):
    initech.add("https://danareyes.test", "<p>Initech news and Data Analyst jobs.</p>" * 10)
    initech.add("https://api.github.com/users/danareyes", dict(GITHUB, company=None, bio=""))
    cand = {"name": "Dana Reyes", "title": "Senior Data Analyst", "company": "Initech",
            "sources": ["https://initech.test/team"], "origin": "team",
            "links": ["https://github.com/danareyes"]}
    assert people.enrich(cand, FakeSearch(), None) is None


def test_github_search_keeps_only_profiles_naming_the_company(web):
    web.add("https://api.github.com/search/users", {"total_count": 3, "items": [
        {"login": "danareyes", "type": "User", "html_url": "https://github.com/danareyes"},
        {"login": "someoneelse", "type": "User", "html_url": "https://github.com/someoneelse"},
        {"login": "nameless", "type": "User", "html_url": "https://github.com/nameless"}]})
    web.add("https://api.github.com/users/danareyes", GITHUB)
    web.add("https://api.github.com/users/someoneelse",
            dict(GITHUB, login="someoneelse", name="Alex Poe", company="Globex", bio=""))
    web.add("https://api.github.com/users/nameless", dict(GITHUB, login="nameless", name=None))
    got = people.from_github_search("Initech", ["Data Analyst"])
    assert [p["name"] for p in got] == ["Dana Reyes"]
    assert not got[0]["title_assumed"]                        # the bio says "Data analyst"
    assert "q=%22Initech%22+Data+Analyst+type%3Auser" in web.calls[0]
    got = people.from_github_search("Initech", ["Firmware Engineer"])
    assert got[0]["title_assumed"]                            # the bio does not show that title


def test_github_search_tries_the_last_word_of_the_title_when_nobody_matches(web):
    web.add("https://api.github.com/search/users?q=%22Initech%22+Senior+Data+Analyst", {"items": []})
    web.add("https://api.github.com/search/users?q=%22Initech%22+Analyst",
            {"items": [{"login": "danareyes"}]})
    assert people.github_search("Initech", "Senior Data Analyst") == ["danareyes"]
    web.routes.clear()                                        # GitHub unreachable: nobody, no error
    from app import fetch
    with db.connect() as con:
        con.execute("DELETE FROM page_cache")
    assert people.github_search("Initech", "Senior Data Analyst") == []


def test_team_page_from_search_must_be_on_the_companys_own_site(web):
    companies.save_row("Alphabet", feed_type="page", careers_url="https://careers.abc.test/jobs")
    web.add("https://www.alphabet-leasing.test/robots.txt", "")
    web.add("https://www.alphabet-leasing.test/team", "<p>Alphabet leasing team</p>" * 30)
    s = FakeSearch({"team": [{"title": "Team", "url": "https://www.alphabet-leasing.test/team", "snippet": ""}]})
    assert people.team_page("Alphabet", s) is None


def test_draft_only_when_there_is_somewhere_to_send_it(initech):
    base = {"name": "Dana Reyes", "title": "Senior Data Analyst", "company": "Initech",
            "summary": "Builds SQL reporting pipelines.", "details": {}}
    llm_ok = FakeLLM(message=MESSAGE)
    d = people.draft({**base, "contact": {"email": "dana@danareyes.test"}}, llm_ok, "Data Analyst")
    assert d["channel"] == "email" and d["text"].startswith("Subject: A question about analytics")
    assert "Builds SQL reporting pipelines" in llm_ok.calls[0][1]
    assert people.draft({**base, "contact": {"form": "https://x.test/contact"}}, llm_ok,
                        "Data Analyst")["channel"] == "form"
    assert people.draft({**base, "contact": {"phone": "512-555-0100"}}, llm_ok, "Data Analyst") is None
    assert people.draft({**base, "contact": {}}, llm_ok, "Data Analyst") is None
    blank = FakeLLM(message={"message": "Hi [Name], I admire [Company]."})
    assert people.draft({**base, "contact": {"email": "d@x.test"}}, blank, "Data Analyst") is None


def test_run_stores_new_people_once_and_shows_them_once(initech):
    s = FakeSearch()
    client = FakeLLM(TEAM_REPLY, PROFILE, MESSAGE)
    notes = []
    assert people.run(["Initech"], ["Data Analyst"], s, client, note=notes.append) == 1
    assert notes == []
    shown = people.list_people("new")
    assert [p["name"] for p in shown] == ["Dana Reyes"]
    p = shown[0]
    assert p["confidence"] == "high" and p["drafts"][0]["channel"] == "email"
    assert p["fetched_at"] and p["source_urls"][0] == "https://initech.test/team"
    assert people.get(p["id"])["shown_to_user"]
    # Companies never looked at come first; the one just looked at goes last.
    assert people.pick_companies(["Initech", "Globex", "Hooli"]) == ["Globex", "Hooli", "Initech"]
    assert people.run(["Initech"], ["Data Analyst"], s, client) == 0     # same person: not new
    assert len(people.list_people("history")) == 1


def test_run_without_web_search_says_why():
    notes = []
    assert people.run(["Initech"], ["Data Analyst"], None, None, note=notes.append) == 0
    assert "web search is off" in notes[0]


def test_market_count_compares_with_the_run_before():
    assert people.market()["today"] is None
    db.set_state("market_counts", json.dumps([{"date": "2026-11-28", "count": 40}]))
    people.record_market(46)
    people.record_market(52)                                  # a second run the same day replaces it
    m = people.market()
    assert m["today"]["count"] == 52 and m["previous"]["count"] == 40 and m["change"] == 12


def test_people_endpoints(initech):
    from app import main
    people.run(["Initech"], ["Data Analyst"], FakeSearch(), FakeLLM(TEAM_REPLY, PROFILE, MESSAGE))
    c = TestClient(main.app)
    listed = c.get("/api/people").json()
    assert len(listed) == 1
    assert c.get(f"/api/people/{listed[0]['id']}").json()["name"] == "Dana Reyes"
    assert c.get("/api/people/999").status_code == 404
    assert c.get("/api/people/99999999999999999999").status_code == 404
    assert len(c.get("/api/people?view=history").json()) == 1
    assert c.get("/api/market").json()["today"] is None
    assert discovery.status()["people_new"] == 0
