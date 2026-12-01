"""Regression tests for the problems the milestone 2 stress test found:
junk web-search results, missed target companies, wrongly merged jobs,
overwritten pasted jobs, and bad numbers breaking scoring."""
import pytest
from fastapi.testclient import TestClient

from app import config, db, discovery, geo, jobs, scoring, specs
from app.sources import company

CFG = config.scoring()


@pytest.fixture(autouse=True)
def no_map_lookups(monkeypatch):
    monkeypatch.setattr(geo, "geocode", lambda place, **k: None)


@pytest.fixture
def client(monkeypatch):
    from app import main
    monkeypatch.setattr(main.os, "kill", lambda *a: None)
    return TestClient(main.app, raise_server_exceptions=False)


class Searcher:
    def __init__(self, results):
        self.results = results

    def search(self, query, n=10):
        return self.results


def hit(title, url):
    return {"title": title, "url": url, "snippet": ""}


# ---- target companies under their posting names ------------------------------

@pytest.mark.parametrize("target, posting, aliases, want", [
    ("Samsung", "Samsung Electronics America", [], True),
    ("LG", "LG Electronics", [], True),
    ("Chase", "JPMorgan Chase & Co.", [], True),
    ("NASA", "NASA Jet Propulsion Laboratory", [], True),
    ("Bank Of America", "Bank of America Corporation", [], True),
    ("Chase", "JPMorganChase", ["JPMorganChase"], True),
    ("Alphabet", "Google", ["Google"], True),
    ("Alphabet", "Google", [], False),
    ("Apple", "Applebee's", [], False),          # words, not letters
    ("Bank Of America", "Bank", [], False),      # the posting must hold the whole target
    ("Société Générale", "Societe Generale", [], True),
])
def test_company_names_match_as_word_tokens(target, posting, aliases, want):
    assert bool(scoring.company_matches(posting, target, aliases)) is want


def test_aliases_file_reaches_the_score():
    specs.save_preferences({"companies": ["Apple", "Alphabet", "Chase"], "titles": ["x"]})
    ctx = jobs.context()
    score, note = scoring.score_company("Google", ctx["companies"], CFG)
    assert score == 900 and "matched to Alphabet" in note
    assert scoring.score_company("JPMorganChase", ctx["companies"], CFG)[0] == 800
    assert scoring.score_company("Initech", ctx["companies"], CFG)[0] == 0


# ---- jobs that must not be merged --------------------------------------------

@pytest.mark.parametrize("a, b", [
    ("C++ Developer", "C# Developer"), ("C++ Developer", "C Developer"),
    ("Group Product Manager", "Product Manager"), (".NET Developer", "Net Developer"),
    ("Co-Founder", "Founder"),
])
def test_different_titles_get_different_keys(a, b):
    assert jobs.dedup_key("Acme", a, "Austin, TX") != jobs.dedup_key("Acme", b, "Austin, TX")


def test_same_job_still_merges_across_spellings():
    k = jobs.dedup_key
    assert k("Acme, Inc.", "Firmware Engineer", "Austin, TX") == k("ACME", "firmware  engineer", "Austin, Travis County")


def test_postings_with_no_company_merge_only_when_their_text_matches():
    k = jobs.dedup_key
    assert k("", "Engineer", "Austin", "Build robots.") != k("", "Engineer", "Austin", "Trade bonds.")
    assert k("", "Engineer", "Austin", "Build robots.") == k("", "Engineer", "Austin", "Build robots.")


def test_two_pasted_jobs_without_titles_are_both_kept(client):
    specs.save_preferences({"titles": ["Engineer"]})
    a = client.post("/api/jobs/manual", json={"description": "Firmware role at a robotics startup."}).json()
    b = client.post("/api/jobs/manual", json={"description": "Quant developer at a hedge fund."}).json()
    assert a["job"]["id"] != b["job"]["id"]
    assert len(client.get("/api/jobs?view=history").json()) == 2


# ---- bad numbers --------------------------------------------------------------

def test_unusable_salaries_and_coordinates_are_dropped_at_the_door():
    specs.save_preferences({"titles": ["Engineer"], "income": 100000})
    job_id, _ = jobs.ingest({"title": "Engineer", "company": "Acme", "location": "Austin",
                             "description": "d", "salary_min": "lots", "salary_max": float("nan"),
                             "lat": "north", "lon": 999, "url": "javascript:alert(1)"}, source="adzuna")
    j = jobs.get(job_id)
    assert j["salary_min"] is None and j["salary_max"] is None and j["lat"] is None and j["url"] == ""
    assert j["components"]["income"]["note"] == "salary not listed"
    job_id, _ = jobs.ingest({"title": "Engineer 2", "company": "Acme", "location": "Austin",
                             "description": "d", "salary_min": 200000, "salary_max": 90000}, source="adzuna")
    assert (jobs.get(job_id)["salary_min"], jobs.get(job_id)["salary_max"]) == (90000, 200000)


@pytest.mark.parametrize("income", ["nan", "inf", -5, "a lot", float("inf")])
def test_bad_threshold_income_is_refused_and_nothing_breaks(client, income):
    specs.save_preferences({"titles": ["Engineer"], "income": 100000})
    jobs.ingest({"title": "Engineer", "company": "Acme", "description": "d"}, source="adzuna")
    body = {"titles": ["Engineer"], "income": income}
    r = client.put("/api/preferences", json=body) if income != float("inf") else \
        client.put("/api/preferences", content='{"titles":["Engineer"],"income":1e999}',
                   headers={"Content-Type": "application/json"})
    assert r.status_code == 400
    assert client.get("/api/preferences").json()["income"] == 100000
    assert client.post("/api/rescore").status_code == 200


def test_a_damaged_row_does_not_stop_everything_else_being_rescored(client):
    specs.save_preferences({"titles": ["Engineer"], "income": 100000})
    good, _ = jobs.ingest({"title": "Engineer", "company": "Acme", "description": "d"}, source="adzuna")
    bad, _ = jobs.ingest({"title": "Engineer", "company": "Globex", "description": "d"}, source="adzuna")
    with db.connect() as con:   # as an older version of the app could have stored it
        con.execute("UPDATE jobs SET salary_min='lots', embedding=x'00' WHERE id=?", (bad,))
        con.execute("INSERT OR REPLACE INTO preferences(kind, value, rank) VALUES('income', 'nan', 0)")
    assert client.get("/api/preferences").status_code == 200
    assert client.put("/api/preferences", json={"titles": ["Engineer"], "income": 90000}).status_code == 200
    assert jobs.get(good)["components"]["income"]["note"] == "salary not listed"


def test_small_numbers_the_llm_reads_as_salary_are_dropped():
    class LLM:
        def complete(self, system, prompt, schema=None):
            return {"title": "Engineer", "company": "Acme", "location": "Austin",
                    "salary_min": 180, "salary_max": 2500}
    f = jobs.extract_fields(LLM(), "Engineer at Acme. Team of 180 people, founded 2500 days ago.")
    assert f["salary_min"] is None and f["salary_max"] is None


# ---- web-search fallback: only real postings at the right company ------------

JUNK = "https://chasem.test/"
ARTICLE = "https://blog.test/masters"
LISTING = "https://www.glassdoor.com/Jobs/Chase-Software-Engineer-Jobs"
REAL = "https://careers.chase.test/jobs/42"


def web_pages(web):
    web.add(JUNK, "<h1>Chase Myers</h1><p>I am a software engineer who likes hiking.</p>")
    web.add(ARTICLE, "<p>Banks like Chase hire many a software engineer every year.</p>")
    web.add(LISTING, "<p>4,936 Chase software engineer jobs</p>")
    web.add(REAL, "<h1>Software Engineer</h1><p>Chase is hiring in New York. $150,000.</p>")
    return [hit("Chase Myers", JUNK), hit("Why get a master's in software engineering?", ARTICLE),
            hit("Chase Software Engineer Jobs | Glassdoor", LISTING),
            hit("Software Engineer - Chase Careers", REAL)]


def test_fallback_without_llm_rejects_personal_sites_articles_and_job_lists(web):
    out = company.fallback("Chase", ["Software Engineer"], Searcher(web_pages(web)))
    assert [(j["title"], j["url"]) for j in out] == [("Software Engineer", REAL)]
    assert LISTING not in web.calls            # job-list sites are not even fetched


def test_fallback_with_llm_trusts_its_verdict_then_checks_it(web):
    verdicts = {
        "Chase Myers": {"is_single_job_posting": False, "title": "", "company": "", "location": ""},
        "Banks like": {"is_single_job_posting": False, "title": "", "company": "", "location": ""},
        "is hiring": {"is_single_job_posting": True, "title": "Software Engineer",
                      "company": "JPMorgan Chase & Co.", "location": "New York, NY",
                      "salary_min": 150000, "salary_max": None},
    }
    judge = lambda text: next(v for k, v in verdicts.items() if k in text)
    out = company.fallback("Chase", ["Software Engineer"], Searcher(web_pages(web)), judge)
    assert len(out) == 1 and out[0]["url"] == REAL
    assert (out[0]["location"], out[0]["salary_min"]) == ("New York, NY", 150000)


def test_fallback_rejects_a_real_posting_from_another_company_or_another_role(web):
    web.add(REAL, "<h1>Pastry Chef</h1><p>Chase is hiring.</p>")
    results = [hit("Software Engineer - Chase Careers", REAL)]
    other_co = lambda text: {"is_single_job_posting": True, "title": "Software Engineer",
                             "company": "Chase Brass Industries", "location": ""}
    assert len(company.fallback("Chase", ["Software Engineer"], Searcher(results), other_co)) == 1  # 'Chase' is in the name
    wrong_co = lambda text: {"is_single_job_posting": True, "title": "Software Engineer",
                             "company": "Wells Fargo", "location": ""}
    assert company.fallback("Chase", ["Software Engineer"], Searcher(results), wrong_co) == []
    wrong_role = lambda text: {"is_single_job_posting": True, "title": "Pastry Chef",
                               "company": "Chase", "location": ""}
    assert company.fallback("Chase", ["Software Engineer"], Searcher(results), wrong_role) == []


def test_fallback_requires_text_similar_to_the_example_descriptions(web):
    from app import embeddings
    web.add(REAL, "<h1>Software Engineer</h1><p>Chase is hiring. Bake croissants daily.</p>")
    results = [hit("Software Engineer - Chase Careers", REAL)]
    far = [embeddings.embed_long("firmware microcontroller rtos spi i2c can bus")]
    near = [embeddings.embed_long("software engineer chase is hiring")]
    assert company.fallback("Chase", ["Software Engineer"], Searcher(results), example_vecs=far) == []
    assert len(company.fallback("Chase", ["Software Engineer"], Searcher(results), example_vecs=near)) == 1


# ---- smaller fixes ------------------------------------------------------------

def test_company_that_moves_job_systems_is_found_again(web):
    specs.save_preferences({"titles": ["Firmware Engineer"], "companies": ["Acme"]})
    gh = "https://boards-api.greenhouse.io/v1/boards/acme/jobs"
    web.add(gh, {"jobs": [{"title": "Firmware Engineer", "company_name": "Acme",
                           "location": {"name": "Austin"}, "content": "x",
                           "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/1"}]})
    discovery.start(background=False)
    assert company.get_row("Acme")["feed_type"] == "greenhouse"
    with db.connect() as con:
        con.execute("DELETE FROM page_cache")
    web.add(gh, "gone", status=404)
    web.add("https://api.lever.co/v0/postings/acme", [{
        "text": "Firmware Engineer II", "categories": {"location": "Austin"},
        "descriptionPlain": "x", "hostedUrl": "https://jobs.lever.co/acme/2"}])
    discovery.start(background=False)
    assert company.get_row("Acme")["feed_type"] == "lever"
    assert len(jobs.list_jobs("history")) == 2


def test_no_remote_is_not_remote():
    assert not geo.is_remote("On-site, no remote") and not geo.is_remote("Non-remote, Austin")
    assert geo.is_remote("Remote - US")


def test_bad_requests_get_a_plain_answer_not_a_crash(client):
    specs.save_preferences({"titles": ["Engineer"]})
    job_id, _ = jobs.ingest({"title": "Engineer", "company": "Acme", "description": "d"}, source="adzuna")
    assert client.post(f"/api/jobs/{job_id}/status", json={}).status_code == 400
    assert client.post("/api/jobs/manual", json={"description": "d", "title": ["a"]}).status_code == 400
    assert client.post("/api/jobs/manual", json={"description": "d", "title": 123}).status_code == 200
    assert client.post("/api/examples", files={"file": ("x.pdf", b"not a pdf", "application/pdf")}).status_code == 400
    assert client.post("/api/keys", json={"BRAVE_API_KEY": "a\nb"}).status_code == 400
    assert client.put("/api/phrases", json=["rtos", {"phrase": 5, "weight": 5}]).status_code == 200
    assert client.put("/api/preferences", json={"titles": [1, None, {}], "areas": "Austin"}).status_code == 200


# ---- Unsure recheck gives honest answers --------------------------------------

ADZ = "https://api.adzuna.com/v1/api/jobs/us/search/1"


def _adz(title, co):
    return {"title": title, "company": {"display_name": co}, "location": {"display_name": "Austin, TX"},
            "description": f"{title} at {co}", "redirect_url": f"https://www.adzuna.com/land/ad/{co}"}


def test_adzuna_job_missing_from_a_search_is_unconfirmed_not_missing(web, monkeypatch):
    monkeypatch.setenv("ADZUNA_APP_ID", "id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "key")
    specs.save_preferences({"titles": ["Firmware Engineer"]})
    job_id, _ = jobs.ingest({**__import__("app.sources.adzuna", fromlist=["x"]).parse(
        {"results": [_adz("Firmware Engineer", "Deepcorp")]})[0]})
    jobs.set_status(job_id, "unsure")
    web.add(ADZ, {"results": [_adz("Firmware Engineer", f"Other{i}") for i in range(20)]})
    discovery.recheck_unsure()
    assert jobs.get(job_id)["availability"] == "unconfirmed"
    with db.connect() as con:
        con.execute("DELETE FROM page_cache")
    web.add(ADZ, {"results": [_adz("Firmware Engineer", "Deepcorp"), "junk row", {"title": "x", "company": "y"}]})
    discovery.recheck_unsure()
    assert jobs.get(job_id)["availability"] == "open"


@pytest.mark.parametrize("page, want", [
    ("<h1>Software Engineer</h1><p>Globex is hiring in Austin.</p>", "open"),
    ("<h1>This position has been filled.</h1><p>Other roles: Software Engineer in Test</p>", "not_found"),
    ("<h1>Software Engineer</h1><p>This job is no longer accepting applications.</p>", "not_found"),
    ("<h1>Sorry, this job has expired</h1> Software Engineer", "not_found"),
    ("<h1>Software Engineer</h1><p>" + "Great team. " * 200 + "The previous role was filled quickly.</p>", "open"),
])
def test_posting_page_that_says_it_is_closed_is_not_called_open(web, page, want):
    specs.save_preferences({"titles": ["Software Engineer"]})
    url = "https://globex.test/jobs/77"
    job_id, _ = jobs.ingest({"title": "Software Engineer", "company": "Globex", "location": "Austin",
                             "description": "d", "url": url}, source="search")
    jobs.set_status(job_id, "unsure")
    web.add(url, page)
    discovery.recheck_unsure()
    assert jobs.get(job_id)["availability"] == want


def test_error_notes_never_carry_the_query_part_of_a_web_address():
    e = Exception("Client error '401' for url 'https://api.x.test/s?q=a&app_key=SECRET'")
    assert "SECRET" not in discovery._short(e) and "api.x.test/s" in discovery._short(e)


def test_one_city_under_its_common_spellings_is_one_place():
    k = jobs.dedup_key
    assert k("Acme", "Engineer", "New York, NY") == k("Acme", "Engineer", "New York City, NY") == k("Acme", "Engineer", "NYC")
    assert k("Acme", "Engineer", "San Francisco, CA") == k("Acme", "Engineer", "SF, CA")
    assert k("Acme", "Engineer", "Kansas City, MO") != k("Acme", "Engineer", "Kansas")


# ---- "Fetch the full posting" on Adzuna jobs ----------------------------------

from app import textutil

AD = "https://www.adzuna.com/details/123"
FULL = "We build radios. " + "You will write C and C++ for embedded Linux. " * 30
AD_PAGE = ('<html><nav>What? Where? Search</nav><script type="application/ld+json">[{"@type":"BreadcrumbList"}]</script>'
           '<script type="application/ld+json">{"@type":"JobPosting","title":"Firmware Engineer",'
           '"description":"&lt;p&gt;' + FULL + '&lt;/p&gt;"}</script>'
           '<section class="adp-body mx-4"><p>' + FULL + '</p></section>'
           '<aside>Similar jobs: Pastry Chef, Barista</aside></html>')


def _adzuna_job():
    specs.save_preferences({"titles": ["Firmware Engineer"]})
    job_id, _ = jobs.ingest({"title": "Firmware Engineer", "company": "Acme", "location": "Austin",
                             "description": FULL[:300], "url": AD}, source="adzuna")
    return job_id


def test_posting_text_takes_the_description_and_leaves_the_page_furniture():
    text = textutil.posting_text(AD_PAGE)
    assert text.startswith("We build radios.") and "Similar jobs" not in text and "What?" not in text
    only_section = AD_PAGE.replace('"@type":"JobPosting"', '"@type":"Thing"')
    assert textutil.posting_text(only_section).startswith("We build radios.")
    assert textutil.posting_text("<html><p>hello</p></html>") is None
    assert textutil.posting_text('<script type="application/ld+json">{broken</script>') is None


def test_fetch_full_replaces_the_snippet_and_rescoring_follows(client, web):
    job_id = _adzuna_job()
    web.add(AD, AD_PAGE)
    r = client.post(f"/api/jobs/{job_id}/fetch-full")
    assert r.status_code == 200 and r.json()["before"] == 300 and r.json()["after"] > 1000
    j = jobs.get(job_id)
    assert j["description"].startswith("We build radios.") and "Similar jobs" not in j["description"]
    # Pressing it again finds nothing new and says so, without changing anything.
    r = client.post(f"/api/jobs/{job_id}/fetch-full")
    assert r.status_code == 422 and "no more text" in r.json()["detail"]


@pytest.mark.parametrize("page, status, reason", [
    ("blocked", 403, "could not be opened"),
    ("<h1>This job has expired</h1>", 200, "closed"),
    ("<h1>Pastry Chef</h1> bake things", 200, "does not show this job"),
])
def test_fetch_full_explains_why_it_could_not(client, web, page, status, reason):
    job_id = _adzuna_job()
    web.add(AD, page, status=status)
    r = client.post(f"/api/jobs/{job_id}/fetch-full")
    assert r.status_code == 422 and reason in r.json()["detail"]
    assert jobs.get(job_id)["description"] == FULL[:300]      # the snippet is kept


def test_fetch_full_obeys_robots_and_missing_jobs(client, web):
    job_id = _adzuna_job()
    web.add("https://www.adzuna.com/robots.txt", "User-agent: *\nDisallow: /details/")
    web.add(AD, AD_PAGE)
    r = client.post(f"/api/jobs/{job_id}/fetch-full")
    assert r.status_code == 422 and "asks automated readers" in r.json()["detail"]
    assert AD not in web.calls
    assert client.post("/api/jobs/99999/fetch-full").status_code == 404


def test_pasted_full_text_is_saved_when_fetching_fails(client):
    job_id = _adzuna_job()
    assert client.put(f"/api/jobs/{job_id}/description", json={"description": "too short"}).status_code == 400
    r = client.put(f"/api/jobs/{job_id}/description", json={"description": FULL})
    assert r.status_code == 200 and r.json()["job"]["description"] == FULL.strip()
    assert client.put("/api/jobs/99999/description", json={"description": FULL}).status_code == 404


# ---- a posting whose requirements were never read --------------------------------------

REQS = ("We build radios. " * 30 + "\nMinimum Qualifications\n"
        "* Bachelor’s degree in computer science, computer engineering, or a related field\n"
        "* At least 3 years of work experience developing software in C/C++\n")
REQ_PAGE = ('<html><body><h1>Firmware Engineer</h1><section class="adp-body">'
            + REQS.replace("\n", "<br>") + "</section></body></html>")


def test_a_snippet_does_not_claim_the_posting_asks_for_nothing(client, web):
    job_id = _adzuna_job()
    q = jobs.get(job_id)["qual"]
    assert q["partial"] is True and q["education"]["asked"] is None
    assert client.get("/api/jobs?view=today").json()[0]["qual"]["partial"] is True
    assert jobs.snippet_ids() == [job_id]
    # once the whole posting is read, the education and years it asks for are found
    web.add(AD, REQ_PAGE)
    assert client.post(f"/api/jobs/{job_id}/fetch-full").status_code == 200
    q = jobs.get(job_id)["qual"]
    assert q["partial"] is False and q["education"]["asked_label"] == "Bachelor's degree"
    assert q["experience"]["asked"] == 3 and jobs.snippet_ids() == []
    # a posting from a company feed is never a snippet, however short
    other, _ = jobs.ingest({"title": "Firmware Engineer", "company": "Feedco", "description": "Short."},
                           source="greenhouse")
    assert jobs.get(other)["qual"]["partial"] is False


def test_the_search_reads_full_postings_left_over_from_earlier_runs(web):
    job_id = _adzuna_job()                  # stored by an earlier run, still a snippet
    web.add(AD, REQ_PAGE)
    discovery._enrich([], 5, jobs.context())
    j = jobs.get(job_id)
    assert j["qual"]["partial"] is False and j["qual"]["education"]["asked_label"] == "Bachelor's degree"
    calls = len(web.calls)
    discovery._enrich([], 5, jobs.context())    # nothing is waiting any more
    assert len(web.calls) == calls


def test_applying_reads_the_full_posting_before_tailoring(web, monkeypatch):
    from app import resume, tailor
    job_id = _adzuna_job()
    web.add(AD, REQ_PAGE)
    resume.save({"contact": {"name": "Dana"}, "experience": [
        {"employer": "Acme", "title": "Engineer", "bullets": ["Wrote C firmware for radios"]}]})
    seen = {}
    monkeypatch.setattr(tailor, "tailor", lambda job, *a, **k: seen.update(job) or
                        tailor.master_content(resume.load()))
    monkeypatch.setattr(tailor.render, "write_pdf", lambda content, path: 1)
    tailor.run(job_id, force_tailor=True)
    assert "Minimum Qualifications" in seen["description"]
    # and when the page cannot be read, tailoring still goes ahead on what is saved
    web.routes.clear()
    with db.connect() as con:
        con.execute("UPDATE jobs SET description='Short opening…', full_text=0 WHERE id=?", (job_id,))
        con.execute("DELETE FROM page_cache")
    tailor.run(job_id, force_tailor=True)
    assert seen["description"] == "Short opening…"
