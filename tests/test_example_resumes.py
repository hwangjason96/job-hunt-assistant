"""Example resumes: uploaded as style references for tailoring, never as facts."""
import io

import docx
import pytest
from fastapi.testclient import TestClient

from app import editor, specs, tailor

EXAMPLE = """Jordan Lee  jordan@example.com | 555-0100
EXPERIENCE
Senior Analyst, Globex, 2019 - 2023
- Spearheaded a churn model in R that lifted retention 9% across 3 regions
- Streamlined monthly close reporting, saving finance 20 hours a month
SKILLS
R, Excel"""


@pytest.fixture
def client():
    from app.main import app
    return TestClient(app)


def _docx(text: str) -> bytes:
    d = docx.Document()
    for line in text.splitlines():
        d.add_paragraph(line)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def test_upload_several_files_and_paste(client):
    r = client.post("/api/example-resumes", data={"text": "Pasted one\n- Led a 4-person team that shipped a billing system"},
                    files=[("files", ("a.docx", _docx(EXAMPLE), "application/octet-stream")),
                           ("files", ("b.txt", EXAMPLE.encode(), "text/plain"))])
    assert r.status_code == 200, r.text
    assert [a["name"] for a in r.json()["added"]] == ["a.docx", "b.txt", "Pasted one"]
    listed = client.get("/api/example-resumes").json()["examples"]
    assert len(listed) == 3
    assert client.delete(f"/api/example-resumes/{listed[0]['id']}").status_code == 200
    assert len(client.get("/api/example-resumes").json()["examples"]) == 2


def test_empty_and_unreadable_uploads_fail(client):
    assert client.post("/api/example-resumes", data={"text": "  "}).status_code == 400
    bad = client.post("/api/example-resumes", files=[("files", ("x.pdf", b"not a pdf", "application/pdf"))])
    assert bad.status_code == 400


def test_style_block_takes_bullets_not_headings():
    assert specs.example_style_text() == ""
    specs.add_example_resume(EXAMPLE)
    block = specs.example_style_text()
    assert "Spearheaded a churn model" in block and "Streamlined monthly close" in block
    assert "jordan@example.com" not in block and "EXPERIENCE" not in block
    assert "never take a fact" in block


def test_reword_prompt_includes_examples(monkeypatch):
    specs.add_example_resume(EXAMPLE)
    seen = {}

    class LLM:
        def complete(self, system, prompt, schema=None):
            seen["prompt"] = prompt
            return {"bullets": []}

    content = {"experience": [{"title": "Analyst", "employer": "Acme", "bullets": [
        {"source_id": 1, "original": "Built 12 dashboards", "text": "Built 12 dashboards", "relevance": 9}]}]}
    cfg = {"relevance": {"min": 0}}
    monkeypatch.setattr(tailor, "_visible_bullets", lambda c: [(c["experience"][0], b) for b in c["experience"][0]["bullets"]])
    monkeypatch.setattr(tailor, "_posting", lambda job, cfg: "posting")
    tailor.reword(LLM(), {}, content, cfg)
    assert "Spearheaded a churn model" in seen["prompt"]
    assert "copy their style, never their facts" in tailor.REWORD_SYSTEM
    assert "never their facts" in editor.ALT_SYSTEM
