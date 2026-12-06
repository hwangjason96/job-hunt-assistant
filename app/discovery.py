"""The online run (SPEC section 6): every source, merged and deduplicated, with
progress the UI can poll. Also the boot-time recheck of the Unsure bucket (7.1).
Runs in one background thread; nothing here needs the LLM except reading
careers pages that have no feed, and that step is skipped when the LLM is down."""
from __future__ import annotations

import re
import threading
from datetime import datetime, timezone

import numpy as np

from . import config, db, embeddings, fetch, friends, geo, jobs, llm, people, search, specs
from .sources import adzuna, company as companies, feeds, google_jobs
from .textutil import html_to_text, posting_text

STATE: dict = {"running": False, "stage": "", "message": "", "done": 0, "total": 0,
               "found": 0, "new": 0, "notes": [], "started": None, "finished": None,
               "rechecked": 0, "stopping": False, "stopped": False,
               "people_new": 0, "what": "jobs"}
_lock = threading.Lock()
_stop = threading.Event()
_run_thread: int | None = None


class Stopped(BaseException):
    """The user pressed Stop. Not an Exception, so the many "skip this one and
    carry on" handlers in a run let it through."""


def stop() -> bool:
    """Ask the running search to stop. It ends before its next request or
    step; everything found so far is kept. Returns False if nothing is running."""
    with _lock:
        if not STATE["running"]:
            return False
        _stop.set()
        STATE["stopping"] = True
    return True


def _check_stop() -> None:
    if _stop.is_set() and threading.get_ident() == _run_thread:
        raise Stopped()


fetch.before_get = _check_stop


def status() -> dict:
    return {**STATE, "notes": list(STATE["notes"])}


def start(recheck: bool = False, background: bool = True, what: str = "jobs") -> bool:
    """Begin a search unless one is already going. what is "jobs" (every job
    source, after rechecking the Unsure bucket when recheck is set) or "people"
    (the People Module only). Returns True if it started."""
    with _lock:
        if STATE["running"]:
            return False
        _stop.clear()
        STATE.update(running=True, stage="starting", message="Getting ready…", done=0,
                     total=0, found=0, new=0, notes=[], rechecked=0, people_new=0,
                     stopping=False, stopped=False, what=what,
                     started=datetime.now(timezone.utc).isoformat(), finished=None)
    if background:
        threading.Thread(target=_guarded, args=(recheck, what), daemon=True).start()
    else:
        _guarded(recheck, what)
    return True


def _note(text: str) -> None:
    if text not in STATE["notes"]:
        STATE["notes"].append(text)


def _guarded(recheck: bool, what: str = "jobs") -> None:
    global _run_thread
    _run_thread = threading.get_ident()
    try:
        embeddings.get().ensure()
        if what == "people":
            run_people()
        elif what == "friends":
            run_friends()
        else:
            if recheck:
                recheck_unsure()
            run()
    except Stopped:
        STATE["stopped"] = True
        _note("You stopped this search before it finished. Everything found up to that "
              "point was kept; press the search button again to run a full one.")
    except Exception as e:  # noqa: BLE001 - shown to the user, never crashes the app
        _note(f"The search stopped early: {e}")
    finally:
        _run_thread = None
        _stop.clear()
        STATE.update(running=False, stage="finished", message="", stopping=False,
                     finished=datetime.now(timezone.utc).isoformat())


def _step(stage: str, message: str) -> None:
    _check_stop()
    STATE.update(stage=stage, message=message)


def _ingest(found: list[dict], ctx: dict) -> list[int]:
    new_ids = []
    for job in found:
        _check_stop()
        try:
            job_id, is_new = jobs.ingest(job, ctx=ctx)
        except Exception as e:  # noqa: BLE001 - one bad record must not stop the run
            _note(f"Skipped one posting that could not be stored ({e}).")
            continue
        STATE["found"] += 1
        if is_new:
            STATE["new"] += 1
            new_ids.append(job_id)
    return new_ids


def relevant(found: list[dict], ctx: dict) -> list[dict]:
    """Keep feed jobs whose title is close to a preferred title, best first."""
    cfg = config.sources().get("company_feeds", {})
    cap = cfg.get("max_jobs_per_company", 40)
    if not ctx["titles"] or not found:
        return found[:cap]
    vecs = embeddings.get().embed([j["title"] for j in found])
    prefs = np.asarray([t["vec"] for t in ctx["titles"]], dtype=np.float32)
    best = (vecs @ prefs.T).max(axis=1)
    keep = [(float(s), j) for s, j in zip(best, found)
            if s >= cfg.get("min_title_similarity", 0.6)]
    keep.sort(key=lambda x: -x[0])
    return [j for _, j in keep[:cap]]


def _llm_or_none():
    try:
        return llm.current()
    except llm.LLMError:
        return None


def company_jobs(name: str, titles: list[str], searcher, ctx: dict) -> list[dict]:
    row = companies.resolve(name, searcher)
    kind, found = row.get("feed_type"), []
    if kind in feeds.URLS:
        try:
            listed = feeds.fetch_feed(kind, row["feed_token"], name)
        except Exception:  # noqa: BLE001 - the company may have moved to another job system
            companies.forget(name)
            row = companies.resolve(name, searcher)
            kind = row.get("feed_type")
            listed = feeds.fetch_feed(kind, row["feed_token"], name) if kind in feeds.URLS else []
        found = relevant(listed, ctx)
    if kind == "page" and row.get("careers_url"):
        client = _llm_or_none()
        if client is None:
            _note(f"{name}: its careers page needs the LLM to read, and the LLM is unavailable.")
        else:
            try:
                found = relevant(companies.page_listings(name, row["careers_url"], client), ctx)[:10]
            except llm.LLMError as e:
                _note(f"{name}: the LLM could not read the careers page ({e}).")
            for j in found:   # the listing page has titles only; read each posting
                if j["url"] != row["careers_url"]:
                    try:
                        j["description"] = html_to_text(fetch.get(j["url"]))[:20000]
                    except Exception:  # noqa: BLE001
                        pass
    if not found and searcher is not None:
        client = _llm_or_none()

        def judge(text):   # None means "the LLM could not say": fall back to the plain checks
            try:
                return jobs.check_posting(client, text)
            except llm.LLMError:
                return None
        aliases = next((c.get("aliases") or [] for c in ctx["companies"]
                        if c["value"].lower() == name.lower()), [])
        found = companies.fallback(name, titles, searcher, judge if client else None,
                                   aliases, ctx["example_vecs"])
    if kind == "skip" and not found:
        _note(f"{name}: its careers page is not checked directly (set to skip in "
              "config/sources.yaml); its openings come from the other sources.")
    if kind == "none" and not found:
        _note(f"{name}: no careers page or job feed was found" +
              ("." if searcher else " (web search is off, so only a direct guess was tried)."))
    return found


def run() -> None:
    cfg = config.sources()
    prefs = specs.get_preferences()
    titles = [t["value"] for t in prefs["titles"]]
    areas = [a["value"] for a in prefs["areas"]]
    targets = [c["value"] for c in prefs["companies"]]
    searcher, why = search.provider()
    if why:
        _note(why)
    ctx = jobs.context()

    a = cfg.get("adzuna", {})
    queries = []
    if adzuna.keys():
        queries = [(t, w) for t in titles[:a.get("max_titles", 3)]
                   for w in (areas[:a.get("max_areas", 3)] or [None])]
    else:
        _note("Adzuna is off: no Adzuna app id and key are saved.")
    g = cfg.get("google_jobs", {})
    g_queries = []
    if google_jobs.key():
        g_queries = [(t, w) for t in titles[:g.get("max_titles", 2)]
                     for w in (areas[:g.get("max_areas", 2)] or [None])]
    STATE["total"] = len(queries) + len(g_queries) + len(targets) + 1
    new_adzuna: list[int] = []

    for title, where in queries:
        _step("adzuna", f"Adzuna: {title}" + (f" in {where}" if where else ""))
        try:
            place = geo.ALIASES.get((where or "").lower(), where)
            new_adzuna += _ingest(adzuna.search(title, place), ctx)
        except Exception as e:  # noqa: BLE001
            _note(f"Adzuna could not be reached ({_short(e)}).")
        STATE["done"] += 1

    for title, where in g_queries:
        _step("google_jobs", f"Google jobs: {title}" + (f" in {where}" if where else ""))
        try:
            place = geo.ALIASES.get((where or "").lower(), where)
            _ingest(google_jobs.search(title, place), ctx)
        except Exception as e:  # noqa: BLE001
            _note(f"Google's jobs panel could not be read through SerpAPI ({_short(e)}).")
        STATE["done"] += 1

    for name in targets:
        _step("companies", f"Checking {name} directly")
        try:
            _ingest(company_jobs(name, titles, searcher, ctx), ctx)
        except Exception as e:  # noqa: BLE001
            _note(f"{name}: could not be checked ({_short(e)}).")
        STATE["done"] += 1

    _step("details", "Reading the full postings")
    _enrich(new_adzuna, a.get("full_text_top_n", 60), ctx)
    STATE["done"] += 1
    db.set_state("last_discovery", datetime.now(timezone.utc).isoformat())
    people.record_market(STATE["found"])


def run_friends() -> None:
    """The "Find a friend" button: people with a background like the user's."""
    STATE["total"] = 1

    def friend_step(message: str) -> None:
        m = re.match(r"Reading profile (\d+) of (\d+)", message)
        if m:
            STATE["done"], STATE["total"] = int(m.group(1)) - 1, int(m.group(2))
        _step("friends", message)
    searcher, _why = search.provider()
    STATE["people_new"] = friends.run(friend_step, _note, searcher, _llm_or_none())
    STATE["done"] = STATE["total"]


def run_people() -> None:
    """The "Search people" button (SPEC section 10): people who hold the job
    the user wants at a few target companies. Separate from the job search
    because it is the step that leans hardest on the LLM."""
    prefs = specs.get_preferences()
    titles = [t["value"] for t in prefs["titles"]]
    targets = [c["value"] for c in prefs["companies"]]
    if not targets or not titles:
        _note("Add at least one target company and one job title in Edit specs first.")
        return
    searcher, why = search.provider()
    if why:
        _note(why)
    look_at = people.pick_companies(targets) if searcher is not None else []
    STATE["total"] = len(look_at)

    def people_step(message: str) -> None:
        if message.startswith("Looking for people") and STATE["stage"] == "people":
            STATE["done"] = min(STATE["total"], STATE["done"] + 1)
        _step("people", message)
    STATE["people_new"] = people.run(targets, titles, searcher, _llm_or_none(),
                                     people_step, _note)
    STATE["done"] = STATE["total"]
    db.set_state("last_people_search", datetime.now(timezone.utc).isoformat())


def _short(e: Exception) -> str:
    s = (str(e) or type(e).__name__).split("\n")[0]
    s = re.sub(r"\?[^\s'\")]*", "", s)   # web addresses lose their query: it can hold an API key
    return s[:140]


def full_posting(job: dict, max_age_s: float | None = None) -> str:
    """Read the whole description from a job's posting page. Raises ValueError
    with a plain-language reason when it cannot."""
    url = job.get("url") or ""
    if not url:
        raise ValueError("This job has no posting link saved.")
    if companies.blocked(url):
        raise ValueError("This app never reads pages on that site.")
    try:
        html = fetch.get(url, max_age_s=max_age_s)
    except PermissionError:
        raise ValueError("That site asks automated readers not to open this page.")
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"The posting page could not be opened ({_short(e)}).")
    text = posting_text(html)
    if text is None:
        # No marked-up posting: fall back to the page's text, if it is the job.
        whole = html_to_text(html)
        if companies.looks_closed(whole):
            raise ValueError("The page says this posting is closed or no longer available.")
        if not companies.shows(whole, job.get("title") or ""):
            raise ValueError("The page opened, but it does not show this job. It may have "
                             "closed, or the site may show the text only in a browser.")
        text = whole
    return text[:20000]


def fetch_full(job_id: int) -> dict:
    """The "Fetch the full posting" button: replace a job's short description
    with the full text from its posting page, then rescore it."""
    job = jobs.get(job_id)
    if job is None:
        raise LookupError("Job not found")
    old = job["description"] or ""
    text = full_posting(job, max_age_s=0)
    if len(text) <= len(old) + 50:
        raise ValueError("The posting page has no more text than what is already saved.")
    jobs.set_description(job_id, text)
    job = jobs.get(job_id)
    return {"job": job, "before": len(old), "after": len(job["description"])}


def _enrich(job_ids: list[int], top_n: int, ctx: dict) -> None:
    """Adzuna gives only the opening of each posting, which stops before the
    requirements. Follow the posting link for the best top_n openings that still
    hold only that opening: this run's new ones and any left from earlier runs."""
    waiting = set(jobs.snippet_ids())
    ids = list(dict.fromkeys([i for i in job_ids if i in waiting] + list(waiting)))
    rows = sorted((j for j in map(jobs.get, ids) if j and j["url"]),
                  key=lambda j: -(j["total"] or 0))[:top_n]
    failed_in_a_row = 0
    for n, j in enumerate(rows, 1):
        _step("details", f"Reading the full posting {n} of {len(rows)}: {j['title']}")
        try:
            text = full_posting(j)
        except ValueError:
            failed_in_a_row += 1
            if failed_in_a_row >= 5:
                _note("Adzuna's posting pages refused to be read automatically, so some "
                      "jobs keep Adzuna's short description. Open a job and press "
                      "\"Fetch the full posting\" to try one again.")
                return
            continue
        failed_in_a_row = 0
        if len(text) > len(j["description"] or "") + 50:
            jobs.set_description(j["id"], text, ctx)


# ---- Unsure bucket recheck (SPEC 7.1) ----------------------------------------

def check_availability(job: dict) -> str | None:
    """'open', 'not_found', 'unconfirmed', or None when there is nothing to check
    against. A failed fetch counts as not_found; the job is never removed because
    of it. 'unconfirmed' is for a check that cannot prove a posting is gone:
    Adzuna only answers searches, so a job missing from the results may simply
    rank below them."""
    row = companies.get_row(job["company"] or "")
    if row and row.get("feed_type") in feeds.URLS:
        try:
            feed = feeds.fetch_feed(row["feed_type"], row["feed_token"], job["company"], max_age_s=0)
        except Exception:  # noqa: BLE001
            return "not_found"
        key = jobs.dedup_key(job["company"], job["title"], job["location"])
        hit = any(j["url"] == job["url"] or
                  jobs.dedup_key(job["company"], j["title"], j["location"]) == key for j in feed)
        return "open" if hit else "not_found"
    if job["source"] == "adzuna" and adzuna.keys():
        city = geo.clean(job["location"] or "").split(",")[0] or None
        key = jobs.dedup_key(job["company"], job["title"], job["location"], job["description"] or "")
        # A plain title search first, then one narrowed by the company name.
        for what in (job["title"], f'{job["title"]} {job["company"] or ""}'.strip()):
            try:
                found = adzuna.search(what, city)
            except Exception:  # noqa: BLE001
                return "not_found"
            if any(jobs.dedup_key(j["company"], j["title"], j["location"], j["description"]) == key
                   for j in found):
                return "open"
        return "unconfirmed"
    if job["url"] and not companies.blocked(job["url"]):
        try:
            text = html_to_text(fetch.get(job["url"], max_age_s=0))
        except Exception:  # noqa: BLE001
            return "not_found"
        gone = companies.looks_closed(text) or not companies.shows(text, job["title"])
        return "not_found" if gone else "open"
    return None


def recheck_unsure() -> int:
    bucket = jobs.list_jobs("unsure")
    for i, job in enumerate(bucket):
        _step("recheck", f"Rechecking your Unsure bucket ({i + 1} of {len(bucket)})")
        jobs.set_availability(job["id"], check_availability(job))
        STATE["rechecked"] = i + 1
    return len(bucket)
