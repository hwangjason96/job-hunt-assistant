"""Resume tailoring (SPEC section 8): validation, drafting, the 30% rule, and
the Apply flow through the API. Fake LLM, fake embedder, no network."""
import json
import time

import pytest
from fastapi.testclient import TestClient

from app import config, db, geo, jobs, llm, render, resume, specs, tailor

MASTER = {
    "contact": {"name": "Dana Reyes", "email": "dana@example.com", "location": "Austin, TX"},
    "experience": [
        {"employer": "Acme Corp", "title": "Data Analyst", "start": "2021", "end": "2024",
         "bullets": ["Built 12 dashboards in Tableau for the sales team",
                     "Cut monthly reporting time by 40% with SQL automation",
                     "Organized the office holiday party"]},
        {"employer": "Globex", "title": "Intern", "start": "2020", "end": "2021",
         "bullets": ["Cleaned survey data in Python"]},
    ],
    "education": [{"school": "UT Austin", "degree": "BS", "field": "Statistics", "end": "2020"}],
    "skills": {"technical": ["Python", "SQL", "Tableau"], "languages": ["Spanish"],
               "professional": ["Public speaking"]},
    "certifications": [{"name": "Tableau Desktop Specialist", "issuer": "Tableau"}],
}
JOB = {"title": "Data Analyst", "company": "Initech", "location": "Austin, TX",
       "url": "https://initech.example/jobs/1",
       "description": "We need a data analyst to build dashboards with SQL and Python. "
                      "Experience with Snowflake and Kubernetes is a plus."}


def ids(r):
    b = [x for e in r["experience"] for x in e["bullets"]]
    return {x["text"]: x["id"] for x in b}


class FakeLLM:
    """Answers by schema: allocation for ALLOC_SCHEMA, rewrites for REWORD_SCHEMA."""
    def __init__(self, alloc=None, rewrites=None):
        self.alloc, self.rewrites, self.calls = alloc, rewrites, []

    def complete(self, system, prompt, json_schema=None):
        self.calls.append(prompt)
        if json_schema is tailor.ALLOC_SCHEMA:
            if self.alloc is None:
                raise llm.LLMError("model is down")
            return {"items": self.alloc}
        return {"bullets": self.rewrites or []}


@pytest.fixture
def master():
    return resume.save(MASTER)


# ---- validation in code -----------------------------------------------------------

SRC = "Built 12 dashboards in Tableau for the sales team"


def test_a_faithful_rewrite_passes():
    assert tailor.check_bullet("Designed 12 Tableau dashboards used by the sales team", SRC) == []


def test_a_bullet_with_a_fact_absent_from_its_source_is_rejected():
    """SPEC section 12: the required proof."""
    assert tailor.check_bullet("Built 15 dashboards in Tableau for the sales team", SRC)      # number
    assert tailor.check_bullet("Built 12 dashboards in Tableau and Power BI", SRC)            # tool
    assert tailor.check_bullet("Built 12 dashboards in Tableau at Google", SRC)               # employer
    assert tailor.check_bullet("Built 12 dashboards in Tableau as a PMP holder", SRC)         # credential
    assert tailor.check_bullet("Built 12 dashboards in Tableau, raising revenue 30%", SRC)    # result


def test_numbers_must_match_exactly_not_as_substrings():
    assert tailor.check_bullet("Cut costs by 5%", "Cut costs in 2015")
    assert tailor.check_bullet("Saved $1,200", "Saved $1,200 a year") == []


def test_lowercase_tool_from_the_posting_is_caught():
    names = tailor.posting_names(JOB["description"])
    assert "snowflake" in names and "kubernetes" in names
    assert "experience" not in names and "data" not in names
    assert tailor.check_bullet("Built 12 dashboards in tableau and snowflake", SRC, posting=names)


def test_a_tool_from_another_resume_item_is_not_allowed():
    """Python is on the resume, but not in this bullet."""
    assert tailor.check_bullet("built 12 dashboards in tableau and python", SRC,
                               known_names=["python", "sql", "acme corp"])


def test_the_roles_own_employer_and_title_may_be_named():
    assert tailor.check_bullet("Built 12 Tableau dashboards as Acme's Data Analyst", SRC,
                               context="Data Analyst Acme Corp") == []


def test_names_with_symbols_and_plurals():
    assert tailor.check_bullet("Wrote C++ services", "Wrote C services")
    assert tailor.check_bullet("Built REST API endpoints", "Built 3 REST APIs") == []


# ---- drafting ---------------------------------------------------------------------

def test_flagged_rewrites_revert_and_sourceless_ones_are_dropped(master):
    b = ids(master)
    alloc = [{"id": i, "relevance": 9, "reason": "core"} for i in b.values()]
    client = FakeLLM(alloc, [
        {"source_id": b[SRC], "text": "Designed 12 Tableau dashboards for the sales team"},
        {"source_id": b["Cut monthly reporting time by 40% with SQL automation"],
         "text": "Cut monthly reporting time by 60% with SQL and Snowflake automation"},
        {"source_id": 999999, "text": "Managed a Kubernetes cluster"},
        {"text": "Led a team of 8 engineers"},
    ])
    c = tailor.tailor({**JOB, "id": 1}, master, client, pages_fn=lambda c: 1)
    lines = {x["original"]: x for e in c["experience"] for x in e["bullets"]}
    assert lines[SRC]["text"] == "Designed 12 Tableau dashboards for the sales team"
    bad = lines["Cut monthly reporting time by 40% with SQL automation"]
    assert bad["text"] == bad["original"] and bad["flags"] and "Snowflake" in bad["llm_text"]
    assert c["rewrites"] == {"used": 1, "reverted": 1, "rejected": 2}
    printed = render.render_html(c)
    assert "Kubernetes" not in printed and "8 engineers" not in printed and "60%" not in printed
    # every printed line carries the id of a real master-resume item
    known = {x["id"] for x in tailor.flatten(master)}
    assert all(x["source_id"] in known for e in c["experience"] for x in e["bullets"])


def test_lines_are_chosen_and_ordered_by_relevance(master):
    b = ids(master)
    alloc = [{"id": b["Cut monthly reporting time by 40% with SQL automation"], "relevance": 10},
             {"id": b[SRC], "relevance": 7},
             {"id": b["Organized the office holiday party"], "relevance": 0}]
    cfg = config.tailoring()
    cfg["relevance"]["min_bullets"] = 0
    c = tailor.build(master, tailor.allocate(FakeLLM(alloc), JOB, tailor.flatten(master), cfg), JOB, cfg)
    acme, globex = c["experience"]
    assert [x["original"][:3] for x in acme["bullets"] if not x["hidden"]] == ["Cut", "Bui"]
    assert [x["hidden"] for x in acme["bullets"]] == [False, False, True]
    assert not globex["bullets"][0]["hidden"]      # a role is never left empty
    assert "holiday party" not in render.render_html(c)


def test_trimmed_to_one_page_least_relevant_first(master):
    b = ids(master)
    alloc = [{"id": b[SRC], "relevance": 9},
             {"id": b["Cut monthly reporting time by 40% with SQL automation"], "relevance": 8},
             {"id": b["Organized the office holiday party"], "relevance": 5},
             {"id": b["Cleaned survey data in Python"], "relevance": 6}]
    shown = lambda c: sum(not x["hidden"] for e in c["experience"] for x in e["bullets"])  # noqa: E731
    c = tailor.tailor({**JOB, "id": 1}, master, FakeLLM(alloc),
                      pages_fn=lambda c: 2 if shown(c) > 2 else 1)
    left = [x["original"] for e in c["experience"] for x in e["bullets"] if not x["hidden"]]
    assert left == [SRC, "Cleaned survey data in Python"]


def test_without_an_llm_a_resume_is_still_made(master):
    c = tailor.tailor({**JOB, "id": 1}, master, FakeLLM(alloc=None), pages_fn=lambda c: 1)
    assert all(x["text"] == x["original"] for e in c["experience"] for x in e["bullets"])
    assert c["notes"] and "LLM" in c["notes"][0]
    assert tailor.tailor({**JOB, "id": 1}, master, None, pages_fn=lambda c: 1)["notes"]


def test_the_master_resume_renders_as_is(master):
    html = render.render_html(tailor.master_content(master))
    for text in ("Dana Reyes", "Organized the office holiday party", "UT Austin",
                 "Tableau Desktop Specialist", "Public speaking", "Acme Corp"):
        assert text in html


def test_html_in_resume_text_is_escaped(master):
    c = tailor.master_content(master)
    c["experience"][0]["bullets"][0]["text"] = "<script>alert(1)</script>"
    assert "<script>alert" not in render.render_html(c)


# ---- the Apply flow through the API --------------------------------------------------

PLACES = {"Austin, TX": (30.2672, -97.7431, "Austin")}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(geo, "geocode", lambda p, **k: PLACES.get(geo.clean(p or "")))
    monkeypatch.setattr(specs.geo, "geocode", lambda p, **k: PLACES.get(geo.clean(p or "")))
    try:
        render._weasyprint()
    except render.RenderError:
        pytest.skip("Pango is not installed, so PDFs cannot be written here")
    from app.main import app
    c = TestClient(app)
    c.put("/api/preferences", json={"areas": ["Austin, TX"], "titles": ["Data Analyst"],
                                    "companies": ["Initech"], "income": 100000})
    c.post("/api/examples", data={"text": "Data analyst building dashboards with SQL and Python"})
    return c


def apply(client, job_id, body=None):
    r = client.post(f"/api/jobs/{job_id}/apply", json=body or {})
    assert r.status_code == 200, r.text
    for _ in range(200):
        d = client.get(f"/api/jobs/{job_id}/apply").json()
        if not d["running"]:
            return d
        time.sleep(0.05)
    raise AssertionError("the resume was never finished")


def test_apply_on_a_strong_match_yields_a_tailored_pdf_and_the_link(client, master, monkeypatch):
    b = ids(master)
    fake = FakeLLM([{"id": i, "relevance": 8} for i in b.values()],
                   [{"source_id": b[SRC], "text": "Designed 12 Tableau dashboards for the sales team"}])
    monkeypatch.setattr(llm, "current", lambda: fake)
    job_id, _ = jobs.ingest(dict(JOB), source="greenhouse")
    d = apply(client, job_id)
    assert d["error"] is None
    res = d["result"]
    assert res["mode"] == "tailored" and res["job_url"] == JOB["url"]
    assert res["resume"]["reworded"] == 1 and res["resume"]["pages"] == 1
    pdf = client.get(res["resume"]["pdf_url"])
    assert pdf.status_code == 200 and pdf.content[:5] == b"%PDF-"
    assert pdf.headers["content-type"] == "application/pdf"
    assert client.get(f"/api/jobs/{job_id}").json()["status"] == "apply"
    lib = client.get("/api/resumes").json()
    assert [x["job_id"] for x in lib] == [job_id] and lib[0]["company"] == "Initech"
    full = client.get(f"/api/resumes/{lib[0]['id']}").json()
    assert full["content"]["job"]["url"] == JOB["url"]
    # pressing Apply again does not redo the work; "again" does
    calls = len(fake.calls)
    apply(client, job_id)
    assert len(fake.calls) == calls
    apply(client, job_id, {"again": True})
    assert len(fake.calls) > calls and len(client.get("/api/resumes").json()) == 1


def test_weak_match_reuses_the_closest_saved_resume_else_the_master(client, master, monkeypatch):
    monkeypatch.setattr(llm, "current", lambda: FakeLLM(alloc=None))
    strong, _ = jobs.ingest(dict(JOB), source="greenhouse")
    weak, _ = jobs.ingest({"title": "Line Cook", "company": "Diner", "location": "Nome, AK",
                           "description": "Cook breakfast.", "salary_max": 20000,
                           "url": "https://diner.example/cook"}, source="greenhouse")
    with db.connect() as con:      # make the gap unmistakable
        con.execute("UPDATE jobs SET total=900 WHERE id=?", (strong,))
        con.execute("UPDATE jobs SET total=100 WHERE id=?", (weak,))
    assert tailor.decide(jobs.get(weak))[0] == "reuse"
    assert tailor.decide(jobs.get(strong))[0] == "tailor"

    d = apply(client, weak)        # nothing tailored is saved yet: master as is
    assert d["result"]["mode"] == "master" and d["result"]["job_url"] == "https://diner.example/cook"
    assert client.get(d["result"]["resume"]["pdf_url"]).content[:5] == b"%PDF-"

    s = apply(client, strong)
    assert s["result"]["mode"] == "tailored"
    d = apply(client, weak, {"again": True})   # now there is one to reuse
    assert d["result"]["mode"] == "reused"
    assert d["result"]["resume"]["id"] == s["result"]["resume"]["id"]
    assert "Initech" in d["result"]["note"]

    d = apply(client, weak, {"tailor": True})  # the user can still ask for a new one
    assert d["result"]["mode"] == "tailored" and d["result"]["resume"]["job_id"] == weak


def test_the_30_percent_line_is_inclusive(client, master):
    a, _ = jobs.ingest(dict(JOB), source="greenhouse")
    b, _ = jobs.ingest({**JOB, "title": "Data Engineer"}, source="greenhouse")
    with db.connect() as con:
        con.execute("UPDATE jobs SET total=1000 WHERE id=?", (a,))
        con.execute("UPDATE jobs SET total=300 WHERE id=?", (b,))
    assert tailor.decide(jobs.get(b))[0] == "tailor"
    with db.connect() as con:
        con.execute("UPDATE jobs SET total=299 WHERE id=?", (b,))
    assert tailor.decide(jobs.get(b))[0] == "reuse"


def test_apply_needs_a_job_and_a_master_resume(client):
    assert client.post("/api/jobs/12345/apply", json={}).status_code == 404
    job_id, _ = jobs.ingest(dict(JOB), source="greenhouse")
    assert client.post(f"/api/jobs/{job_id}/apply", json={}).status_code == 409
    assert client.get("/api/resumes/777/pdf").status_code == 404


# ---- projects, coursework and activities ----------------------------------------------

GRAD = {
    "contact": {"name": "Sam Lee"},
    "experience": [{"employer": "Math Lab", "title": "Tutor", "start": "2022", "end": "2024",
                    "bullets": ["Tutored calculus to 2 students per week", "Graded practice exams"]}],
    "projects": [{"name": "Raspberry Pi Speaker", "start": "2025", "end": "Present",
                  "bullets": ["Built a Bluetooth speaker on a Raspberry Pi in C",
                              "Soldered the amplifier board"]}],
    "education": [{"school": "Columbia University", "field": "Computer Science", "gpa": "3.658",
                   "start": "2025", "end": "Present",
                   "coursework": ["Fundamental Computer Systems", "Data Structures with Java",
                                  "Art History"]}],
    "activities": ["President of the Math Integration Club", "Volunteer tutor"],
    "skills": {"technical": ["C", "Java"], "languages": [], "professional": []},
    "certifications": [],
}


def test_the_new_sections_are_stored_as_separate_items_with_stable_ids():
    first = resume.save(GRAD)
    courses = first["education"][0]["coursework"]
    assert [c["text"] for c in courses] == GRAD["education"][0]["coursework"]
    assert first["education"][0]["gpa"] == "3.658"
    assert first["projects"][0]["name"] == "Raspberry Pi Speaker"
    assert len(first["projects"][0]["bullets"]) == 2 and len(first["activities"]) == 2
    first["education"][0]["coursework"].pop()                 # drop Art History
    first["projects"][0]["bullets"][0]["text"] = "Built a speaker"
    again = resume.save(first)
    assert [c["id"] for c in again["education"][0]["coursework"]] == [c["id"] for c in courses[:2]]
    assert again["projects"][0]["bullets"][0]["id"] == first["projects"][0]["bullets"][0]["id"]
    kinds = {x["kind"] for x in tailor.flatten(again)}
    assert {"project", "project bullet", "course", "activity"} <= kinds


def test_a_new_graduate_resume_leads_with_education_and_projects():
    master = resume.save(GRAD)
    item = {x["text"]: x["id"] for x in tailor.flatten(master)}
    alloc = [{"id": item["Built a Bluetooth speaker on a Raspberry Pi in C"], "relevance": 9},
             {"id": item["Fundamental Computer Systems"], "relevance": 8},
             {"id": item["Data Structures with Java"], "relevance": 6},
             {"id": item["C"], "relevance": 9}]
    spoken = "Built an embedded Bluetooth speaker on a Raspberry Pi in C"
    client = FakeLLM(alloc, [
        {"source_id": item["Built a Bluetooth speaker on a Raspberry Pi in C"], "text": spoken},
        {"source_id": item["Soldered the amplifier board"],
         "text": "Soldered the amplifier board and wrote RTOS drivers"}])     # RTOS is invented
    cfg = config.tailoring()
    c = tailor.build(master, tailor.allocate(client, JOB, tailor.flatten(master), cfg), JOB, cfg,
                     new_grad=True)
    assert c["section_order"][:4] == ["education", "projects", "skills", "experience"]
    stats = tailor.apply_rewrites(c, tailor.reword(client, JOB, c, cfg), master, JOB)
    assert stats == {"used": 1, "reverted": 1, "rejected": 0}     # project bullets are checked too
    html = render.render_html(c)
    assert html.index(">Education<") < html.index(">Projects<") < html.index(">Experience<")
    assert spoken in html and "RTOS" not in html
    assert "Coursework:" in html and "GPA:" in html and "3.658" in html
    assert html.index("Fundamental Computer Systems") < html.index("Data Structures with Java")
    assert "President of the Math Integration Club" in html
    # an experienced layout still sorts sections by relevance, experience first on ties
    assert tailor.build(master, {}, JOB, cfg)["section_order"][0] == "experience"


def test_page_fit_trims_spare_bullets_first_and_keeps_the_minimums():
    master = resume.save(GRAD)
    cfg = config.tailoring()
    c = tailor.build(master, {x["id"]: {"relevance": 5} for x in tailor.flatten(master)},
                     JOB, cfg, new_grad=True)
    showing = lambda: sum(not b["hidden"] for b in tailor._all_bullets(c))  # noqa: E731
    seen = []
    assert tailor.fit(c, lambda content: seen.append(showing()) or (2 if showing() > 2 else 1), cfg)
    assert seen == [4, 3, 2]                       # one bullet per role and per project stays
    # a page that can never fit: nothing below the minimums is taken away
    assert tailor.fit(c, lambda content: 2, cfg) is False
    assert showing() == 2 and not any(a["hidden"] for a in c["activities"])
    assert not any(x["hidden"] for e in c["education"] for x in e["coursework"])


def test_resumes_saved_before_these_sections_still_render(master):
    old = tailor.master_content(master)
    for key in ("projects", "activities"):
        old.pop(key)
    for e in old["education"]:
        e.pop("coursework")
        e.pop("gpa")
    assert "Dana Reyes" in render.render_html(old)
    assert tailor.fit(old, lambda c: 1, config.tailoring())


def test_details_left_as_empty_list_headings_are_dropped():
    r = resume.normalize({"education": [{
        "school": "Columbia University", "gpa": "3.658", "coursework": ["Advanced Programming"],
        "details": "GPA: 3.658 ●Completed STEM Coursework ○Programming Courses: ■Advanced Programming "
                   "●Ongoing Personal Projects ○Raspberry Pi Speaker ●Dean's List 2025"}],
        "projects": [{"name": "Raspberry Pi Speaker"}]})
    assert resume.tidy_details(r)["education"][0]["details"] == "Dean's List 2025"


def test_filler_bullets_are_not_sent_for_rewording(master):
    b = ids(master)
    client = FakeLLM([{"id": b[SRC], "relevance": 9}], [])
    tailor.tailor({**JOB, "id": 1}, master, client, pages_fn=lambda c: 1)
    sent = client.calls[-1].split("Bullets to reword:")[1]
    assert SRC in sent and "holiday party" not in sent and "survey data" not in sent
