"""LLM adapter, model chooser, and the map lookup, all against recorded or
canned responses. Nothing here touches the network."""
import json

import httpx
import pytest

from app import geo, llm_setup
from app.llm import LLMError, OpenAICompatLLM
from app.llm.base import complete_json, extract_json

from .conftest import FakeResponse

SCHEMA = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}


def chat(content):
    return {"choices": [{"message": {"role": "assistant", "content": content}}]}


def test_extract_json_handles_fences_and_reasoning():
    assert extract_json('```json\n{"n": 1}\n```') == {"n": 1}
    assert extract_json('<think>hmm {"x": 0}</think>Sure: {"n": 2} done') == {"n": 2}
    with pytest.raises(ValueError):
        extract_json("no json here")


def test_complete_json_retries_once_then_succeeds():
    replies = iter(['{"n": "one"}', '{"n": 1}'])
    prompts = []

    def ask(system, prompt):
        prompts.append(prompt)
        return next(replies)
    assert complete_json(ask, "s", "p", SCHEMA) == {"n": 1}
    assert len(prompts) == 2 and "rejected" in prompts[1]


def test_complete_json_rejects_after_two_failures():
    calls = []
    with pytest.raises(LLMError):
        complete_json(lambda s, p: calls.append(1) or "not json", "s", "p", SCHEMA)
    assert len(calls) == 2


def test_adapter_sends_schema_and_reads_reply(monkeypatch):
    seen = {}

    def post(url, json=None, headers=None, timeout=None):
        seen.update(url=url, body=json, headers=headers)
        return FakeResponse(200, chat('{"n": 7}'))
    monkeypatch.setattr(httpx, "post", post)
    out = OpenAICompatLLM("http://localhost:11434/v1/", "gemma3:4b").complete("sys", "hi", SCHEMA)
    assert out == {"n": 7}
    assert seen["url"] == "http://localhost:11434/v1/chat/completions"
    assert seen["body"]["response_format"]["type"] == "json_schema"
    assert seen["headers"] == {}


def test_adapter_falls_back_when_response_format_is_refused(monkeypatch):
    formats = []

    def post(url, json=None, headers=None, timeout=None):
        fmt = (json.get("response_format") or {}).get("type")
        formats.append(fmt)
        return FakeResponse(400, {"error": "unsupported"}) if fmt else FakeResponse(200, chat('{"n": 3}'))
    monkeypatch.setattr(httpx, "post", post)
    assert OpenAICompatLLM("https://x.test/v1", "m", "key").complete("s", "p", SCHEMA) == {"n": 3}
    assert formats == ["json_schema", "json_object", None]


def test_adapter_reports_rejected_key(monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *a, **k: FakeResponse(401, {"error": "bad key"}))
    with pytest.raises(LLMError, match="key was rejected"):
        OpenAICompatLLM("https://x.test/v1", "m", "bad").complete("s", "p")


def test_model_test_rejects_bad_json_and_passes_good(monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *a, **k: FakeResponse(200, chat("I cannot do JSON")))
    bad = llm_setup.test_model("openai_compat", "http://x/v1", "m", None)
    assert bad["ok"] is False and "twice" in bad["error"]
    good_answer = {"name": "Dana Reyes", "city": "Austin", "years_experience": 4,
                   "skills": ["Python", "SQL"]}
    monkeypatch.setattr(httpx, "post", lambda *a, **k: FakeResponse(200, chat(json.dumps(good_answer))))
    good = llm_setup.test_model("openai_compat", "http://x/v1", "m", None)
    assert good["ok"] is True and good["answer"] == good_answer and good["slow"] is False


def test_options_grey_out_models_that_need_more_memory(monkeypatch):
    monkeypatch.setattr(llm_setup, "memory_gb", lambda: 8.0)
    monkeypatch.setattr(llm_setup, "ollama_installed", lambda: True)
    monkeypatch.setattr(llm_setup, "ollama_running", lambda: True)
    monkeypatch.setattr(llm_setup, "installed_models", lambda: [{"tag": "gemma3:4b", "size_gb": 3.3}])
    o = llm_setup.options()
    by = {x["key"]: x for x in o["options"]}
    assert by["recommended"]["model"] == "gemma3:4b" and by["recommended"]["downloaded"]
    assert by["smaller"]["model"] == "llama3.2:3b" and not by["smaller"]["downloaded"]
    big = next(m for m in o["catalog"] if m["tag"] == "gemma3:27b")
    assert big["available"] is False and "32 GB" in big["reason"]
    assert by["installed"]["available"] and by["custom"]["available"]


def test_options_without_ollama_offer_hosted_only(monkeypatch):
    monkeypatch.setattr(llm_setup, "ollama_installed", lambda: False)
    monkeypatch.setattr(llm_setup, "ollama_running", lambda: False)
    by = {x["key"]: x for x in llm_setup.options()["options"]}
    assert not by["installed"]["available"] and "not installed" in by["installed"]["reason"]
    assert by["custom"]["available"] and by["custom"]["leaves_machine"]


def test_geocode_reads_recorded_nominatim_reply(monkeypatch, fixture_json):
    recorded = fixture_json("nominatim_austin.json")
    calls = []

    def get(url, headers=None, timeout=None, follow_redirects=None):
        calls.append((url, headers))
        return FakeResponse(200, text=json.dumps(recorded))
    monkeypatch.setattr(httpx, "get", get)
    lat, lon, name = geo.geocode("Austin, TX (Hybrid)")
    assert 30.0 < lat < 30.6 and -98.0 < lon < -97.4 and "Austin" in name
    assert "q=Austin%2C+TX&" in calls[0][0] and "JobHuntAssistant" in calls[0][1]["User-Agent"]
    geo.geocode("Austin, TX")          # second lookup is served from page_cache
    assert len(calls) == 1


def test_geocode_never_raises_and_detects_remote(monkeypatch):
    def boom(*a, **k):
        raise httpx.ConnectError("offline")
    monkeypatch.setattr(httpx, "get", boom)
    assert geo.geocode("Nowhere") is None
    assert geo.is_remote("Remote (US)") and not geo.is_remote("Hybrid remote, NYC")
    assert not geo.is_remote("Austin, TX")
