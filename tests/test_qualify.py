"""Qualification buckets: reading education, years and skills from a posting and
from the resume, and sorting postings into "you qualify" and "asks for more"."""
import pytest
from fastapi.testclient import TestClient

from app import config, db, geo, jobs, qualify, resume, specs

CFG = config.qualifications()
FINDER = qualify.Skills(CFG["skills"])
GRAD = {"education_level": 3, "years": 0, "skills": ["C", "C++", "Python"]}

POSTING = """About the role
We build robots.
Requirements:
- BS or MS in Computer Science or related field
- 5+ years of experience with C/C++ and Python
- Experience with RTOS. You can excel here; make the rest of us better.
Preferred Qualifications
- PhD in robotics
- 8 years with Rust
Kubernetes is a plus."""


def ev(title, text, mine=GRAD):
    return qualify.evaluate(title, text, mine, FINDER, CFG)


# ---- reading a posting ----------------------------------------------------------

def test_preferred_lines_are_not_requirements():
    required, preferred = qualify.split_requirements(POSTING)
    assert "5+ years" in required and "BS or MS" in required
    assert "PhD" in preferred and "Rust" in preferred and "Kubernetes" in preferred
    assert "PhD" not in required and "Kubernetes" not in required


def test_the_lowest_acceptable_degree_is_the_requirement():
    assert ev("Engineer", "BS or MS in Computer Science required.")["education"]["asked"] == 3
    assert ev("Engineer", "Master's degree in EE required.")["education"]["asked"] == 4
    assert ev("Engineer", "Ph.D. in physics.")["education"]["asked"] == 5
    assert ev("Engineer", "Bachelor’s degree; Master's preferred.")["education"]["asked"] == 3
    # not degrees
    assert ev("Engineer", "Proficient in MS Office. Be a scrum master.")["education"]["asked"] is None


def test_years_are_read_from_experience_sentences_only():
    assert qualify.years_asked("5+ years of experience in C++") == 5
    assert qualify.years_asked("3-5 years of professional experience") == 3
    assert qualify.years_asked("At least three years of experience") == 3
    assert qualify.years_asked("2+ yrs experience with RTOS. 4+ years of embedded experience") == 4
    assert qualify.years_asked("We have served customers for 25 years.") is None
    assert qualify.years_asked("Pays $120,000 a year") is None


def test_skills_are_found_by_name_not_by_ordinary_words():
    found = FINDER.find("C/C++, Python and SPI. You can excel; take a rest, react quickly, go far.")
    assert found == ["C", "C++", "Python", "Communication protocols"]
    assert FINDER.find("Objective-C and C# only") == ["C#"]
    assert "Assembly" in FINDER.find("MIPS") and "Git" in FINDER.find("we use git daily")


def test_the_title_alone_can_say_senior_or_new_grad():
    assert ev("Senior Firmware Engineer", "Write firmware.")["experience"]["asked"] == 5
    assert ev("Software Engineer II", "")["experience"]["asked"] == 2
    new_grad = ev("Software Engineer, New Grad", "5 years of experience is typical on the team.")
    assert new_grad["experience"]["asked"] == 0 and new_grad["experience"]["match"] == 1


# ---- the decision ------------------------------------------------------------------

def test_a_new_graduate_qualifies_for_entry_roles():
    q = ev("Embedded Software Engineer", "Bachelor's degree in CS. 0-1 years of experience. C and Python.")
    assert q["qualifies"] and q["gaps"] == [] and q["score"] == 1
    assert ev("Software Engineer", "")["qualifies"]            # nothing asked, nothing against you
    assert ev("Software Engineer", "")["found_requirements"] is False


def test_a_posting_asking_for_more_goes_to_the_other_list():
    q = ev("Embedded Software Engineer", POSTING)
    assert not q["qualifies"]
    assert q["education"]["match"] == 1 and q["experience"]["match"] == 0
    assert q["skills"]["missing"] == ["RTOS"] and q["skills"]["asked"] == ["C", "C++", "Python", "RTOS"]
    assert any("5+ years" in g for g in q["gaps"]) and any("RTOS" in g for g in q["gaps"])


def test_education_weighs_more_than_years():
    """The same graduate: a degree gap sinks a posting that a years gap alone does not."""
    assert CFG["weights"]["education"] > CFG["weights"]["experience"]
    years_gap = ev("Engineer", "Bachelor's degree. 2+ years of experience. Python.")
    degree_gap = ev("Engineer", "Master's degree required. No experience needed. Python.")
    assert years_gap["score"] > degree_gap["score"]
    assert years_gap["qualifies"] and not degree_gap["qualifies"]
    assert "master's degree" in degree_gap["gaps"][0]


def test_more_of_your_own_changes_the_answer():
    senior = {"education_level": 4, "years": 6, "skills": ["C", "C++", "Python", "RTOS"]}
    assert ev("Embedded Software Engineer", POSTING, senior)["qualifies"]


# ---- your side, read from the resume ---------------------------------------------------

MASTER = {
    "contact": {"name": "Sam Lee"},
    "experience": [
        {"employer": "Math Lab", "title": "Math Tutor", "start": "November 2022",
         "end": "August 2024", "bullets": ["Tutored calculus"]},
        {"employer": "Acme", "title": "Embedded Software Engineer", "start": "June 2019",
         "end": "May 2020", "bullets": ["Wrote firmware in C for STM32 boards"]},
    ],
    "education": [
        {"school": "Columbia University", "degree": "", "field": "Computer Science",
         "start": "September 2025", "end": "Present",
         "details": "Coursework: Data Structures with Java. Raspberry Pi Speaker Project"},
        {"school": "Santa Monica College", "degree": "", "field": "Computer Science",
         "start": "2021", "end": "2025", "details": "Assembly Language"},
    ],
    "skills": {"technical": ["C", "C++", "MIPS"], "languages": ["Korean"],
               "professional": ["Multimeter Reading", "Origami"]},
    "certifications": [],
}


@pytest.fixture
def saved(monkeypatch):
    monkeypatch.setattr(geo, "geocode", lambda p, **k: None)
    monkeypatch.setattr(specs.geo, "geocode", lambda p, **k: None)
    specs.save_preferences({"titles": ["Embedded Software Engineer"], "areas": [],
                            "companies": [], "income": 100000})
    resume.save(MASTER)


def test_profile_is_tokenized_from_the_resume_and_saved(saved):
    p = qualify.profile()
    # a degree in progress at a university counts as an earned bachelor's
    assert p["education_level"] == 3 and p["computed"]["education_source"] == "Columbia University"
    # only the role in the target field counts toward years
    assert p["years"] == 1.0 and p["computed"]["years_all_roles"] == 2.8
    assert [r["counts"] for r in p["computed"]["roles"]] == [False, True]
    for skill in ("C", "C++", "Assembly", "Java", "Raspberry Pi", "Data structures",
                  "Lab equipment", "Microcontrollers", "Embedded systems", "Origami"):
        assert skill in p["skills"], skill
    assert "Korean" not in p["skills"] and "Python" not in p["skills"]
    assert db.get_state("qualifications")                     # saved as a value


def test_overrides_win_and_can_be_cleared(saved):
    assert qualify.set_overrides(education_level=4, years=3)["education_level"] == 4
    assert qualify.refresh()["years"] == 3                    # a refresh keeps them
    assert qualify.set_overrides()["education_level"] == 3
    with pytest.raises(ValueError):
        qualify.set_overrides(education_level=9)


def test_jobs_are_sorted_into_the_two_lists_and_resorted_on_change(saved):
    from app.main import app
    client = TestClient(app)
    fit, _ = jobs.ingest({"title": "Embedded Software Engineer", "company": "A", "location": "Remote",
                          "description": "Requirements: Bachelor's degree. C and C++."}, source="greenhouse")
    over, _ = jobs.ingest({"title": "Embedded Software Engineer", "company": "B", "location": "Remote",
                           "description": "Requirements: Master's degree in EE. 6+ years of experience."},
                          source="greenhouse")
    today = {j["id"]: j["qual"] for j in client.get("/api/jobs?view=today").json()}
    assert today[fit]["qualifies"] is True and today[over]["qualifies"] is False
    assert client.get(f"/api/jobs/{over}").json()["qual"]["education"]["asked_label"] == "Master's degree"

    r = client.put("/api/qualifications", json={"education_level": 4, "years": 6})
    assert r.status_code == 200 and r.json()["rescored"] == 2
    assert client.get(f"/api/jobs/{over}").json()["qual"]["qualifies"] is True
    assert client.put("/api/qualifications", json={"years": -1}).status_code == 400

    # a job stored before this feature gets its answer the first time it is listed
    with db.connect() as con:
        con.execute("UPDATE jobs SET qual=NULL")
    assert all(j["qual"] for j in client.get("/api/jobs?view=today").json())
