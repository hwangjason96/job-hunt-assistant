"""Editing a person after your own research, and Find a friend. No live
network and no live LLM."""
import json

import pytest
from fastapi.testclient import TestClient

from app import db, discovery, friends, llm, people, resume, specs

from .conftest import FIXTURES
from .test_people import MESSAGE, FakeLLM

GITHUB = json.loads((FIXTURES / "github_user_dana.json").read_text())


def person(**over):
    base = {"name": "Dana Reyes", "title": "Senior Data Analyst", "company": "Initech",
            "sources": ["https://initech.test/team"], "summary": "Builds SQL pipelines.",
            "contact": {"email": "dana@danareyes.test", "phone": None, "form": None,
                        "github": "https://github.com/danareyes", "site": None},
            "details": {"experience": [], "qualifications": [], "confirmed": ["x"], "origin": "team"},
            "confidence": "medium"}
    return {**base, **over}


@pytest.fixture
def client():
    from app import main
    return TestClient(main.app)


# ---- editing ---------------------------------------------------------------------------

def test_edits_are_saved_marked_and_survive_a_later_search(client):
    pid, _ = people.save(person(), {"channel": "email", "text": "LLM draft"})
    r = client.put(f"/api/people/{pid}", json={"email": " dana.r@initech.test ", "phone": "+1 (512) 555-0100",
                                               "title": "Staff Data Analyst", "notes": "Met at PyData.\nLikes SQL."})
    p = r.json()
    assert p["contact"]["email"] == "dana.r@initech.test" and p["contact"]["phone"] == "+1 (512) 555-0100"
    assert p["title"] == "Staff Data Analyst" and p["details"]["notes"] == "Met at PyData.\nLikes SQL."
    assert p["details"]["edited"] == ["email", "notes", "phone", "title"]
    assert p["contact"]["github"] == "https://github.com/danareyes"      # untouched fields stay
    # The search finds the person again, with the old details and a new site.
    again = person(contact={"email": "old@x.test", "phone": None, "form": None,
                            "github": "https://github.com/danareyes", "site": "https://danareyes.test"})
    assert people.save(again, {"channel": "email", "text": "another LLM draft"}) == (pid, False)
    p = people.get(pid)
    assert p["contact"]["email"] == "dana.r@initech.test" and p["contact"]["phone"] == "+1 (512) 555-0100"
    assert p["title"] == "Staff Data Analyst" and p["details"]["notes"].startswith("Met at PyData")
    assert p["contact"]["site"] == "https://danareyes.test"              # not edited: the search may update it
    assert p["drafts"][0]["text"] == "another LLM draft"                 # the draft was never edited


def test_an_empty_box_removes_a_detail_and_stays_removed(client):
    pid, _ = people.save(person())
    assert client.put(f"/api/people/{pid}", json={"email": ""}).json()["contact"]["email"] is None
    people.save(person())
    assert people.get(pid)["contact"]["email"] is None


@pytest.mark.parametrize("body, words", [
    ({"email": "not an email"}, "email address"), ({"email": "a@b"}, "email address"),
    ({"phone": "call me maybe"}, "phone number"), ({"phone": "12"}, "phone number"),
    ({"site": "javascript:alert(1)"}, "full web address"), ({"form": "danareyes.test/contact"}, "full web address"),
    ({"github": "ftp://github.com/x"}, "full web address"), ({"site": "http://nodot"}, "full web address"),
    ({"title": "x" * 200}, "too long"), ({"notes": "x" * 5000}, "4,000"), ({"email": 5}, "must be text"),
    ({"notes": ["a"]}, "must be text")])
def test_bad_edits_are_refused_in_plain_words(client, body, words):
    pid, _ = people.save(person())
    r = client.put(f"/api/people/{pid}", json=body)
    assert r.status_code == 400 and words in r.json()["detail"]
    assert people.get(pid)["contact"]["email"] == "dana@danareyes.test"   # nothing changed


def test_edit_endpoints_for_missing_people(client):
    assert client.put("/api/people/999", json={"email": ""}).status_code == 404
    assert client.put("/api/people/999/draft", json={"text": "x"}).status_code == 404
    assert client.put("/api/people/99999999999999999999/draft", json={"text": "x"}).status_code == 404


def test_the_message_can_be_rewritten_and_is_then_kept(client):
    pid, _ = people.save(person(), {"channel": "email", "text": "LLM draft"})
    p = client.put(f"/api/people/{pid}/draft", json={"text": "  My own words.  "}).json()
    assert p["drafts"] == [{"channel": "email", "text": "My own words."}] and p["details"]["draft_edited"]
    people.save(person(), {"channel": "email", "text": "a newer LLM draft"})
    assert people.get(pid)["drafts"][0]["text"] == "My own words."
    assert client.put(f"/api/people/{pid}/draft", json={"text": "x" * 7000}).status_code == 400
    assert client.put(f"/api/people/{pid}/draft", json={"text": ""}).json()["drafts"] == []


def test_draft_button_works_for_someone_with_no_published_contact(client, monkeypatch):
    pid, _ = people.save(person(contact={"email": None, "phone": None, "form": None, "github": None, "site": None}))
    client.put(f"/api/people/{pid}", json={"notes": "We both went to UT Austin."})
    fake = FakeLLM(message=MESSAGE)
    monkeypatch.setattr(llm, "current", lambda: fake)
    p = client.post(f"/api/people/{pid}/draft").json()
    assert p["drafts"][0]["channel"] == "message" and "Hi Dana" in p["drafts"][0]["text"]
    assert not p["details"]["draft_edited"]
    assert "We both went to UT Austin." in fake.calls[0][1]             # the notes reach the LLM
    monkeypatch.setattr(llm, "current", lambda: FakeLLM(message={"message": "Hi [Name]"}))
    r = client.post(f"/api/people/{pid}/draft")
    assert r.status_code == 400 and "not usable" in r.json()["detail"]

    class Down:
        def complete(self, *a):
            raise llm.LLMError("Ollama is not running.")
    monkeypatch.setattr(llm, "current", lambda: Down())
    r = client.post(f"/api/people/{pid}/draft")
    assert r.status_code == 502 and "Ollama" in r.json()["detail"]


# ---- Find a friend -----------------------------------------------------------------------

@pytest.fixture
def me():
    specs.save_preferences({"titles": ["Data Analyst"], "companies": ["Initech"], "areas": [], "income": 1})
    resume.save({"contact": {"name": "Sam Tester", "email": "", "phone": "", "location": "", "links": []},
                 "experience": [{"employer": "Globex", "title": "Analyst", "start": "", "end": "", "location": "", "bullets": []}],
                 "education": [{"school": "University of Texas at Austin", "degree": "B.S.", "field": "Statistics",
                                "start": "", "end": "", "gpa": "", "details": "", "location": "", "coursework": []}],
                 "projects": [], "activities": [], "certifications": [],
                 "skills": {"technical": [{"text": "SQL"}, {"text": "Python"}, {"text": "C"}], "languages": [], "professional": []}})
    return friends.profile_of_user()


def gh(login, name, bio, company=None, **more):
    return {**GITHUB, "login": login, "name": name, "bio": bio, "company": company, "blog": "",
            "email": None, "html_url": f"https://github.com/{login}", **more}


def test_queries_come_from_the_resume_and_are_safe_to_send(me):
    qs = friends.queries(me)
    assert qs[0] == ("Data Analyst", "Analyst")
    assert qs[1] == ('"University of Texas at Austin" Analyst', '"University of Texas at Austin"')
    assert qs[2] == ('"open to work" Analyst', '"open to work"') and len(qs) <= 10
    assert ('"University of Texas at Austin" SQL', "") in qs          # "C" is too short to search for
    odd = dict(me, schools=['Evil" OR type:org'], skills=['a"b:c', "C++", "C#", "x" * 99], titles=['"quoted" title:'])
    for q, fallback in friends.queries(odd):
        assert q.count('"') % 2 == 0 and ":" not in q and "+" not in q and "#" not in q
    assert friends.queries({"schools": [], "skills": [], "titles": [], "fields": []}) == []
    assert friends._school("Columbia University, Fu Foundation School of Engineering") == "Columbia University"
    assert friends._school("Columbia University in the City of New York") == "Columbia University"
    assert friends._school("MIT (Massachusetts Institute of Technology)") == "MIT"


def test_a_search_that_finds_nobody_falls_back_to_a_wider_one(web, me):
    web.add("https://api.github.com/search/users?q=%22University+of+Texas+at+Austin%22+Analyst", {"items": []})
    web.add("https://api.github.com/search/users?q=%22University+of+Texas+at+Austin%22+type", {"items": [{"login": "ben"}]})
    web.add("https://api.github.com/users/ben", gh("ben", "Ben Cho", "Chef. University of Texas at Austin alum."))
    assert friends.run() == 1
    p = people.list_people("new", "friend")[0]
    assert p["category"] == "other" and p["details"]["confirmed"] == ["same school: University of Texas at Austin"]


def test_each_kind_of_person_is_sorted_into_the_right_group(me):
    has = friends.assess(gh("a", "Ana Ruiz", "Data analyst at Hooli. SQL and dashboards.", "Hooli"), me)
    assert has["category"] == "has_job" and has["reasons"][0].startswith("has the job you want")
    assert "shares skills: SQL" in has["reasons"] and has["company"] == "Hooli"
    looking = friends.assess(gh("b", "Ben Cho", "Statistics grad, University of Texas at Austin. Open to work."), me)
    assert looking["category"] == "looking" and looking["looking"]
    assert "same school: University of Texas at Austin" in looking["reasons"]
    other = friends.assess(gh("c", "Cy Dee", "Pastry chef who writes Python on weekends", "Sweet Co"), me)
    assert other["category"] == "other" and other["reasons"] == ["shares skills: Python"]
    both = friends.assess(gh("d", "Di Eve", "Data analyst | seeking a new role | SQL"), me)
    assert both["category"] == "has_job" and both["looking"]            # highlighted, and tagged as looking


def test_people_with_nothing_in_common_and_non_people_are_left_out(me):
    assert friends.assess(gh("x", "Xa Yu", "I like trains", "Rail Co"), me) is None
    assert friends.assess(gh("x", "Xa Yu", "", None), me) is None           # empty profile
    assert friends.assess(gh("x", None, "Data analyst SQL"), me) is None    # no name
    assert friends.assess(gh("x", "bot9000", "Data analyst SQL"), me) is None
    assert friends.assess(gh("x", "Sam Tester", "Data analyst SQL"), me) is None   # the user themself
    assert friends.assess(gh("x", "Xa Yu", "Scalable systems in Scala", None), me) is None  # "C" is not in "Scala"
    assert friends.assess(gh("x", ["a"], {"b": 1}, 5), me) is None          # a reply in the wrong shape


def test_find_a_friend_stores_friends_apart_from_company_contacts(web, me, client):
    people.save(person())                                                # a company contact already stored
    web.add("https://api.github.com/search/users", {"items": [
        {"login": "ana"}, {"login": "ben"}, {"login": "xa"}, {"login": "../evil"}, {"login": None}]})
    web.add("https://api.github.com/users/ana", gh("ana", "Ana Ruiz", "Data analyst at Hooli. SQL.", "@Hooli",
                                                   blog="anaruiz.test", email="ana@anaruiz.test"))
    web.add("https://api.github.com/users/ben", gh("ben", "Ben Cho", "UT Austin... University of Texas at Austin grad. Open to work."))
    web.add("https://api.github.com/users/xa", gh("xa", "Xa Yu", "I like trains"))
    assert discovery.start(background=False, what="friends")
    st = discovery.status()
    assert st["what"] == "friends" and st["people_new"] == 2 and st["done"] == st["total"] and st["notes"] == []
    assert not any("evil" in u for u in web.calls)
    got = client.get("/api/people?kind=friend").json()
    assert [(p["name"], p["category"]) for p in got] == [("Ana Ruiz", "has_job"), ("Ben Cho", "looking")]
    ana = got[0]
    assert ana["kind"] == "friend" and ana["confidence"] == "low" and ana["company"] == "Hooli"
    assert ana["contact"] == {"email": "ana@anaruiz.test", "phone": None, "form": None,
                              "github": "https://github.com/ana", "site": "https://anaruiz.test"}
    assert ana["source_urls"] == ["https://github.com/ana"] and ana["drafts"] == []
    assert [p["name"] for p in client.get("/api/people?kind=contact").json()] == ["Dana Reyes"]
    assert len(client.get("/api/people?view=history").json()) == 3
    # Pressing it again adds nobody twice, and a friend can be edited like anyone else.
    discovery.start(background=False, what="friends")
    assert discovery.status()["people_new"] == 0
    assert client.put(f"/api/people/{ana['id']}", json={"notes": "Same bootcamp."}).json()["details"]["notes"] == "Same bootcamp."


def test_find_a_friend_explains_itself_when_it_cannot_work(web):
    notes = []
    assert friends.run(note=notes.append) == 0 and "needs your master resume" in notes[0]
    specs.save_preferences({"titles": ["Data Analyst"], "companies": [], "areas": [], "income": 1})
    notes.clear()
    assert friends.run(note=notes.append) == 0 and "returned nobody" in notes[0]     # every search is a 404
    web.add("https://api.github.com/search/users", {"items": [{"login": "ana"}]})
    with db.connect() as con:
        con.execute("DELETE FROM page_cache")
    notes.clear()
    assert friends.run(note=notes.append) == 0 and "would not show any profiles" in notes[0]


def test_the_button_endpoint_accepts_friends(client, monkeypatch):
    calls = []
    monkeypatch.setattr(discovery, "start", lambda **k: calls.append(k) or True)
    client.post("/api/discover", json={"what": "friends"})
    assert calls == [{"recheck": False, "what": "friends"}]


# ---- Find a friend: schools near you, the web, and a second page -----------------------

AUSTIN = (30.2672, -97.7431)
NOMINATIM_UNIVERSITIES = [
    {"name": "St. Edward's University", "type": "university", "lat": "30.2290", "lon": "-97.7540"},
    {"name": "The University of Texas at Austin", "type": "university", "lat": "30.2849", "lon": "-97.7341"},
    {"name": "Texas State University", "type": "university", "lat": "29.8884", "lon": "-97.9384", "importance": 0.6},
    {"name": "Rice University", "type": "university", "lat": "29.7174", "lon": "-95.4018"},   # Houston: too far
    {"name": "University Coffee", "type": "cafe", "lat": "30.28", "lon": "-97.74"},           # not a school
]
NOMINATIM_COLLEGES = [{"name": "Austin Community College", "type": "college", "lat": "30.2264", "lon": "-97.7553"}]


@pytest.fixture
def near_me(me, web):
    """The user lives in Austin. OpenStreetMap knows a few schools around it."""
    web.add("https://nominatim.openstreetmap.org/search?q=Austin", [{"lat": "30.2672", "lon": "-97.7431", "display_name": "Austin"}])
    specs.save_preferences({"titles": ["Data Analyst"], "companies": ["Initech"], "areas": ["Austin, TX"], "income": 1})
    web.add("https://nominatim.openstreetmap.org/search?q=university&format=jsonv2", NOMINATIM_UNIVERSITIES)
    web.add("https://nominatim.openstreetmap.org/search?q=college&format=jsonv2", NOMINATIM_COLLEGES)
    web.add("https://nominatim.openstreetmap.org/search?q=University+of+Texas",
            [{"lat": "30.2849", "lon": "-97.7341", "display_name": "UT Austin"}])
    return friends.profile_of_user()


def test_schools_near_your_areas_are_found_best_known_then_nearest(near_me):
    near_me["anchors"] = friends.anchors(near_me)
    assert [a["label"] for a in near_me["anchors"]] == ["Austin, TX", "University of Texas at Austin"]
    got = friends.nearby_schools(near_me, near_me["anchors"])
    names = [n["name"] for n in got]
    # Your own school, a cafe and a school 150 miles away are left out.
    assert names == ["Texas State University", "St. Edward's University", "Austin Community College"]
    assert got[1]["near"] in ("Austin, TX", "University of Texas at Austin") and got[1]["miles"] <= 5
    assert friends.nearby_schools(near_me, []) == []


def test_a_school_near_you_counts_like_your_own(near_me):
    near_me["nearby"] = [{"name": "St. Edward's University", "near": "Austin, TX", "miles": 3}]
    other = friends.assess(gh("e", "Eli Fox", "St. Edward's University '24. Baker."), near_me)
    assert other["reasons"] == ["school near you: St. Edward's University (3 mi from Austin, TX)"]
    same = friends.assess(gh("f", "Flo Gee", "The University of Texas at Austin alum, St. Edward's University too"), near_me)
    assert same["reasons"] == ["same school: University of Texas at Austin"]     # your own school wins


def test_queries_add_nearby_schools_and_your_areas(near_me):
    near_me["nearby"] = [{"name": "St. Edward's University", "near": "Austin, TX", "miles": 3}]
    qs = friends.queries(near_me)
    assert qs[0] == ("Data Analyst", "Analyst")
    assert ('"St. Edward\'s University" Analyst', '"St. Edward\'s University"') in qs
    assert ('Analyst location:"Austin"', 'location:"Austin"') in qs
    assert len(qs) <= 10 and len(set(qs)) == len(qs)
    assert friends._place("NYC") == "New York City" and friends._school("The University of Texas at Austin") == "University of Texas at Austin"


class SiteLLM:
    """Reads a personal site found by web search, or one found for a GitHub friend."""
    def __init__(self, site=None, profile=None):
        self.site, self.profile, self.calls = site, profile, []

    def complete(self, system, prompt, schema=None):
        self.calls.append(system)
        if "may be one person's own website" in system:
            return self.site
        return self.profile or {"summary": ""}


class WebSearch:
    def __init__(self, replies):
        self.replies, self.queries = replies, []

    def search(self, query, n=10):
        self.queries.append(query)
        for key, hits in self.replies.items():
            if key in query:
                return hits
        return []


def test_web_search_and_a_second_page_find_more_people(near_me, web):
    web.add("https://api.github.com/search/users", {"items": []})               # GitHub's search finds nobody
    web.add("https://api.github.com/users/gwen", gh("gwen", "Gwen Hale", "Data analyst at Hooli", "Hooli",
                                                    location="Round Rock, TX"))
    web.add("https://nominatim.openstreetmap.org/search?q=Round+Rock", [{"lat": "30.5083", "lon": "-97.6789", "display_name": "Round Rock"}])
    web.add("https://gwenhale.test", "<html><body><h1>Gwen Hale</h1><p>Data analyst at Hooli. "
            "Previously analyst at Initrode.</p><a href='mailto:gwen@gwenhale.test'>gwen@gwenhale.test</a></body></html>")
    web.add("https://ivo.test", "<html><body><h1>Ivo Park</h1><p>Data Analyst. Austin Community College. "
            "I build Tableau dashboards.</p><a href='https://github.com/ivopark'>GitHub</a></body></html>")
    web.add("https://api.github.com/users/ivopark", gh("ivopark", "Ivo Park", "dashboards"))
    web.add("https://jobs-list.test", "<html><body>50 Data Analyst jobs in Austin</body></html>")
    searcher = WebSearch({
        '"Data Analyst" "University of Texas at Austin" github': [
            {"url": "https://github.com/gwen", "title": "gwen"},
            {"url": "https://github.com/orgs/foo", "title": "an org"}],            # not a person
        '"Data Analyst" "Austin" portfolio': [
            {"url": "https://ivo.test", "title": "Ivo Park"},
            {"url": "https://jobs-list.test", "title": "50 jobs"}],
        '"Gwen Hale"': [{"url": "https://gwenhale.test", "title": "Gwen Hale | Data analyst"}],
    })
    client = SiteLLM(site={"name": "Ivo Park", "headline": "Data Analyst", "schools": ["Austin Community College"],
                           "location": "", "summary": "Ivo builds Tableau dashboards.",
                           "experience": ["Data Analyst at NASA"]},                # not on the page: dropped
                     profile={"summary": "Gwen is a data analyst at Hooli.", "experience": ["analyst at Initrode"]})
    assert friends.run(searcher=searcher, llm_client=client) == 2
    got = {p["name"]: p for p in people.list_people("new", "friend")}
    gwen, ivo = got["Gwen Hale"], got["Ivo Park"]
    # Gwen: found by web search on GitHub, then confirmed by her own website.
    assert gwen["confidence"] == "medium" and gwen["category"] == "has_job"
    assert gwen["contact"]["site"] == "https://gwenhale.test" and gwen["contact"]["email"] == "gwen@gwenhale.test"
    assert "their own website names them" in gwen["details"]["confirmed"]
    assert any(r.startswith("lives near") for r in gwen["details"]["confirmed"])
    assert gwen["details"]["experience"] == ["analyst at Initrode"]
    # Ivo: found through his own website; his GitHub profile has the same name.
    assert ivo["confidence"] == "medium" and ivo["contact"]["github"] == "https://github.com/ivopark"
    assert any(r.startswith("school near you: Austin Community College") for r in ivo["details"]["confirmed"])
    assert ivo["details"]["experience"] == []                                     # the invented line is gone
    assert ivo["source_urls"][0] == "https://ivo.test"


def test_a_site_that_does_not_name_the_person_is_ignored(near_me, web):
    web.add("https://api.github.com/search/users", {"items": []})
    web.add("https://ghost.test", "<html><body>Data Analyst. Austin Community College.</body></html>")
    searcher = WebSearch({"portfolio": [{"url": "https://ghost.test", "title": "Portfolio"}]})
    client = SiteLLM(site={"name": "Made Up Person", "headline": "Data Analyst"})
    assert friends.run(searcher=searcher, llm_client=client) == 0
    assert people.list_people("new", "friend") == []


def test_without_the_llm_a_second_page_still_confirms_the_name(near_me, web):
    web.add("https://api.github.com/search/users", {"items": [{"login": "gwen"}]})
    web.add("https://api.github.com/users/gwen", gh("gwen", "Gwen Hale", "Data analyst", blog="gwenhale.test"))
    web.add("https://gwenhale.test", "<html><body>Gwen Hale, data analyst. gwen@gwenhale.test</body></html>")
    assert friends.run() == 1
    p = people.list_people("new", "friend")[0]
    assert p["confidence"] == "medium" and p["contact"]["email"] == "gwen@gwenhale.test"


def test_schools_named_in_the_config_count_as_near(near_me, monkeypatch):
    monkeypatch.setattr(friends, "_cfg", lambda: {"nearby_schools": ["Huston-Tillotson University", " ", 5]})
    got = friends.nearby_schools(near_me, friends.anchors(near_me))
    assert got[0] == {"name": "Huston-Tillotson University", "near": "", "miles": None}
    near_me["nearby"] = got
    r = friends.assess(gh("h", "Hal Ito", "Huston-Tillotson University grad"), near_me)
    assert r["reasons"] == ["school near you: Huston-Tillotson University"]
