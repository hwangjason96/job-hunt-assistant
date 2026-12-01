"""End-to-end through the API with a fake LLM, fake embedder, and no network."""
import pytest
from fastapi.testclient import TestClient

from app import geo, jobs, llm, resume, specs

PLACES = {"NYC": (40.7128, -74.0060, "New York"), "Austin, TX": (30.2672, -97.7431, "Austin"),
          "Texas": (31.0, -100.0, "Texas")}

RESUME_TEXT = """Dana Reyes  dana@example.com
Data Analyst, Acme Corp, 2021 - 2024
- Built 12 dashboards in Tableau
Skills: Python, SQL. Spanish."""

PARSED = {
    "contact": {"name": "Dana Reyes", "email": "dana@example.com"},
    "experience": [{"employer": "Acme Corp", "title": "Data Analyst", "start": "2021",
                    "end": "2024", "bullets": ["Built 12 dashboards in Tableau",
                                               "Cut costs by 40%"]}],
    "education": [], "skills": {"technical": ["Python", "SQL"], "languages": ["Spanish"]},
    "certifications": [],
}


class FakeLLM:
    def __init__(self, reply):
        self.reply = reply

    def complete(self, system, prompt, json_schema=None):
        return self.reply


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(geo, "geocode", lambda p, **k: PLACES.get(geo.clean(p or "")))
    monkeypatch.setattr(specs.geo, "geocode", lambda p, **k: PLACES.get(geo.clean(p or "")))
    from app.main import app
    return TestClient(app)


def setup_specs(client):
    r = client.put("/api/preferences", json={
        "areas": ["NYC", "Texas"], "titles": ["Data Analyst", "Data Scientist"],
        "companies": ["Acme"], "income": 100000})
    assert r.status_code == 200
    r = client.post("/api/examples", data={"text": "Data analyst building dashboards with SQL and Python"})
    assert r.status_code == 200


def test_pasted_job_gets_a_breakdown_and_prefs_change_the_score(client):
    setup_specs(client)
    r = client.post("/api/jobs/manual", json={
        "title": "Data Analyst", "company": "Acme Inc", "location": "Austin, TX",
        "salary_min": 90000, "salary_max": 110000,
        "description": "Data analyst building dashboards with SQL and Python"})
    assert r.status_code == 200
    job = r.json()["job"]
    c = job["components"]
    assert set(c) == {"location", "company", "title", "description", "income"}
    assert c["company"]["score"] == 1000 and c["title"]["score"] == 1000
    assert c["income"]["score"] == 1000 and c["description"]["score"] == 1000
    assert 0 < c["location"]["score"] < 900      # Texas is rank 2, Austin is off-center
    before = job["total"]

    # Edit specs: put Austin first. The stored job must be rescored.
    r = client.put("/api/preferences", json={
        "areas": ["Austin, TX", "NYC"], "titles": ["Data Analyst"], "companies": ["Acme"],
        "income": 100000})
    assert r.json()["rescored"] == 1
    after = client.get(f"/api/jobs/{job['id']}").json()
    assert after["components"]["location"]["score"] == 1000
    assert after["total"] > before


def test_same_posting_is_not_stored_twice_and_statuses_move(client):
    setup_specs(client)
    body = {"title": "Data Analyst", "company": "Acme", "location": "NYC", "description": "SQL"}
    a = client.post("/api/jobs/manual", json=body).json()["job"]
    b = client.post("/api/jobs/manual", json={**body, "company": "ACME, Inc."}).json()["job"]
    assert a["id"] == b["id"]
    assert len(client.get("/api/jobs?view=today").json()) == 1
    client.post(f"/api/jobs/{a['id']}/status", json={"status": "unsure"})
    assert client.get("/api/jobs?view=today").json() == []
    assert len(client.get("/api/jobs?view=unsure").json()) == 1
    assert client.post(f"/api/jobs/{a['id']}/status", json={"status": "bogus"}).status_code == 400
    client.post(f"/api/jobs/{a['id']}/status", json={"status": "discarded"})
    assert jobs.rescore_all() == 0               # discarded jobs are not rescored


def test_missing_salary_scores_500_and_remote_scores_as_top_area(client):
    setup_specs(client)
    job = client.post("/api/jobs/manual", json={
        "title": "Data Analyst", "company": "Other", "location": "Remote",
        "description": "anything"}).json()["job"]
    assert job["components"]["income"] == {"score": 500, "note": "salary not listed", "weight": 1}
    assert job["components"]["location"]["score"] == 1000
    assert job["components"]["company"]["score"] == 0


def test_blank_title_is_read_by_llm_and_invented_salary_is_dropped(client, monkeypatch):
    setup_specs(client)
    monkeypatch.setattr(llm, "current", lambda: FakeLLM({
        "title": "Data Analyst", "company": "Acme", "location": "NYC",
        "salary_min": 95000, "salary_max": 250000}))
    job = client.post("/api/jobs/manual", json={
        "description": "Acme seeks a Data Analyst in NYC. Pay starts at $95,000."}).json()["job"]
    assert job["title"] == "Data Analyst" and job["company"] == "Acme"
    assert job["salary_min"] == 95000 and job["salary_max"] is None   # 250000 is not in the text


def test_resume_parse_flags_numbers_missing_from_the_source():
    out = resume.parse(FakeLLM(PARSED), RESUME_TEXT)
    assert len(out["warnings"]) == 1 and "40" in out["warnings"][0]
    assert resume.unsupported_numbers("Built 12 dashboards", RESUME_TEXT) == []


def test_resume_save_keeps_item_ids_across_edits(client):
    saved = client.put("/api/resume", json=resume.normalize(PARSED)).json()
    role = saved["experience"][0]
    bullet_ids = [b["id"] for b in role["bullets"]]
    assert role["id"] and all(bullet_ids) and saved["contact"]["name"] == "Dana Reyes"
    assert [s["text"] for s in saved["skills"]["languages"]] == ["Spanish"]

    role["bullets"][0]["text"] = "Built 12 Tableau dashboards"
    del role["bullets"][1]
    role["bullets"].append({"text": "Mentored two interns"})
    saved["skills"]["technical"].append({"text": "Tableau"})
    again = client.put("/api/resume", json=saved).json()
    r2 = again["experience"][0]
    assert r2["id"] == role["id"]
    assert r2["bullets"][0] == {"id": bullet_ids[0], "text": "Built 12 Tableau dashboards"}
    assert [b["text"] for b in r2["bullets"]] == ["Built 12 Tableau dashboards", "Mentored two interns"]
    assert bullet_ids[1] not in [b["id"] for b in r2["bullets"]]
    assert [s["text"] for s in again["skills"]["technical"]] == ["Python", "SQL", "Tableau"]


def test_key_phrases_change_the_description_score(client, monkeypatch):
    setup_specs(client)
    job = client.post("/api/jobs/manual", json={
        "title": "Data Analyst", "company": "Acme", "location": "NYC",
        "description": "Data analyst building dashboards with SQL and Python"}).json()["job"]
    assert job["components"]["description"]["score"] == 1000
    monkeypatch.setattr(llm, "current", lambda: FakeLLM({"phrases": [
        {"phrase": "SQL", "weight": 5}, {"phrase": "Kubernetes", "weight": 5}]}))
    phrases = client.post("/api/phrases/extract").json()
    assert {p["phrase"] for p in phrases} == {"SQL", "Kubernetes"}
    after = client.get(f"/api/jobs/{job['id']}").json()
    assert after["components"]["description"]["score"] == 750


def test_setup_state_and_keys_never_echo_secrets(client, monkeypatch, tmp_path):
    from app import config
    monkeypatch.setattr(config, "ENV_PATH", tmp_path / ".env")
    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    s = client.get("/api/state").json()
    assert s["setup_complete"] is False and s["steps"]["llm"] is False
    out = client.post("/api/keys", json={"BRAVE_API_KEY": "secret-123", "OTHER": "x"}).json()
    assert "secret-123" not in str(out)
    assert next(k for k in out if k["key"] == "BRAVE_API_KEY")["present"] is True
    assert (tmp_path / ".env").read_text() == "BRAVE_API_KEY=secret-123\n"
    assert client.get("/api/state").json()["steps"]["keys"] is True
