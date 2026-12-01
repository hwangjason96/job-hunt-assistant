"""Claude's adapter, the hosted preset options, and Google's jobs panel through
SerpAPI, all against canned replies."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import llm, llm_setup
from app.llm import AnthropicLLM, LLMError
from app.sources import google_jobs

from .conftest import FIXTURES, FakeResponse

SCHEMA = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}


def message(text, stop="end_turn"):
    return {"id": "msg_1", "type": "message", "role": "assistant", "stop_reason": stop,
            "content": [{"type": "text", "text": text}]}


def test_anthropic_request_shape_and_json(monkeypatch):
    sent = []

    def post(url, headers=None, json=None, timeout=None):
        sent.append((url, headers, json))
        return FakeResponse(200, payload=message('```json\n{"n": 3}\n```'))
    monkeypatch.setattr(httpx, "post", post)
    client = llm.build("anthropic", "https://api.anthropic.com", "claude-sonnet-5-5", "sk-test")
    assert isinstance(client, AnthropicLLM)
    assert client.complete("sys", "count", SCHEMA) == {"n": 3}
    url, headers, body = sent[0]
    assert url == "https://api.anthropic.com/v1/messages"
    assert headers == {"x-api-key": "sk-test", "anthropic-version": "2023-06-01"}
    assert body["model"] == "claude-sonnet-5-5" and body["max_tokens"] > 0
    assert body["messages"] == [{"role": "user", "content": "count"}]
    assert body["system"].startswith("sys") and "temperature" not in body


def test_anthropic_errors_are_plain(monkeypatch):
    client = AnthropicLLM("https://api.anthropic.com/v1", "claude-sonnet-5-5", "bad")
    assert client.base_url == "https://api.anthropic.com"
    for status, words in ((401, "key was rejected"), (404, "was not found"), (429, "limit")):
        monkeypatch.setattr(httpx, "post", lambda *a, _s=status, **k: FakeResponse(_s, text="no"))
        with pytest.raises(LLMError, match=words):
            client.complete("s", "p")
    monkeypatch.setattr(httpx, "post", lambda *a, **k: FakeResponse(200, payload=message("", "refusal")))
    with pytest.raises(LLMError, match="declined"):
        client.complete("s", "p")
    with pytest.raises(LLMError, match="No API key"):
        AnthropicLLM("https://api.anthropic.com", "m", None).complete("s", "p")


def test_model_lists_come_from_the_service(monkeypatch):
    def get(url, headers=None, timeout=None, params=None):
        if "anthropic" in url:
            assert headers["x-api-key"] == "k" and url.endswith("/v1/models")
            return FakeResponse(200, payload={"data": [{"id": "claude-sonnet-5-5"}, {"id": "claude-haiku-5-5"}]})
        assert headers == {"Authorization": "Bearer k"}
        return FakeResponse(200, payload={"data": [{"id": "models/gemini-x"}, {"id": "models/gemini-a"}]})
    monkeypatch.setattr(httpx, "get", get)
    assert llm_setup.list_models("anthropic", "https://api.anthropic.com", "k") == [
        "claude-haiku-5-5", "claude-sonnet-5-5"]
    assert llm_setup.list_models("openai_compat", "https://g.test/v1beta/openai", "k") == [
        "gemini-a", "gemini-x"]
    monkeypatch.setattr(httpx, "get", lambda *a, **k: FakeResponse(401, text="no"))
    from app import main
    r = TestClient(main.app).post("/api/llm/models", json={
        "adapter": "openai_compat", "base_url": "https://g.test/v1", "api_key": "k"})
    assert r.status_code == 502 and "rejected" in r.json()["detail"]


def test_preset_option_lists_three_services_and_never_a_key(monkeypatch):
    monkeypatch.setattr(llm_setup, "ollama_running", lambda: False)
    monkeypatch.setattr(llm_setup, "ollama_installed", lambda: False)
    llm.set_key("https://api.anthropic.com", "sk-secret")
    opt = next(o for o in llm_setup.options()["options"] if o["key"] == "preset")
    assert opt["available"] and opt["leaves_machine"] and not opt["local"]
    assert [p["key"] for p in opt["providers"]] == ["claude", "openai", "gemini"]
    claude = opt["providers"][0]
    assert claude["adapter"] == "anthropic" and claude["has_key"] and claude["model"]
    assert not opt["providers"][1]["has_key"]
    assert "sk-secret" not in json.dumps(opt)


def test_choosing_a_preset_stores_the_key_in_the_keychain_only(monkeypatch):
    from app import db, main
    c = TestClient(main.app)
    r = c.post("/api/llm/choose", json={"adapter": "anthropic", "base_url": "https://api.anthropic.com",
                                        "model": "claude-sonnet-5-5", "option": "preset",
                                        "local": False, "api_key": "sk-secret"})
    assert r.json()["llm"]["adapter"] == "anthropic"
    assert llm.get_key("https://api.anthropic.com") == "sk-secret"
    with db.connect() as con:
        assert not any("sk-secret" in (row["value"] or "") for row in con.execute("SELECT value FROM app_state"))
    monkeypatch.setattr(httpx, "get", lambda *a, **k: FakeResponse(200, payload={"data": []}))
    assert llm_setup.health()["ok"]
    monkeypatch.setattr(httpx, "get", lambda *a, **k: FakeResponse(401, text="no"))
    h = llm_setup.health()
    assert not h["ok"] and h["fix"] == "settings" and "rejected" in h["problem"]


def test_google_jobs_parse_prefers_a_link_the_app_may_read():
    jobs = google_jobs.parse(json.loads((FIXTURES / "serpapi_google_jobs.json").read_text()))
    assert [j["title"] for j in jobs] == ["Data Analyst", "Senior Data Analyst"]
    assert jobs[0]["url"] == "https://www.initech.test/careers/data-analyst"   # not the LinkedIn one
    assert jobs[1]["url"].startswith("https://www.google.com/search")          # only Indeed offered
    assert jobs[0]["source"] == "google_jobs" and jobs[0]["salary_min"] is None
    assert google_jobs.parse({"error": "no results"}) == [] and google_jobs.parse([]) == []


def test_google_jobs_is_off_without_a_key_and_hides_the_key_from_the_cache(web, monkeypatch):
    assert google_jobs.search("Data Analyst", "Austin") == [] and web.calls == []
    monkeypatch.setenv("SERPAPI_KEY", "serp-secret")
    web.add("https://serpapi.com/search.json", json.loads((FIXTURES / "serpapi_google_jobs.json").read_text()))
    assert len(google_jobs.search("Data Analyst", "Austin")) == 2
    assert "engine=google_jobs" in web.calls[0] and "q=Data+Analyst+Austin" in web.calls[0]
    from app import db
    with db.connect() as con:
        cached = [r["url"] for r in con.execute("SELECT url FROM page_cache")]
    assert cached and not any("serp-secret" in u for u in cached)


def test_a_job_search_includes_google_jobs_and_the_market_count(web, monkeypatch):
    """One job search with the optional source switched on. The labor check
    belongs to the Today page opening, not to a search."""
    import copy
    from datetime import date
    from app import db, discovery, geo, labor, people, specs
    monkeypatch.setattr(geo, "geocode", lambda place, **k: None)
    monkeypatch.setenv("SERPAPI_KEY", "serp-secret")
    specs.save_preferences({"titles": ["Data Analyst"], "companies": [], "areas": [], "income": 90000})
    web.add("https://serpapi.com/search.json", json.loads((FIXTURES / "serpapi_google_jobs.json").read_text()))
    bls = json.loads((FIXTURES / "bls_jolts_professional.json").read_text())
    monkeypatch.setattr(httpx, "post", lambda *a, **k: FakeResponse(200, payload=copy.deepcopy(bls)))
    db.set_state("first_boot_date", date.today().isoformat())
    labor.set_industry("540099")
    assert discovery.start(background=False)
    st = discovery.status()
    assert st["new"] == 2 and st["done"] == st["total"] and st["notes"] == [
        "Web search is off: no BRAVE_API_KEY is saved.",
        "Adzuna is off: no Adzuna app id and key are saved."]
    with db.connect() as con:
        assert {r["source"] for r in con.execute("SELECT source FROM jobs")} == {"google_jobs"}
    assert people.market()["today"]["count"] == 2
    assert labor.due() and labor.panel()["latest"] is None          # the search did not touch it
    from fastapi.testclient import TestClient as TC
    from app import main
    assert TC(main.app).get("/api/labor").json()["latest"]["label"] == "September 2026"
    assert not labor.due()
