"""FastAPI app: JSON API plus the static single-page UI. Local only."""
from __future__ import annotations

import json
import os
import signal
import threading
from datetime import date

from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from . import (config, db, discovery, editor, embeddings, jobs, labor, llm, llm_setup, news, people,  # noqa: I001
               qualify, render, resume, specs, tailor)

app = FastAPI(title="Job Hunt Assistant")
db.init()
jobs.migrate_keys()
# Nothing heavy happens at start (SPEC section 1): no search, no LLM request,
# and the text-matching model is loaded only when something first needs it.
# The user starts each search with a button on the Today page.
_unsure_rechecked = False     # the Unsure bucket is rechecked by the first job search


def _fail(e: Exception, code: int = 400):
    raise HTTPException(code, str(e))


def _llm():
    try:
        return llm.current()
    except llm.LLMError as e:
        _fail(e, 409)


# ---- overall state -----------------------------------------------------------

@app.get("/api/state")
def state():
    with db.connect() as con:
        has_examples = con.execute("SELECT 1 FROM example_descriptions LIMIT 1").fetchone() is not None
    steps = {
        "llm": llm.current_choice() is not None,
        "keys": db.get_state("keys_step_done") == "1",
        "prefs": specs.has_preferences(),
        "examples": has_examples,
        "resume": resume.has_resume(),
    }
    if all(steps.values()) and db.get_state("setup_complete") != "1":
        db.set_state("setup_complete", "1")
        db.set_state("first_boot_date", date.today().isoformat())
    e = embeddings.get()
    return {"setup_complete": db.get_state("setup_complete") == "1", "steps": steps,
            "llm": llm.current_choice(),
            "embedding": {"status": e.status, "error": e.error}}


# ---- LLM choice (SPEC 4.3) ---------------------------------------------------

@app.get("/api/llm/options")
def llm_options():
    return llm_setup.options()


@app.post("/api/llm/start-ollama")
def llm_start_ollama():
    return {"running": llm_setup.start_ollama()}


@app.post("/api/llm/pull")
def llm_pull(body: dict = Body(...)):
    tag = body.get("tag")
    if not isinstance(tag, str) or not tag.strip() or len(tag) > 200:
        _fail(Exception("Choose a model to download first."))
    return llm_setup.start_pull(tag.strip())


@app.get("/api/llm/pull")
def llm_pull_status():
    return llm_setup.pull_status()


def _llm_fields(body: dict) -> tuple[str, str, str]:
    """adapter, base URL and model from a request, or a plain 400."""
    vals = [body.get(k) for k in ("adapter", "base_url", "model")]
    if not all(isinstance(v, str) for v in vals):
        _fail(Exception("Choose an option and fill in its boxes first."))
    adapter, base, model = (v.strip() for v in vals)
    if adapter not in ("openai_compat", "anthropic"):
        _fail(Exception("That kind of LLM service is not one this app can use."))
    if not base.lower().startswith(("http://", "https://")) or len(base) > 500:
        _fail(Exception("The base URL must be a web address starting with http:// or https://."))
    if not model or len(model) > 200:
        _fail(Exception("Enter the model name."))
    return adapter, base, model


def _resolve_key(body: dict) -> str | None:
    if body.get("local"):
        return None
    if not isinstance(body.get("api_key"), (str, type(None))) or not isinstance(body.get("base_url"), str):
        _fail(Exception("The API key must be text."))
    return (body.get("api_key") or "").strip() or llm.get_key(body["base_url"])


@app.post("/api/llm/test")
def llm_test(body: dict = Body(...)):
    adapter, base, model = _llm_fields(body)
    return llm_setup.test_model(adapter, base, model, _resolve_key(body))


@app.post("/api/llm/choose")
def llm_choose(body: dict = Body(...)):
    adapter, base, model = _llm_fields(body)
    _resolve_key(body)
    key = (body.get("api_key") or "").strip()
    if key and not body.get("local"):
        try:
            llm.set_key(base, key)   # operating system keychain; never the database
        except Exception as e:  # noqa: BLE001
            _fail(Exception(f"Could not save the key to the system keychain: {e}"), 500)
    option = body.get("option") if isinstance(body.get("option"), str) else ""
    llm.save_choice(adapter, base, model, option[:40], bool(body.get("local")))
    embeddings.get().ensure_in_background()
    return {"ok": True, "llm": llm.current_choice()}


@app.post("/api/llm/models")
def llm_models(body: dict = Body(...)):
    """Ask a hosted service which models it offers, so nobody has to type a name."""
    try:
        adapter, base, _ = _llm_fields({**body, "model": "any"})
        return {"models": llm_setup.list_models(adapter, base, _resolve_key(body))}
    except llm.LLMError as e:
        _fail(e, 502)
    except (KeyError, AttributeError):
        _fail(Exception("Choose a service first."))


@app.get("/api/llm/health")
def llm_health():
    return llm_setup.health()


# ---- API keys for online sources (.env) --------------------------------------

@app.get("/api/keys")
def keys_get():
    return [{"key": k, "label": v[0], "signup": v[1], "enables": v[2],
             "present": bool(config.env(k)), "optional": k in config.OPTIONAL_KEYS}
            for k, v in {**config.API_KEYS, **config.OPTIONAL_KEYS}.items()]


@app.post("/api/keys")
def keys_set(body: dict = Body(...)):
    for k, v in body.items():
        known = {**config.API_KEYS, **config.OPTIONAL_KEYS}
        if k in known and isinstance(v, str) and v.strip():
            try:
                config.set_env_value(k, v.strip())
            except ValueError:
                _fail(Exception(f"The {known[k][0]} was not saved: a key is one unbroken run of "
                                "letters, digits and . _ - symbols, with no spaces or quotes. "
                                "Copy it again from the provider's page."))
    db.set_state("keys_step_done", "1")
    return keys_get()


# ---- specs (SPEC 5 and 5.1) --------------------------------------------------

@app.get("/api/preferences")
def prefs_get():
    return specs.get_preferences()


@app.put("/api/preferences")
def prefs_put(body: dict = Body(...)):
    try:
        prefs = specs.save_preferences(body)
    except ValueError as e:
        _fail(e)
    check = jobs.recheck()   # which roles count as relevant depends on the preferred titles
    return {"preferences": prefs, "rescored": check["rescored"], "recheck": check}


@app.get("/api/examples")
def examples_get():
    return {"examples": specs.list_examples(), "phrases": specs.get_phrases()}


@app.post("/api/examples")
async def examples_add(text: str = Form(""), file: UploadFile | None = File(None)):
    if file is not None and file.filename:
        try:
            text = resume.extract_text(file.filename, await file.read())
        except Exception as e:  # noqa: BLE001
            _fail(Exception(f"Could not read that file: {e}"))
    try:
        ex = specs.add_example(text)
    except ValueError as e:
        _fail(e)
    return {**ex, "recheck": jobs.recheck()}


@app.delete("/api/examples/{example_id}")
def examples_delete(example_id: int):
    try:
        specs.delete_example(example_id)
    except OverflowError:
        _fail(Exception("Example not found"), 404)
    return {"ok": True, "recheck": jobs.recheck()}


@app.get("/api/example-resumes")
def example_resumes_get():
    return {"examples": specs.list_example_resumes()}


@app.post("/api/example-resumes")
async def example_resumes_add(text: str = Form(""), files: list[UploadFile] | None = File(None)):
    """Add example resumes: each uploaded file is one, and pasted text is one more."""
    added = []
    for f in files or []:
        if not f.filename:
            continue
        try:
            body = resume.extract_text(f.filename, await f.read())
        except Exception as e:  # noqa: BLE001
            _fail(Exception(f"Could not read {f.filename}: {e}"))
        if not body.strip():
            _fail(Exception(f"No text was found in {f.filename}. A scanned PDF has no text; paste it instead."))
        added.append(specs.add_example_resume(body, f.filename))
    if text.strip():
        added.append(specs.add_example_resume(text))
    if not added:
        _fail(Exception("No resume text was found. Paste the text or choose a PDF or DOCX file."))
    return {"added": added}


@app.delete("/api/example-resumes/{example_id}")
def example_resumes_delete(example_id: int):
    try:
        specs.delete_example_resume(example_id)
    except OverflowError:
        _fail(Exception("Example not found"), 404)
    return {"ok": True}


@app.post("/api/phrases/extract")
def phrases_extract():
    try:
        out = specs.extract_phrases(_llm())
    except llm.LLMError as e:
        _fail(e, 502)
    jobs.recheck()
    return out


@app.put("/api/phrases")
def phrases_put(body: list = Body(...)):
    out = specs.save_phrases(body)
    jobs.recheck()
    return out


@app.get("/api/resume")
def resume_get():
    return resume.load()


@app.post("/api/resume/parse")
async def resume_parse(text: str = Form(""), addition: bool = Form(False),
                       merge_into: str = Form(""), file: UploadFile | None = File(None)):
    """Read a resume (or a plain-language addition) into structure. With
    merge_into (the resume now in the editor, as JSON) the reply is that resume
    plus whatever the new text has that it lacks: nothing in it is replaced."""
    if file is not None and file.filename:
        try:
            text = resume.extract_text(file.filename, await file.read())
        except Exception as e:  # noqa: BLE001
            _fail(Exception(f"Could not read that file: {e}"))
    if not text.strip():
        _fail(Exception("No resume text was found. Paste the text or choose a PDF or DOCX file."))
    client = _llm()
    try:
        from starlette.concurrency import run_in_threadpool
        out = await run_in_threadpool(resume.parse, client, text, addition)
    except llm.LLMError as e:
        _fail(e, 502)
    if merge_into.strip():
        try:
            current = json.loads(merge_into)
            out["resume"], out["added"] = resume.merge(current, out["resume"], front=addition)
        except (ValueError, AttributeError, TypeError, KeyError):
            _fail(Exception("The resume on screen is not in the expected shape. Reload the page and try again."))
    return out


@app.put("/api/resume")
def resume_put(body: dict = Body(...)):
    try:
        saved = resume.save(body)
    except (AttributeError, TypeError):
        _fail(Exception("That resume is not in the expected shape."))
    # Education, years and skills are read from the resume, so every stored job
    # is checked again for what it asks for that you lack.
    return {**saved, "recheck": jobs.recheck()}


# ---- qualifications: what you have, against what postings ask for --------------

def _qualifications() -> dict:
    cfg = config.qualifications()
    return {**qualify.profile(), "levels": qualify.LEVELS, "weights": cfg["weights"],
            "qualify_at": cfg["qualify_at"],
            "grace_years": cfg["experience"]["new_grad_grace_years"]}


@app.get("/api/qualifications")
def qualifications_get():
    return _qualifications()


@app.put("/api/qualifications")
def qualifications_put(body: dict = Body(...)):
    """Set the education level and years by hand; null goes back to the resume's."""
    try:
        qualify.set_overrides(body.get("education_level"), body.get("years"))
    except ValueError as e:
        _fail(e)
    check = jobs.recheck()
    return {**_qualifications(), "rescored": check["rescored"], "recheck": check}


# ---- jobs --------------------------------------------------------------------

@app.get("/api/jobs")
def jobs_list(view: str = "today"):
    return jobs.list_jobs(view, mark_shown=view == "today")


@app.post("/api/discover")
def discover_start(body: dict = Body(default={})):
    """The Search jobs and Search people buttons. The first job search of a
    session also rechecks the Unsure bucket (SPEC 7.1)."""
    global _unsure_rechecked
    what = body.get("what") if body.get("what") in ("people", "friends") else "jobs"
    began = discovery.start(recheck=what == "jobs" and not _unsure_rechecked, what=what)
    if began and what == "jobs":
        _unsure_rechecked = True
    return {**discovery.status(), "began": began}


@app.post("/api/discover/stop")
def discover_stop():
    """The Stop button: end the running search, keeping what it has found."""
    return {"stopping": discovery.stop(), **discovery.status()}


@app.get("/api/discover")
def discover_status():
    return {**discovery.status(), "undecided": jobs.undecided_count()}


@app.get("/api/jobs/{job_id}")
def jobs_get(job_id: int):
    try:
        return jobs.get(job_id) or _fail(Exception("Job not found"), 404)
    except OverflowError:
        _fail(Exception("Job not found"), 404)


@app.post("/api/jobs/manual")
def jobs_manual(body: dict = Body(...)):
    """Score a pasted job description. Blank fields are filled in by the LLM."""
    desc = body.get("description")
    desc = desc.strip() if isinstance(desc, str) else ""
    for k in ("title", "company", "location"):
        if not isinstance(body.get(k), (str, int, float, type(None))):
            _fail(Exception(f"The {k} must be text."))
        body[k] = jobs._text(body.get(k))
    if not desc:
        _fail(Exception("Paste a job description first."))
    note = None
    if not body["title"]:
        try:
            found = jobs.extract_fields(_llm(), desc)
            for k, v in found.items():
                if not body.get(k):
                    body[k] = v
        except (llm.LLMError, HTTPException) as e:
            note = ("The LLM could not read the title, company and location from the text "
                    f"({getattr(e, 'detail', e)}). Fill them in by hand for a full score.")
    job_id, _ = jobs.ingest(body, source="manual")
    return {"job": jobs.get(job_id), "note": note}


@app.post("/api/jobs/{job_id}/fetch-full")
def jobs_fetch_full(job_id: int):
    """Read the whole posting from the job's link (the button on Adzuna jobs)."""
    try:
        return discovery.fetch_full(job_id)
    except (LookupError, OverflowError):
        _fail(Exception("Job not found"), 404)
    except ValueError as e:
        _fail(e, 422)


@app.put("/api/jobs/{job_id}/description")
def jobs_set_description(job_id: int, body: dict = Body(...)):
    """Replace a job's description with text the user pasted from the posting."""
    text = body.get("description")
    text = text.strip() if isinstance(text, str) else ""
    if len(text) < 50:
        _fail(Exception("Paste the full text of the posting first."))
    try:
        if jobs.get(job_id) is None:
            _fail(Exception("Job not found"), 404)
    except OverflowError:
        _fail(Exception("Job not found"), 404)
    jobs.set_description(job_id, text[:20000])
    return {"job": jobs.get(job_id)}


@app.post("/api/jobs/{job_id}/status")
def jobs_status(job_id: int, body: dict = Body(...)):
    try:
        return jobs.set_status(job_id, body.get("status")) or _fail(Exception("Job not found"), 404)
    except (ValueError, OverflowError) as e:
        _fail(e)


# ---- applying: resume for a job (SPEC section 8) -----------------------------

@app.post("/api/jobs/{job_id}/apply")
def jobs_apply(job_id: int, body: dict = Body(default={})):
    """The Apply button. Marks the job, then produces its resume in the
    background: tailored for a strong match, reused for a weak one.
    again=true makes a fresh one; tailor=true tailors whatever the score."""
    try:
        job = jobs.get(job_id)
    except OverflowError:
        job = None
    if job is None:
        _fail(Exception("Job not found"), 404)
    if not resume.has_resume():
        _fail(Exception("Save your master resume first (Edit specs, Master resume)."), 409)
    if job["status"] != "hired":
        jobs.set_status(job_id, "apply")
    if not job.get("resume_id") or body.get("again") or body.get("tailor"):
        tailor.start(job_id, force_tailor=bool(body.get("tailor")))
    return tailor.status(job_id)


@app.get("/api/jobs/{job_id}/apply")
def jobs_apply_status(job_id: int):
    try:
        return tailor.status(job_id)
    except (LookupError, OverflowError):
        _fail(Exception("Job not found"), 404)


@app.get("/api/resumes")
def resumes_list():
    return tailor.library()


@app.get("/api/resumes/{resume_id}")
def resumes_get(resume_id: int):
    """One library entry with its full JSON (every line and its source item id)."""
    try:
        info = tailor.get(resume_id)
    except OverflowError:
        info = None
    if info is None:
        _fail(Exception("Resume not found"), 404)
    return {**info, "content": tailor.content(resume_id)}


@app.get("/api/resumes/{resume_id}/pdf")
def resumes_pdf(resume_id: int, download: bool = False):
    try:
        path = tailor.pdf_path(resume_id)
    except OverflowError:
        path = None
    except render.RenderError as e:
        _fail(e, 500)
    if path is None:
        _fail(Exception("Resume not found"), 404)
    return FileResponse(path, media_type="application/pdf", filename=path.name,
                        content_disposition_type="attachment" if download else "inline",
                        headers={"Cache-Control": "no-store"})


# ---- the interactive editor and edit memory (SPEC 8.2 steps 4 and 5) -----------

def _editing(fn, *args):
    try:
        return fn(*args)
    except (LookupError, OverflowError) as e:
        _fail(Exception(str(e) or "Resume not found"), 404)
    except editor.NotEditable as e:
        _fail(e, 409)


@app.get("/api/resumes/{resume_id}/editor")
def editor_state(resume_id: int):
    return _editing(editor.state, resume_id)


@app.put("/api/resumes/{resume_id}/content")
def editor_save(resume_id: int, body: dict = Body(...)):
    """One change from the editor. Only the order of lines, which are hidden,
    and the wording of bullets are taken from the body."""
    return _editing(editor.save, resume_id, body.get("content"))


@app.post("/api/resumes/{resume_id}/alternatives")
def editor_alternatives(resume_id: int, body: dict = Body(...)):
    sid = body.get("source_id")
    if isinstance(sid, bool) or not isinstance(sid, int):
        _fail(Exception("Pick a line first."))
    client = _llm()
    try:
        return _editing(editor.alternatives, resume_id, sid, client)
    except llm.LLMError as e:
        _fail(e, 502)


@app.post("/api/resumes/{resume_id}/master-offer")
def editor_master_offer(resume_id: int, body: dict = Body(...)):
    """Answer to "you worded this line the same way twice: update the master
    resume?". accept=false only remembers not to ask again."""
    sid, text = body.get("source_id"), body.get("wording")
    if isinstance(sid, bool) or not isinstance(sid, int) or not isinstance(text, str):
        _fail(Exception("That offer is not in the expected shape."))
    accept = bool(body.get("accept"))
    out = _editing(editor.answer_offer, resume_id, sid, text, accept)
    if accept:
        out["recheck"] = jobs.recheck()   # skills are read from the resume's bullets too
    return out


@app.get("/api/fonts/{name}")
def font(name: str):
    """The LaTeX typeface, read from the TeX installation, for the editor's page."""
    from . import latex
    path = latex.find_font(name)
    if path is None:
        _fail(Exception("Font not found"), 404)
    return FileResponse(path, media_type="font/otf", headers={"Cache-Control": "max-age=86400"})


# ---- labor statistics and people (SPEC section 10) ---------------------------

@app.get("/api/labor")
def labor_get():
    """The Today page asks for this when it opens, which is when the weekly
    check runs if one is due: one small request, and no LLM."""
    if labor.due():
        labor.check()
    return labor.panel()


@app.post("/api/labor/suggest")
def labor_suggest():
    """The LLM proposes the industry that fits the target jobs; the user confirms."""
    try:
        return labor.suggest(_llm())
    except llm.LLMError as e:
        _fail(e, 502)


@app.put("/api/labor/industry")
def labor_industry(body: dict = Body(...)):
    """Confirm or change the industry, then fetch its figures straight away."""
    try:
        labor.set_industry(body.get("code"))
    except ValueError as e:
        _fail(e)
    labor.check(force=True)
    return labor.panel()


@app.get("/api/news")
def news_get():
    """News about the target companies. Opening the Today page is what
    triggers the once-a-day refresh; it runs in the background."""
    news.refresh_if_due()
    return news.status()


@app.get("/api/market")
def market_get():
    return people.market()


@app.get("/api/people")
def people_list(view: str = "new", kind: str = ""):
    return people.list_people("history" if view == "history" else "new",
                              kind if kind in ("contact", "friend") else None)


def _person(fn, *args):
    try:
        return fn(*args)
    except (LookupError, OverflowError):
        _fail(Exception("Person not found"), 404)
    except ValueError as e:
        _fail(e)


@app.put("/api/people/{person_id}")
def people_update(person_id: int, body: dict = Body(...)):
    """The user's own corrections: title, company, contact details, notes."""
    return _person(people.update, person_id, body)


@app.put("/api/people/{person_id}/draft")
def people_set_draft(person_id: int, body: dict = Body(...)):
    return _person(people.set_draft, person_id, body.get("text"))


@app.post("/api/people/{person_id}/draft")
def people_write_draft(person_id: int):
    """Have the LLM write a fresh draft from the details saved now."""
    client = _llm()
    titles = specs.get_preferences()["titles"]
    try:
        return _person(people.write_draft, person_id, client,
                       titles[0]["value"] if titles else "")
    except llm.LLMError as e:
        _fail(e, 502)


@app.get("/api/people/{person_id}")
def people_get(person_id: int):
    try:
        return people.get(person_id) or _fail(Exception("Person not found"), 404)
    except OverflowError:
        _fail(Exception("Person not found"), 404)


@app.post("/api/rescore")
def rescore():
    return jobs.recheck()


# ---- quit --------------------------------------------------------------------

def _shutdown() -> None:
    os.kill(os.getpid(), signal.SIGINT)


@app.post("/api/quit")
def quit_app(body: dict = Body(default={})):
    """discard=true is sent only after the user answered the exit warning with
    "Exit anyway" (SPEC 7.1). Without it nothing is discarded."""
    discarded = jobs.discard_undecided() if body.get("discard") else 0
    threading.Timer(0.4, _shutdown).start()
    return {"ok": True, "discarded": discarded}


# ---- static UI ---------------------------------------------------------------

@app.get("/")
def index():
    """The page, with each script and stylesheet link stamped with the file's
    last-changed time so a browser never keeps showing an older version."""
    html = (config.STATIC_DIR / "index.html").read_text(encoding="utf-8")
    for name in ("style.css", "app.js"):
        stamp = int((config.STATIC_DIR / name).stat().st_mtime)
        html = html.replace(f"/static/{name}", f"/static/{name}?v={stamp}")
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")
