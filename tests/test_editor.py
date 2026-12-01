"""The interactive editor and edit memory (SPEC 8.2 steps 4 and 5).
Fake LLM, fake embedder, no network."""
import json

import pytest
from fastapi.testclient import TestClient

from app import db, editor, jobs, llm, memory, render, resume, tailor
from tests.test_tailor import JOB, MASTER, SRC, FakeLLM, apply, ids
from tests.test_tailor import client, master  # noqa: F401 - fixtures

CUT = "Cut monthly reporting time by 40% with SQL automation"
MINE = "Built 12 Tableau dashboards the sales team used every week"


class EditorLLM(FakeLLM):
    """Also answers "Suggest alternatives"."""
    def __init__(self, alloc=None, rewrites=None, alternatives=None):
        super().__init__(alloc, rewrites)
        self.alternatives = alternatives or []

    def complete(self, system, prompt, json_schema=None):
        if json_schema is editor.ALT_SCHEMA:
            self.calls.append(prompt)
            return {"alternatives": self.alternatives}
        return super().complete(system, prompt, json_schema)


def tailored(client, monkeypatch, master, fake=None, job=None):
    """Apply to a job and return (resume id, editor state, the fake LLM)."""
    b = ids(master)
    fake = fake or EditorLLM([{"id": i, "relevance": 8} for i in b.values()],
                             [{"source_id": b[SRC], "text": "Designed 12 Tableau dashboards for the sales team"}])
    monkeypatch.setattr(llm, "current", lambda: fake)
    job_id, _ = jobs.ingest(dict(job or JOB), source="greenhouse")
    rid = apply(client, job_id)["result"]["resume"]["id"]
    return rid, client.get(f"/api/resumes/{rid}/editor").json(), fake


def bullets(content):
    return {b["source_id"]: b for e in content["experience"] for b in e["bullets"]}


def put(client, rid, content):
    r = client.put(f"/api/resumes/{rid}/content", json={"content": content})
    assert r.status_code == 200, r.text
    return r.json()


def test_the_editor_gets_the_page_with_every_line_addressable(client, master, monkeypatch):
    rid, st, _ = tailored(client, monkeypatch, master)
    assert st["editable"] and st["pages"] == 1 and st["page"]["size"]
    for b in bullets(st["content"]).values():
        assert f'data-source-id="{b["source_id"]}"' in st["html"]
    skill = st["content"]["skills"]["technical"][0]
    assert f'<span data-source-id="{skill["source_id"]}">{skill["text"]}</span>' in st["html"]
    assert 'data-section="experience"' in st["html"]


def test_rewording_a_line_is_saved_drawn_and_remembered(client, master, monkeypatch):
    b = ids(master)
    rid, st, _ = tailored(client, monkeypatch, master)
    c = st["content"]
    bullets(c)[b[SRC]]["text"] = "  " + MINE + "  "
    st = put(client, rid, c)
    line = bullets(st["content"])[b[SRC]]
    assert line["text"] == MINE and line["edited"] and line["user_flags"] == []
    assert line["original"] == SRC and st["edited"] == 1
    assert MINE in st["html"]
    assert client.get(f"/api/resumes/{rid}/pdf").content[:5] == b"%PDF-"
    with db.connect() as con:
        rows = [dict(r) for r in con.execute("SELECT * FROM edit_memory")]
    assert len(rows) == 1
    assert rows[0]["source_item_id"] == b[SRC] and rows[0]["user_wording"] == MINE
    assert rows[0]["llm_wording"] == "Designed 12 Tableau dashboards for the sales team"
    assert rows[0]["job_title"] == "Data Analyst" and rows[0]["created"]
    # a second change to the same line on the same resume replaces the first
    bullets(st["content"])[b[SRC]]["text"] = MINE + " and month"
    put(client, rid, st["content"])
    assert memory.times_written(b[SRC], MINE) == 0
    assert memory.times_written(b[SRC], MINE + " and month") == 1
    # putting the app's own wording back is not an edit
    c = client.get(f"/api/resumes/{rid}/editor").json()["content"]
    bullets(c)[b[SRC]]["text"] = "Designed 12 Tableau dashboards for the sales team"
    st = put(client, rid, c)
    assert "edited" not in bullets(st["content"])[b[SRC]] and st["edited"] == 0
    with db.connect() as con:
        assert con.execute("SELECT COUNT(*) n FROM edit_memory").fetchone()["n"] == 0


def test_an_edit_shows_up_as_preferred_wording_on_the_next_resume(client, master, monkeypatch):
    """The milestone's done condition."""
    b = ids(master)
    rid, st, _ = tailored(client, monkeypatch, master)
    bullets(st["content"])[b[SRC]]["text"] = MINE
    put(client, rid, st["content"])

    # the next job: the LLM is shown the user's wording next to that bullet...
    second = EditorLLM([{"id": i, "relevance": 8} for i in b.values()],
                       [{"source_id": b[SRC], "text": MINE}])
    rid2, st2, _ = tailored(client, monkeypatch, master, second,
                            {**JOB, "title": "BI Analyst", "url": "https://initech.example/jobs/2"})
    sent = second.calls[-1]
    assert f'[{b[SRC]}]' in sent and f'Wording the user chose for this bullet before: "{MINE}"' in sent
    assert "Recent edits the user made" in sent
    assert 'the app wrote: "Designed 12 Tableau dashboards for the sales team"' in sent
    # ...and the wording it adopts is printed and marked as remembered
    line = bullets(st2["content"])[b[SRC]]
    assert line["text"] == MINE and line["remembered"] and not line["flags"]
    assert any("wording you chose on an earlier resume" in n for n in st2["notes"])
    # the editor for a third resume offers it as a one-click choice
    third = EditorLLM([{"id": i, "relevance": 8} for i in b.values()], [])
    _, st3, _ = tailored(client, monkeypatch, master, third,
                         {**JOB, "title": "Reporting Analyst", "url": "https://initech.example/jobs/3"})
    assert bullets(st3["content"])[b[SRC]]["text"] == SRC
    assert [m["text"] for m in st3["memory"][str(b[SRC])]] == [MINE]
    assert st3["memory"][str(b[SRC])][0]["job_title"] in ("Data Analyst", "BI Analyst")


def test_facts_the_user_wrote_themselves_are_allowed_but_new_inventions_are_not(master):
    b = ids(master)
    mine = "Built 12 Tableau dashboards on Snowflake for the sales team"
    memory.record(1, None, b[SRC], SRC, mine, "Data Analyst")
    mem = memory.for_items([b[SRC]])
    alloc = {i: {"relevance": 8, "reason": ""} for i in b.values()}
    cfg = {"relevance": {"min": 4, "min_bullets": 0, "max_bullets_per_role": 5, "min_skills": 0,
                         "min_courses": 0, "max_courses_per_school": 6, "min_activities": 0},
           "layout": {"order": [], "new_grad_order": []}}
    c = tailor.build(master, alloc, JOB, cfg)
    stats = tailor.apply_rewrites(c, [
        {"source_id": b[SRC], "text": "Designed 12 Tableau dashboards on Snowflake for sales"},
        {"source_id": b[CUT], "text": "Cut monthly reporting time by 40% with SQL on Snowflake"}],
        master, JOB, mem)
    assert stats == {"used": 1, "reverted": 1, "rejected": 0}
    assert bullets(c)[b[CUT]]["text"] == CUT        # Snowflake is not this bullet's to claim


def test_the_users_own_wording_is_kept_but_flagged_when_it_adds_something(client, master, monkeypatch):
    b = ids(master)
    rid, st, _ = tailored(client, monkeypatch, master)
    bullets(st["content"])[b[CUT]]["text"] = "Cut monthly reporting time by 60% with SQL and Snowflake"
    st = put(client, rid, st["content"])
    line = bullets(st["content"])[b[CUT]]
    assert line["text"].endswith("Snowflake") and line["edited"]
    assert any("60" in f for f in line["user_flags"]) and any("Snowflake" in f for f in line["user_flags"])


def test_lines_can_be_reordered_hidden_and_restored_but_never_added(client, master, monkeypatch):
    b = ids(master)
    rid, st, _ = tailored(client, monkeypatch, master)
    c = st["content"]
    acme = c["experience"][0]
    first, second = acme["bullets"][0]["source_id"], acme["bullets"][1]["source_id"]
    acme["bullets"][0], acme["bullets"][1] = acme["bullets"][1], acme["bullets"][0]
    acme["bullets"][0]["hidden"] = True
    c["section_order"] = ["skills", "experience", "bogus", "skills"]
    c["experience"].reverse()
    # things the editor must refuse: a new line, a changed employer, a changed source id
    acme["bullets"].append({"source_id": 424242, "text": "Led a team of 8 engineers", "hidden": False})
    acme["bullets"].append({"text": "Won a Nobel Prize", "hidden": False})
    acme["employer"] = "Google"
    c["skills"]["technical"].append({"source_id": 515151, "text": "Kubernetes", "hidden": False})
    c["skills"]["technical"][0]["text"] = "Rust"
    c["contact"]["name"] = "Someone Else"
    st = put(client, rid, c)
    out = st["content"]
    assert [e["employer"] for e in out["experience"]] == ["Globex", "Acme Corp"]
    got = out["experience"][1]["bullets"]
    assert [x["source_id"] for x in got][:2] == [second, first] and got[0]["hidden"] is True
    assert len(got) == 3 and all(x["source_id"] in b.values() for x in got)
    assert out["section_order"][:2] == ["skills", "experience"] and "bogus" not in out["section_order"]
    assert sorted(out["section_order"]) == sorted(render.SECTIONS)
    assert out["contact"]["name"] == "Dana Reyes"
    assert [s["text"] for s in out["skills"]["technical"]] != [] and "Rust" not in json.dumps(out)
    for text in ("8 engineers", "Nobel", "Google", "Kubernetes", "Someone Else"):
        assert text not in st["html"]
    assert st["html"].index(">Skills<") < st["html"].index(">Experience<")
    hidden_text = got[0]["text"]
    assert hidden_text not in st["html"]
    # restore
    got[0]["hidden"] = False
    st = put(client, rid, out)
    assert hidden_text in st["html"]
    # a reply that leaves a line out does not delete it
    out = st["content"]
    out["experience"][1]["bullets"] = out["experience"][1]["bullets"][:1]
    st = put(client, rid, out)
    assert len(st["content"]["experience"][1]["bullets"]) == 3
    assert put(client, rid, None)["content"] == st["content"]      # junk changes nothing
    assert put(client, rid, {"experience": "x", "skills": [], "section_order": 5})["content"] == st["content"]


def test_alternatives_are_checked_before_they_are_shown(client, master, monkeypatch):
    b = ids(master)
    fake = EditorLLM([{"id": i, "relevance": 8} for i in b.values()], [], alternatives=[
        "Created 12 Tableau dashboards for the sales team",
        "Built 12 dashboards in Tableau and Power BI",          # invented tool
        "Delivered 20 Tableau dashboards to the sales team",    # invented number
        "created 12 tableau dashboards for the sales team.",    # the first one again
        SRC])                                                    # what the line already says
    rid, st, _ = tailored(client, monkeypatch, master, fake)
    r = client.post(f"/api/resumes/{rid}/alternatives", json={"source_id": b[SRC]})
    assert r.status_code == 200, r.text
    assert r.json()["alternatives"] == ["Created 12 Tableau dashboards for the sales team"]
    assert r.json()["rejected"] == 2
    assert "Original line (the only source of facts) from Data Analyst, Acme Corp" in fake.calls[-1]
    assert client.post(f"/api/resumes/{rid}/alternatives", json={"source_id": 999}).status_code == 404
    assert client.post(f"/api/resumes/{rid}/alternatives", json={}).status_code == 400
    monkeypatch.setattr(llm, "current", lambda: (_ for _ in ()).throw(llm.LLMError("Ollama is not running")))
    assert client.post(f"/api/resumes/{rid}/alternatives", json={"source_id": b[SRC]}).status_code == 409


def test_the_same_edit_twice_offers_to_update_the_master_resume(client, master, monkeypatch):
    b = ids(master)
    rid, st, _ = tailored(client, monkeypatch, master)
    bullets(st["content"])[b[SRC]]["text"] = MINE
    assert put(client, rid, st["content"])["offers"] == []           # once is not a habit
    rid2, st2, _ = tailored(client, monkeypatch, master, None,
                            {**JOB, "title": "BI Analyst", "url": "https://initech.example/jobs/2"})
    bullets(st2["content"])[b[SRC]]["text"] = MINE.upper()           # same wording, different case
    out = put(client, rid2, st2["content"])
    assert out["offers"] == [{"source_id": b[SRC], "wording": MINE.upper(), "master": SRC}]

    # "Not now" is remembered: the offer is not made again
    no = client.post(f"/api/resumes/{rid2}/master-offer",
                     json={"source_id": b[SRC], "wording": MINE.upper(), "accept": False})
    assert no.status_code == 200 and ids(resume.load()).get(SRC) == b[SRC]
    bullets(out["content"])[b[SRC]]["text"] = MINE
    assert put(client, rid2, out["content"])["offers"] == []

    # saying yes rewrites that one master item and keeps its id
    yes = client.post(f"/api/resumes/{rid2}/master-offer",
                      json={"source_id": b[SRC], "wording": MINE, "accept": True})
    assert yes.status_code == 200, yes.text
    assert ids(resume.load())[MINE] == b[SRC]
    assert bullets(yes.json()["content"])[b[SRC]]["original"] == MINE
    # only wording the user really saved can be written to the master resume
    bad = client.post(f"/api/resumes/{rid2}/master-offer",
                      json={"source_id": b[SRC], "wording": "Ran the company", "accept": True})
    assert bad.status_code == 409 and ids(resume.load())[MINE] == b[SRC]


def test_tailoring_again_keeps_the_edits_as_memory(client, master, monkeypatch):
    b = ids(master)
    rid, st, fake = tailored(client, monkeypatch, master)
    bullets(st["content"])[b[SRC]]["text"] = MINE
    put(client, rid, st["content"])
    job_id = st["job_id"]
    d = apply(client, job_id, {"again": True})
    assert d["result"]["resume"]["id"] == rid and d["result"]["resume"]["edited"] == 0
    assert f'before: "{MINE}"' in fake.calls[-1]
    st = client.get(f"/api/resumes/{rid}/editor").json()
    assert [m["text"] for m in st["memory"][str(b[SRC])]] == [MINE]


def test_activity_lines_can_be_reworded_too(client, monkeypatch):
    m = resume.save({**MASTER, "activities": ["President of the Chess Club"]})
    rid, st, _ = tailored(client, monkeypatch, m)
    act = st["content"]["activities"][0]
    act["hidden"] = False
    act["text"] = "President of the Chess Club, running weekly meetings"
    st = put(client, rid, st["content"])
    act = st["content"]["activities"][0]
    assert act["original"] == "President of the Chess Club" and act["edited"]
    assert "running weekly meetings" in st["html"]
    assert memory.times_written(act["source_id"], act["text"]) == 1


def test_only_tailored_resumes_open_in_the_editor(client, master, monkeypatch):
    monkeypatch.setattr(llm, "current", lambda: FakeLLM(alloc=None))
    strong, _ = jobs.ingest(dict(JOB), source="greenhouse")
    weak, _ = jobs.ingest({"title": "Line Cook", "company": "Diner", "location": "Nome, AK",
                           "description": "Cook breakfast.", "url": "https://diner.example/cook"},
                          source="greenhouse")
    with db.connect() as con:
        con.execute("UPDATE jobs SET total=900 WHERE id=?", (strong,))
        con.execute("UPDATE jobs SET total=100 WHERE id=?", (weak,))
    res = apply(client, weak)["result"]
    assert res["mode"] == "master" and res["resume"]["editable"] is False
    rid = res["resume"]["id"]
    assert client.get(f"/api/resumes/{rid}/editor").status_code == 409
    assert client.put(f"/api/resumes/{rid}/content", json={"content": {}}).status_code == 409
    assert client.get("/api/resumes/999/editor").status_code == 404
    assert client.put("/api/resumes/999/content", json={"content": {}}).status_code == 404


def test_memory_lists_newest_first_without_repeats():
    memory.record(1, None, 7, "a", "First wording", "Job A")
    memory.record(2, None, 7, "a", "Second wording", "Job B")
    memory.record(3, None, 7, "a", "second wording.", "Job C")
    memory.record(3, None, 8, "same", "same", "Job C")
    got = memory.for_items([7, 8, "x", True], per_item=5)
    assert [m["text"] for m in got[7]] == ["second wording.", "First wording"]
    assert [m["text"] for m in memory.for_items([7], exclude_resume=3)[7]] == ["Second wording", "First wording"]
    assert memory.times_written(7, "SECOND wording") == 2
    assert [e["after"] for e in memory.recent(5)] == ["second wording.", "First wording"]
    assert memory.for_items([]) == {} and memory.recent(0) == []


def test_a_line_break_in_stored_text_is_not_mistaken_for_an_edit(client, monkeypatch):
    m = resume.save({**MASTER, "experience": [{**MASTER["experience"][0],
                     "bullets": ["Built 12 dashboards in Tableau \nfor the sales team"]}]})
    rid, st, _ = tailored(client, monkeypatch, m, EditorLLM(
        [{"id": i, "relevance": 8} for i in ids(m).values()], []))
    st["content"]["skills"]["technical"][0]["hidden"] = True      # any unrelated change
    st = put(client, rid, st["content"])
    assert st["edited"] == 0
    with db.connect() as con:
        assert con.execute("SELECT COUNT(*) n FROM edit_memory").fetchone()["n"] == 0


# ---- "Add a resume": compare and add, never replace -----------------------------------

OTHER = {
    "contact": {"name": "Dana R.", "phone": "555-0100", "links": ["github.com/dana"]},
    "experience": [
        {"employer": "ACME Corp.", "title": "Data Analyst", "start": "2019", "location": "Austin",
         "bullets": ["built 12 dashboards in Tableau for the sales team.",      # already there
                     "Trained 5 analysts on SQL"]},
        {"employer": "Globex Inc", "title": "Summer Intern",                    # same job, other heading
         "bullets": ["Cleaned survey data in Python", ]},
        {"employer": "Hooli", "title": "Data Engineer", "start": "2024",
         "bullets": ["Moved 3 pipelines to Airflow"]},
    ],
    "education": [{"school": "UT Austin", "degree": "BA", "gpa": "3.9", "coursework": ["Regression"]},
                  {"school": "Rice University", "degree": "MS"}],
    "projects": [{"name": "Bike Share Map", "bullets": ["Mapped 2 years of trips"]}],
    "activities": ["Chess club treasurer"],
    "skills": {"technical": ["python", "Airflow", "C++"], "languages": [],
               "professional": ["SQL", "Mentoring"]},
    "certifications": [{"name": "tableau desktop specialist", "date": "2022"},
                       {"name": "AWS Cloud Practitioner"}],
}


def test_adding_a_resume_only_adds_what_is_missing(master):
    merged, added = resume.merge(master, OTHER)
    acme, globex, hooli = merged["experience"]
    # what was there keeps its wording, ids, order and fields
    assert merged["contact"]["name"] == "Dana Reyes" and merged["contact"]["phone"] == "555-0100"
    assert (acme["employer"], acme["start"], acme["location"]) == ("Acme Corp", "2021", "Austin")
    assert [b["text"] for b in acme["bullets"]] == MASTER["experience"][0]["bullets"] + ["Trained 5 analysts on SQL"]
    assert [b["id"] for b in acme["bullets"][:3]] == [b["id"] for b in master["experience"][0]["bullets"]]
    assert acme["bullets"][3]["_new"] and "_new" not in acme["bullets"][0] and "_new" not in acme
    assert globex["title"] == "Intern" and len(globex["bullets"]) == 1     # matched by its bullets
    assert hooli["_new"] and hooli["id"] is None and hooli["bullets"][0]["_new"]
    ut, rice = merged["education"]
    assert (ut["degree"], ut["gpa"]) == ("BS", "3.9") and [c["text"] for c in ut["coursework"]] == ["Regression"]
    assert rice["_new"] and merged["projects"][0]["_new"]
    assert [s["text"] for s in merged["skills"]["technical"]] == ["Python", "SQL", "Tableau", "Airflow", "C++"]
    assert [s["text"] for s in merged["skills"]["professional"]] == ["Public speaking", "Mentoring"]
    certs = merged["certifications"]
    assert (certs[0]["name"], certs[0]["date"]) == ("Tableau Desktop Specialist", "2022")
    assert certs[1]["name"] == "AWS Cloud Practitioner"
    assert added == {"roles": 1, "bullets": 3, "education": 1, "courses": 1, "projects": 1,
                     "activities": 1, "skills": 3, "certifications": 1, "contact": 2}
    # saving the result keeps every old id and creates the new items
    saved = resume.save(merged)
    assert ids(saved)[SRC] == ids(master)[SRC] and "Trained 5 analysts on SQL" in ids(saved)
    # adding the same resume twice adds nothing more
    assert not any(resume.merge(saved, OTHER)[1].values())
    # and adding to nothing gives the other resume
    assert resume.merge({}, OTHER)[0]["experience"][0]["employer"] == "ACME Corp."


def test_c_and_c_plus_plus_stay_apart_when_comparing():
    cur = {"skills": {"technical": ["C"]}}
    merged, added = resume.merge(cur, {"skills": {"technical": ["c", "C++", "C#"]}})
    assert [s["text"] for s in merged["skills"]["technical"]] == ["C", "C++", "C#"] and added["skills"] == 2


def test_the_parse_endpoint_merges_into_the_resume_on_screen(client, master, monkeypatch):
    class Reader:
        def complete(self, system, prompt, json_schema=None):
            return OTHER
    monkeypatch.setattr(llm, "current", lambda: Reader())
    r = client.post("/api/resume/parse", data={"text": "another resume", "merge_into": json.dumps(master)})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["added"]["roles"] == 1 and len(out["resume"]["experience"]) == 3
    assert out["resume"]["experience"][0]["bullets"][0]["text"] == SRC
    assert ids(resume.load()) == ids(master)                      # nothing is saved yet
    # a plain-language addition puts the new role first
    r = client.post("/api/resume/parse", data={"text": "x", "addition": "true", "merge_into": json.dumps(master)})
    assert r.json()["resume"]["experience"][0]["employer"] == "Hooli"
    # without merge_into (first run) the parse comes back as it is
    r = client.post("/api/resume/parse", data={"text": "x"})
    assert "added" not in r.json() and r.json()["resume"]["contact"]["name"] == "Dana R."
    assert client.post("/api/resume/parse", data={"text": "x", "merge_into": "[1]"}).status_code == 400


def test_generate_new_resume_runs_the_tailoring_again(client, master, monkeypatch):
    rid, st, fake = tailored(client, monkeypatch, master)
    calls = len(fake.calls)
    d = apply(client, st["job_id"], {"tailor": True})
    assert len(fake.calls) > calls and d["result"]["mode"] == "tailored"
    assert d["result"]["resume"]["id"] == rid and len(client.get("/api/resumes").json()) == 1


# ---- every change to the specs re-checks what postings ask for -------------------------

NEEDS = ("Requirements: Python, SQL and Kubernetes experience. Bachelor's degree. "
         "You will build dashboards for the analytics team.")


def test_adding_to_the_specs_rechecks_the_missing_items_on_today(client, master):
    job_id, _ = jobs.ingest({**JOB, "description": NEEDS}, source="greenhouse")
    client.post("/api/rescore")      # the fixture saved the resume without going through the API
    before = client.get("/api/jobs?view=today").json()[0]["qual"]
    assert before["skills"]["missing"] == ["Kubernetes"]
    # add the skill to the master resume, the way "Add a resume" or the editor would
    merged, added = resume.merge(master, {"skills": {"technical": ["Kubernetes"]}})
    assert added["skills"] == 1
    r = client.put("/api/resume", json=merged)
    assert r.status_code == 200, r.text
    check = r.json()["recheck"]
    assert check["today"] == 1 and check["rescored"] == 1 and check["skills_now_met"] == ["Kubernetes"]
    after = client.get("/api/jobs?view=today").json()[0]["qual"]
    assert after["skills"]["missing"] == [] and after["score"] >= before["score"]
    assert client.get(f"/api/jobs/{job_id}").json()["qual"]["skills"]["missing"] == []
    # taking it away again is noticed too, and every spec endpoint reports the check
    r = client.put("/api/resume", json=master)
    assert r.json()["recheck"]["skills_now_met"] == []
    assert client.get("/api/jobs?view=today").json()[0]["qual"]["skills"]["missing"] == ["Kubernetes"]
    for r in (client.put("/api/preferences", json={"areas": ["Austin, TX"], "titles": ["Data Analyst"],
                                                   "companies": [], "income": 90000}),
              client.post("/api/examples", data={"text": "Analyst who builds dashboards in SQL"}),
              client.put("/api/qualifications", json={"education_level": None, "years": 2}),
              client.post("/api/rescore")):
        body = r.json()
        assert (body.get("recheck") or body)["today"] == 1, body
