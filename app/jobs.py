"""Storing, deduplicating and scoring jobs. The pure maths lives in scoring.py;
this module gathers what it needs from the database, embedder and geocoder."""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from datetime import datetime, timezone

from . import config, db, embeddings, geo, qualify, scoring, specs

STATUSES = ("new", "apply", "unsure", "discarded", "hired")

# When two sources report the same posting, the link from the higher rank wins:
# the employer's own page beats a web search hit, which beats an aggregator.
SOURCE_RANK = {"greenhouse": 3, "lever": 3, "ashby": 3, "page": 3, "manual": 3,
               "search": 2, "google_jobs": 1, "adzuna": 1}

FIELDS_SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "company": {"type": "string"},
                   "location": {"type": "string"},
                   "salary_min": {"type": ["number", "null"]},
                   "salary_max": {"type": ["number", "null"]}},
    "required": ["title", "company", "location"],
}
FIELDS_SYSTEM = (
    "You read a job posting and report its job title, company name, location, and yearly "
    "salary range in whole dollars. Use only what the posting states. Use an empty string "
    "or null for anything it does not state. Write 'Remote' as the location only if the "
    "job is fully remote.")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def dedup_key(company, title, location, description: str = "") -> str:
    """Normalized company + title + city. 'Austin, TX' and 'Austin, Travis County'
    are the same place for this purpose; anything remote is 'remote'.

    Titles keep every word and keep C / C++ / C# apart. When the company is
    unknown there is nothing safe to merge on, so the key also carries a
    fingerprint of the description: two unnamed postings are the same only if
    their text starts the same."""
    n = scoring.normalize_name
    city = "remote" if geo.is_remote(location) else _city(location)
    key = f"{n(company)}|{scoring.normalize_title(title)}|{city}"
    if not n(company):
        text = scoring.normalize_title((description or "")[:400])
        key += "|" + hashlib.sha1(text.encode()).hexdigest()[:12]
    return key


def _city(location) -> str:
    """The city part of a location, with shorthand spelled out: 'NYC', 'New
    York City, NY' and 'New York, NY' are one place; so are 'SF' and 'San Francisco'."""
    first = geo.clean(location or "").split(",")[0].strip()
    first = geo.ALIASES.get(first.lower(), first).split(",")[0]
    city = scoring.normalize_name(first)
    return "new york" if city == "new york city" else city


def _text(v) -> str:
    """A text field from any source: numbers become text, anything else is blank."""
    if isinstance(v, str):
        return v.replace("\x00", " ").strip()
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return str(v)
    return ""


def _amount(v) -> float | None:
    """A salary figure, or None for text, NaN, infinity, zero or less."""
    return scoring._number(v)


def _coords(lat, lon) -> tuple[float, float] | None:
    try:
        la, lo = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    ok = math.isfinite(la) and math.isfinite(lo) and -90 <= la <= 90 and -180 <= lo <= 180
    return (la, lo) if ok else None


def _link(v) -> str:
    """Only web links are kept; anything else (javascript:, file:) is dropped."""
    s = _text(v)
    return s if s.lower().startswith(("http://", "https://")) else ""


def migrate_keys() -> None:
    """Bring keys written by an older version up to the current rule."""
    with db.connect() as con:
        for r in con.execute("SELECT id, company, title, location, description, dedup_key "
                             "FROM jobs").fetchall():
            key = dedup_key(r["company"], r["title"], r["location"], r["description"] or "")
            if key != r["dedup_key"]:
                try:
                    con.execute("UPDATE jobs SET dedup_key=? WHERE id=?", (key, r["id"]))
                except sqlite3.IntegrityError:
                    pass  # an identical posting already holds that key


def extract_fields(llm_client, text: str) -> dict:
    """Pull title, company, location and salary out of a pasted posting."""
    return _checked_fields(
        llm_client.complete(FIELDS_SYSTEM, "Job posting:\n\n" + text[:8000], FIELDS_SCHEMA), text)


def _checked_fields(d: dict, text: str) -> dict:
    flat = re.sub(r"[,\s]", "", text)
    for k in ("salary_min", "salary_max"):
        v = d.get(k)
        # Keep a salary only if its digits really appear in the posting (e.g. 120000 or 120k).
        if v:
            whole = str(int(v))
            ok = whole in flat or (v >= 1000 and re.search(rf"{int(v // 1000)}k", flat, re.I))
            if not ok:
                v = None
        # Anything under $10,000 is an hourly rate, a headcount or a year, not yearly pay.
        if v and v < 10000:
            v = None
        d[k] = v or None
    return {k: d.get(k) for k in ("title", "company", "location", "salary_min", "salary_max")}


POSTING_SCHEMA = {
    "type": "object",
    "properties": {"is_single_job_posting": {"type": "boolean"},
                   **FIELDS_SCHEMA["properties"]},
    "required": ["is_single_job_posting", "title", "company", "location"],
}
POSTING_SYSTEM = (
    "You are given the text of a web page. Decide whether it is ONE specific, open job "
    "posting from an employer. Set is_single_job_posting to false for anything else: a "
    "list or search page of many jobs, a careers landing page, an article or guide, a "
    "salary or interview page, a company overview, a closed or filled position, or a "
    "person's own website. " + FIELDS_SYSTEM.split(". ", 1)[1])


def check_posting(llm_client, text: str) -> dict:
    """Is this page one real job posting, and what are its title, company,
    location and salary? Salary figures are kept only if the page states them."""
    d = llm_client.complete(POSTING_SYSTEM, "Web page:\n\n" + text[:8000], POSTING_SCHEMA)
    out = {"is_single_job_posting": bool(d.get("is_single_job_posting"))}
    out.update(_checked_fields(d, text))
    return out


def context() -> dict:
    prefs = specs.get_preferences()
    return {
        "areas": prefs["areas"],
        "companies": [{**c, "aliases": config.aliases_for(c["value"])} for c in prefs["companies"]],
        "titles": [{**t, "vec": embeddings.embed_short(t["value"])} for t in prefs["titles"]],
        "threshold": prefs["income"], "example_vecs": specs.example_vectors(),
        "phrases": specs.get_phrases(), "cfg": config.scoring(),
        "qual": qualify.context(),
    }


def _score_row(row, ctx) -> dict:
    title = (row["title"] or "").strip()
    return scoring.score_job(
        job_latlon=(row["lat"], row["lon"]), is_remote=bool(row["is_remote"]),
        company=row["company"],
        title_vec=embeddings.embed_short(title) if title else None,
        desc_vec=embeddings.from_blob(row["embedding"]), description=row["description"] or "",
        salary_min=row["salary_min"], salary_max=row["salary_max"],
        salary_is_estimated=bool(row["salary_is_estimated"]),
        areas=ctx["areas"], companies=ctx["companies"], titles=ctx["titles"],
        example_vecs=ctx["example_vecs"], phrases=ctx["phrases"],
        threshold=ctx["threshold"], cfg=ctx["cfg"])


def is_snippet(row) -> bool:
    """Only the opening of this posting is saved. Adzuna's feed cuts every
    description off after about 500 characters, usually before the requirements,
    so nothing can be said yet about the education or experience it asks for."""
    if row["source"] != "adzuna" or row["full_text"]:
        return False
    text = (row["description"] or "").rstrip()
    return len(text) <= 520 or text.endswith(("…", "..."))


def _evaluate(row, qctx: dict | None) -> dict:
    """Whether you qualify for this posting (see qualify.evaluate). 'partial'
    marks an answer drawn from the opening of the posting alone."""
    q = qualify.for_job(row["title"] or "", row["description"] or "", qctx)
    q["partial"] = is_snippet(row)
    return q


def _qual(row, ctx: dict) -> str:
    return json.dumps(_evaluate(row, ctx.get("qual")))


def snippet_ids() -> list[int]:
    """Stored openings still waiting on their full text, best match first."""
    with db.connect() as con:
        rows = con.execute("SELECT * FROM jobs WHERE source='adzuna' AND status IN "
                           "('new','unsure','apply') ORDER BY total DESC, id").fetchall()
    return [r["id"] for r in rows if is_snippet(r)]


def _rescore(job_id: int, ctx: dict) -> None:
    with db.connect() as con:
        row = con.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        s = _score_row(row, ctx)
        con.execute("UPDATE jobs SET components=?, total=?, qual=? WHERE id=?",
                    (json.dumps(s["components"]), s["total"], _qual(row, ctx), job_id))


def rescore_all() -> int:
    """Rescore every stored job that is not discarded (SPEC 5.1)."""
    with db.connect() as con:
        rows = con.execute("SELECT * FROM jobs WHERE status != 'discarded'").fetchall()
    if not rows:
        return 0   # nothing to score, so do not wait for the embedding model
    ctx = context()
    done = 0
    with db.connect() as con:
        for row in rows:
            try:
                s = _score_row(row, ctx)
            except Exception:  # noqa: BLE001 - one unreadable record must not block the rest
                continue
            con.execute("UPDATE jobs SET components=?, total=?, qual=? WHERE id=?",
                        (json.dumps(s["components"]), s["total"], _qual(row, ctx), row["id"]))
            done += 1
    return done


def _today_quals() -> dict[int, dict]:
    with db.connect() as con:
        rows = con.execute("SELECT id, qual FROM jobs WHERE status='new'").fetchall()
    return {r["id"]: json.loads(r["qual"]) for r in rows if r["qual"]}


def recheck() -> dict:
    """Run after every change to the specs. Reads your qualifications from the
    master resume again, then rescores every stored job and looks once more for
    what each posting asks for that you lack. Reports what that changed for the
    openings on the Today page."""
    before = _today_quals()
    qualify.refresh()
    rescored = rescore_all()
    after = _today_quals()
    gained = lost = 0
    met: set[str] = set()
    for job_id, new in after.items():
        old = before.get(job_id)
        if not old:
            continue
        gained += new["qualifies"] and not old["qualifies"]
        lost += old["qualifies"] and not new["qualifies"]
        met |= set(old["skills"]["missing"]) - set(new["skills"]["missing"])
    return {"rescored": rescored, "today": len(after), "now_qualify": gained,
            "no_longer_qualify": lost, "skills_now_met": sorted(met, key=str.lower)}


def _vector(job: dict, desc: str):
    """The description's embedding. A source that already embedded some text
    (web-search hits are embedded to compare them with the example
    descriptions) passes {"text", "vector"} as _embedding. The vector is reused
    only when that text has the same words as desc: embed_long reads only the
    words, so whitespace that _text() trimmed makes no difference, while any
    other change means a stale vector. Anything else is embedded here."""
    pre = job.get("_embedding")
    if isinstance(pre, dict) and isinstance(pre.get("text"), str) and pre.get("vector") is not None \
            and pre["text"].replace("\x00", " ").split() == desc.split():
        return pre["vector"]
    return embeddings.embed_long(desc)


def ingest(job: dict, source: str | None = None, ctx: dict | None = None) -> tuple[int | None, bool]:
    """Store a job found by any source and score it. Returns (id, is_new).

    Deduplicates on company + title + city (SPEC section 6): the stored record
    keeps the fullest description and the best link. A posting the user has
    discarded is never brought back: (None, False)."""
    source = source or job.get("source") or "manual"
    title, loc, company = _text(job.get("title")), _text(job.get("location")), _text(job.get("company"))
    desc, url = _text(job.get("description")), _link(job.get("url"))
    smin, smax = _amount(job.get("salary_min")), _amount(job.get("salary_max"))
    if smin and smax and smin > smax:
        smin, smax = smax, smin
    key = dedup_key(company, title, loc, desc)
    manual = source == "manual"

    with db.connect() as con:
        old = con.execute("SELECT * FROM jobs WHERE dedup_key=?", (key,)).fetchone()
    if old and old["status"] == "discarded" and not manual:
        return None, False

    if old and not manual:
        # Merge: fullest description wins, employer's own link wins.
        changes = {}
        if len(desc) > len(old["description"] or ""):
            changes["description"] = desc
            changes["embedding"] = embeddings.to_blob(_vector(job, desc))
        if url and (not old["url"] or
                    SOURCE_RANK.get(source, 0) > SOURCE_RANK.get(old["source"], 0)):
            changes["url"], changes["source"] = url, source
        if not old["salary_min"] and not old["salary_max"] and (smin or smax):
            changes.update(salary_min=smin, salary_max=smax,
                           salary_is_estimated=int(bool(job.get("salary_is_estimated"))))
        if changes:
            with db.connect() as con:
                con.execute("UPDATE jobs SET " + ", ".join(f"{k}=?" for k in changes) +
                            " WHERE id=?", (*changes.values(), old["id"]))
            _rescore(old["id"], ctx or context())
        return old["id"], False

    remote = geo.is_remote(loc)
    latlon = _coords(job.get("lat"), job.get("lon"))
    if latlon is None:
        g = None if remote else geo.geocode(loc, restrict=False)
        latlon = (g[0], g[1]) if g else (None, None)
    vals = {
        "source": source, "company": company, "title": title, "location": loc,
        "lat": latlon[0], "lon": latlon[1], "is_remote": int(remote),
        "salary_min": smin, "salary_max": smax,
        "salary_is_estimated": int(bool(job.get("salary_is_estimated"))),
        "description": desc, "url": url,
        "embedding": embeddings.to_blob(_vector(job, desc)) if desc else None,
    }
    with db.connect() as con:
        if old:   # a manual paste of something already stored: the user's text replaces it
            job_id = old["id"]
            con.execute("UPDATE jobs SET " + ", ".join(f"{k}=?" for k in vals) + " WHERE id=?",
                        (*vals.values(), job_id))
            if old["status"] == "discarded":
                con.execute("UPDATE jobs SET status='new' WHERE id=?", (job_id,))
        else:
            cols = list(vals) + ["dedup_key", "first_seen", "status"]
            job_id = con.execute(
                f"INSERT INTO jobs({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})",
                (*vals.values(), key, _now(), "new")).lastrowid
    _rescore(job_id, ctx or context())
    return job_id, old is None


def set_description(job_id: int, description: str, ctx: dict | None = None) -> None:
    """Save the whole posting (read from its page, or pasted in) and rescore."""
    with db.connect() as con:
        con.execute("UPDATE jobs SET description=?, embedding=?, full_text=1 WHERE id=?",
                    (description, embeddings.to_blob(embeddings.embed_long(description)), job_id))
    _rescore(job_id, ctx or context())


def _public(row) -> dict:
    d = {k: row[k] for k in row.keys() if k != "embedding"}
    d["components"] = json.loads(d["components"]) if d["components"] else {}
    d["qual"] = json.loads(d["qual"]) if d.get("qual") else None
    for k in ("is_remote", "salary_is_estimated", "shown_to_user"):
        d[k] = bool(d[k])
    return d


def get(job_id: int) -> dict | None:
    with db.connect() as con:
        row = con.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not row:
        return None
    job = _public(row)
    if job["qual"] is None:
        job["qual"] = _evaluate(job, None)
    return _with_help(job)


def _with_help(job: dict) -> dict:
    """What the Unsure bucket shows when a posting could not be found (SPEC 7.1)."""
    job["search_query"] = " ".join(f'"{x}"' for x in (job["company"], job["title"]) if x) + " careers"
    with db.connect() as con:
        c = con.execute("SELECT careers_url FROM companies WHERE name=? COLLATE NOCASE",
                        (job["company"] or "",)).fetchone()
    job["careers_url"] = c["careers_url"] if c else None
    return job


def list_jobs(view: str, mark_shown: bool = False) -> list[dict]:
    where = {"today": "status='new'", "unsure": "status='unsure'", "applied": "status='apply'",
             "history": "1=1"}.get(view, "status='new'")
    with db.connect() as con:
        rows = con.execute(f"SELECT * FROM jobs WHERE {where} "
                           "ORDER BY total DESC, id DESC").fetchall()
        out = [_public(r) for r in rows]
        missing = [j for j in out if j["qual"] is None]
        if missing:     # stored before qualifications existed: work them out once
            qctx = qualify.context()
            for j in missing:
                j["qual"] = _evaluate(j, qctx)
                con.execute("UPDATE jobs SET qual=? WHERE id=?", (json.dumps(j["qual"]), j["id"]))
        if mark_shown:
            # carried_over: it was already on screen in an earlier session and
            # never got a choice (SPEC 7.1, "undecided openings at exit").
            for j in out:
                j["carried_over"] = j["shown_to_user"] and (j["first_seen"] or "") < SESSION_START
            con.execute("UPDATE jobs SET shown_to_user=1 WHERE status='new' AND shown_to_user=0")
    return [_with_help(j) for j in out] if view == "unsure" else out


SESSION_START = _now()   # when this run of the app began


def undecided_count() -> int:
    """Openings shown to the user that still have no choice."""
    with db.connect() as con:
        return con.execute("SELECT COUNT(*) c FROM jobs WHERE status='new' AND shown_to_user=1"
                           ).fetchone()["c"]


def discard_undecided() -> int:
    with db.connect() as con:
        return con.execute("UPDATE jobs SET status='discarded' WHERE status='new' "
                           "AND shown_to_user=1").rowcount


def set_status(job_id: int, status: str) -> dict | None:
    if status not in STATUSES:
        raise ValueError(f"Unknown status: {status}")
    with db.connect() as con:
        con.execute("UPDATE jobs SET status=? WHERE id=?", (status, job_id))
    return get(job_id)


def set_availability(job_id: int, availability: str | None) -> None:
    with db.connect() as con:
        con.execute("UPDATE jobs SET availability=?, last_checked=? WHERE id=?",
                    (availability, _now(), job_id))
