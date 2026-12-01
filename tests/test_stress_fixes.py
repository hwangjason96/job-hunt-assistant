"""Things the stress test broke: replies and settings in the wrong shape, and
odd input at the endpoints. Each must end in a plain refusal or be ignored."""
import copy
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config, db, friends, labor, llm, people
from app.llm import AnthropicLLM, OpenAICompatLLM
from app.sources import company as companies

from .conftest import FIXTURES, FakeResponse

BLS = json.loads((FIXTURES / "bls_jolts_professional.json").read_text())
GITHUB = json.loads((FIXTURES / "github_user_dana.json").read_text())


@pytest.fixture
def client():
    from app import main
    return TestClient(main.app, raise_server_exceptions=False)


# ---- labor statistics ------------------------------------------------------------------

@pytest.mark.parametrize("reply", [[], None, "hi", 7, {"status": "REQUEST_FAILED", "message": "nope"},
                                   {"status": "REQUEST_SUCCEEDED", "Results": None},
                                   {"status": "REQUEST_SUCCEEDED", "Results": {"series": [None, 3, "x", {"seriesID": None, "data": "x"}]}}])
def test_a_misshapen_reply_never_crashes_and_never_wipes_stored_figures(monkeypatch, client, reply):
    db.set_state("first_boot_date", "2026-11-01")
    labor.set_industry("540099")
    monkeypatch.setattr(httpx, "post", lambda *a, **k: FakeResponse(200, payload=copy.deepcopy(BLS)))
    labor.check(force=True)
    before = labor.panel()["latest"]
    monkeypatch.setattr(httpx, "post", lambda *a, **k: FakeResponse(200, text=json.dumps(reply)))
    out = labor.check(force=True)
    assert "error" in out and labor.panel()["latest"] == before
    assert client.get("/api/labor").status_code == 200


def test_only_real_monthly_counts_are_read():
    p = copy.deepcopy(BLS)
    rows = p["Results"]["series"][0]["data"]
    rows[0]["value"], rows[1]["value"], rows[2]["value"], rows[3]["value"] = "inf", "nan", "-50", "1,234"
    rows[4]["period"], rows[5]["year"], rows[6]["period"] = "M13", "20x6", None
    rows += [None, 4, "x", [], {}]
    got = next(iter(labor.parse(p).values()))
    assert got["2026-06"] == 1234 and len(got) == len(BLS["Results"]["series"][0]["data"]) - 6
    assert all(v >= 0 and v == v and v != float("inf") for v in got.values())


def test_broken_labor_settings_and_saved_state_are_survivable(monkeypatch, client):
    real = config.labor()
    for broken in ({"industries": None}, {"industries": "x"}, {"industries": [None, 5, {}, {"code": "x", "name": "y"}]},
                   {"check_every_days": "x"}, {"months_of_history": None}):
        monkeypatch.setattr(config, "labor", lambda b=broken: {**real, **b})
        assert isinstance(labor.industries(), list) and client.get("/api/labor").status_code == 200
    monkeypatch.setattr(config, "labor", lambda: real)
    labor.set_industry("540099")
    for key, value in (("labor_last_mark", "x"), ("labor_changes", "[]"), ("labor_changes", '{"changes": 5}'),
                       ("labor_suggestion", "[]"), ("first_boot_date", "9999-12-31"), ("first_boot_date", "garbage")):
        db.set_state(key, value)
        labor.due(), labor.next_check(), json.dumps(labor.panel())
        db.set_state(key, None)


# ---- people and friends ----------------------------------------------------------------

def test_names_must_read_as_names():
    for good in ("Dana Reyes", "Jean-Luc O’Neil", "Mary J. Blige", "José Álvarez"):
        assert people._name_ok(good)
    for bad in ("<b>Dana</b> Reyes", "Dana Reyes2", "Dana", ["Dana", "Reyes"], None, 5, "x" * 200, "{{7*7}} Reyes"):
        assert not people._name_ok(bad)


def test_profile_fields_in_the_wrong_shape_are_dropped(web):
    web.add("https://api.github.com/users/x", dict(GITHUB, name=["Dana", "Reyes"], company=42, bio=["a"], blog={"a": 1}))
    u = people.github_user("x")
    assert u["name"] is None and u["company"] is None and u["bio"] is None and u["blog"] is None
    for v in (True, -1, 1.5, [None], {"a": 1}, None):
        assert people.github_login(v) is None


def test_search_replies_with_junk_logins_are_filtered(web):
    web.add("https://api.github.com/search/users", {"items": [None, 5, "x", {}, {"login": None}, {"login": 5},
                                                              {"login": "../../x"}, {"login": "ok-name"}]})
    assert people.github_search("Initech", "Analyst") == ["ok-name"]
    assert friends.search("anything") == ["ok-name"]


def test_only_web_links_are_ever_stored():
    pid, _ = people.save({"name": "Dana Reyes", "title": "T", "company": "C", "summary": "", "confidence": "low",
                          "sources": ["javascript:alert(1)", "https://ok.test/a", "[[[[", "ftp://x.test", 5],
                          "contact": {"form": "JavaScript:alert(1)", "github": "data:text/html,x", "site": "//evil.test"},
                          "details": {}})
    p = people.get(pid)
    assert p["source_urls"] == ["https://ok.test/a"]
    assert p["contact"]["form"] is None and p["contact"]["github"] is None and p["contact"]["site"] is None
    assert people._host("http://[bad") == "" and companies.blocked("http://[bad")
    me = {"skills": ["SQL"], "schools": [], "fields": [], "titles": ["Data Analyst"], "name": "", "text": "x"}
    for blog in ("[]", "[[[[[[[[[[", "javascript:alert(1)", "file:///etc/passwd"):
        found = friends.assess(dict(GITHUB, blog=blog), me)
        assert friends.to_person(dict(GITHUB, blog=blog), found)["contact"]["site"] is None


def test_unreadable_saved_lists_are_treated_as_empty(client):
    for raw in ("x", "[]", "null", "5", '{"a": 5}', '{"initech": null}', '[{"date": 5}]', '[{"count": "x"}]', "[null]"):
        db.set_state("people_checked", raw)
        db.set_state("market_counts", raw)
        assert people.pick_companies(["Initech", "Globex"]) == ["Initech", "Globex"]
        assert client.get("/api/market").json()["today"] is None
        people.record_market(3)
        assert people.market()["today"]["count"] == 3
    for v in (None, "x", [], float("nan")):
        people.record_market(v)                                   # ignored, not a crash
    assert people.market()["today"]["count"] == 3


def test_broken_people_settings_fall_back_to_the_defaults(monkeypatch):
    real = config.people()
    for broken in ({"max_companies_per_run": "x", "max_people_per_company": None}, {"friends": "x"}, {"friends": []},
                   {"friends": {"max_queries": "x", "max_profiles": -5, "min_title_similarity": "hi", "search_gap_seconds": "soon"}}):
        monkeypatch.setattr(config, "people", lambda b=broken: {**real, **b})
        assert len(people.pick_companies(["a", "b", "c", "d"])) <= 4
        me = {"skills": ["SQL"], "schools": ["UT"], "fields": [], "titles": ["Data Analyst"], "name": "", "text": "x"}
        friends.queries(me), friends.assess(GITHUB, me)


def test_careers_pages_setting_ignores_anything_that_is_not_skip_or_a_web_address(monkeypatch):
    real = config.sources()
    for table, want in ((None, None), ("x", None), (5, None), ({"Initech": 5}, None), ({"Initech": ["skip"]}, None),
                        ({"Initech": "javascript:alert(1)"}, None), ({"Initech": "not a url"}, None),
                        ({"Initech": "ftp://x.test"}, None), ({"Initech": True}, None), ({"Initech": " SKIP "}, "skip"),
                        ({"initech ": "https://initech.test/jobs"}, "https://initech.test/jobs")):
        monkeypatch.setattr(config, "sources", lambda t=table: {**real, "careers_pages": t})
        assert companies.override("Initech") == want


# ---- hosted services ---------------------------------------------------------------------

@pytest.mark.parametrize("text", ["null", "[]", '"x"', "7", "<html>", '{"data": "x"}', '{"data": null}', "{}"])
def test_model_lists_in_the_wrong_shape_are_a_plain_error(monkeypatch, text):
    monkeypatch.setattr(httpx, "get", lambda *a, **k: FakeResponse(200, text=text))
    for client in (AnthropicLLM("https://api.anthropic.com", "m", "k"), OpenAICompatLLM("https://x.test/v1", "m", "k")):
        with pytest.raises(llm.LLMError):
            client.list_models()


@pytest.mark.parametrize("content", [["a"], 7, {"a": 1}, True])
def test_a_reply_whose_text_is_not_text_is_a_plain_error(monkeypatch, content):
    monkeypatch.setattr(httpx, "post", lambda *a, **k: FakeResponse(200, payload={"choices": [{"message": {"content": content}}]}))
    with pytest.raises(llm.LLMError):
        OpenAICompatLLM("https://x.test/v1", "m", "k").complete("s", "p")
    monkeypatch.setattr(httpx, "post", lambda *a, **k: FakeResponse(200, payload={"content": [None, 5, {"type": "text", "text": content}]}))
    assert AnthropicLLM("https://api.anthropic.com", "m", "k").complete("s", "p") == ""


# ---- endpoints ---------------------------------------------------------------------------

@pytest.mark.parametrize("path", ["/api/llm/test", "/api/llm/choose", "/api/llm/models", "/api/llm/pull"])
@pytest.mark.parametrize("body", [{}, {"id": "x"}, {"adapter": None, "base_url": None, "model": None},
                                  {"adapter": ["x"], "base_url": 5, "model": {}, "tag": 7},
                                  {"adapter": "nope", "base_url": "https://x.test", "model": "m", "tag": ""},
                                  {"adapter": "openai_compat", "base_url": "javascript:alert(1)", "model": "m", "tag": "x" * 500},
                                  {"adapter": "openai_compat", "base_url": "https://x.test", "model": "", "tag": None}])
def test_llm_endpoints_refuse_odd_input_plainly(client, path, body):
    if path == "/api/llm/models" and body.get("model") == "" and body.get("adapter") == "openai_compat":
        return                                   # listing models needs no model name: a valid request
    r = client.post(path, json=body)
    assert r.status_code == 400 and isinstance(r.json()["detail"], str)
    assert llm.current_choice() is None                              # nothing half-saved


def test_other_endpoints_that_used_to_fail(client):
    assert client.delete("/api/examples/99999999999999999999999").status_code == 404
    assert client.put("/api/preferences", json={"areas": True, "titles": True, "companies": True}).status_code == 200
    for income in (True, 1e308, 10**30, "lots"):
        r = client.put("/api/preferences", json={"titles": ["x"], "income": income})
        assert r.status_code == 400 and "number" in r.json()["detail"]


def test_a_key_that_would_not_read_back_is_refused(client, monkeypatch):
    for bad in ('" OR 1=1 --', "a b", "'q", "${BRAVE_API_KEY}", "$HOME", "日本語", "x" * 600):
        r = client.post("/api/keys", json={"BRAVE_API_KEY": bad})
        assert r.status_code == 400 and "was not saved" in r.json()["detail"]
        assert config.env("BRAVE_API_KEY") is None
    assert client.post("/api/keys", json={"BRAVE_API_KEY": "BSA-abc_123.def"}).status_code == 200
    assert config.env("BRAVE_API_KEY") == "BSA-abc_123.def"
