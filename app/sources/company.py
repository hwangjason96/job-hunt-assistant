"""Target companies, checked directly (SPEC section 6, steps 3 and 4): find the
careers page once, detect a Greenhouse / Lever / Ashby feed, cache the answer;
otherwise read the careers page with the LLM; otherwise fall back to search."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from .. import config, db, embeddings, fetch
from ..scoring import company_matches, cosine, normalize_name, normalize_title
from ..textutil import html_to_text, page_links
from . import feeds

LISTINGS_SCHEMA = {
    "type": "object",
    "properties": {"jobs": {"type": "array", "items": {
        "type": "object",
        "properties": {"title": {"type": "string"}, "location": {"type": "string"},
                       "url": {"type": "string"}},
        "required": ["title"]}}},
    "required": ["jobs"],
}
LISTINGS_SYSTEM = (
    "You are given the text of a company's careers page. Links appear as <address> after "
    "their text. List every open job on the page: its exact title as written, its location "
    "if shown, and its link if shown. Do not invent jobs. If the page lists no jobs, return "
    "an empty list.")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def blocked(url: str) -> bool:
    try:
        host = urlsplit(url).netloc.lower()
    except (ValueError, AttributeError):    # not a web address at all: never fetch it
        return True
    return any(host == d or host.endswith("." + d)
               for d in config.sources().get("blocked_domains", []))


def shows(text: str, title: str) -> bool:
    """Does this page text still show the job? Every word of the title must appear."""
    words = normalize_title(title).split()
    hay = " " + normalize_title(text) + " "
    return bool(words) and all(f" {w} " in hay for w in words)


_CLOSED = re.compile(
    r"\b(position|job|role|posting|opening|vacancy|requisition|listing)\b[^.\n]{0,40}\b"
    r"(has been filled|is filled|was filled|been closed|is closed|is now closed|has closed|"
    r"has expired|is expired|no longer (available|open|active|accepting|exists?)|"
    r"not (be )?found|does not exist|was removed|has been removed)\b|"
    r"\b(no longer accepting applications|applications (are|have) (now )?closed|"
    r"page (was |could )?not (be )?found|job not found|error 404|404 not found)\b", re.I)


def looks_closed(text: str) -> bool:
    """Does the page say the posting is gone? Looks only near the top, where a
    closed posting says so; further down the same words can be about other jobs."""
    return bool(_CLOSED.search((text or "")[:1500]))


def get_row(name: str) -> dict | None:
    with db.connect() as con:
        r = con.execute("SELECT * FROM companies WHERE name=? COLLATE NOCASE", (name,)).fetchone()
    return dict(r) if r else None


def save_row(name: str, **fields) -> dict:
    fields["last_checked"] = _now().isoformat()
    with db.connect() as con:
        if con.execute("SELECT 1 FROM companies WHERE name=? COLLATE NOCASE", (name,)).fetchone():
            con.execute("UPDATE companies SET " + ", ".join(f"{k}=?" for k in fields) +
                        " WHERE name=? COLLATE NOCASE", (*fields.values(), name))
        else:
            cols = ["name", *fields]
            con.execute(f"INSERT INTO companies({', '.join(cols)}) "
                        f"VALUES({', '.join('?' * len(cols))})", (name, *fields.values()))
    return get_row(name)


def _token_fits(token: str, company: str) -> bool:
    a, b = re.sub(r"[^a-z0-9]", "", token.lower()), normalize_name(company).replace(" ", "")
    return bool(a) and bool(b) and (a in b or b in a)


def override(company: str) -> str | None:
    """A careers page set by hand in sources.yaml: an address, "skip", or None."""
    table = config.sources().get("careers_pages")
    want = " ".join(str(company).lower().split())
    for name, value in (table.items() if isinstance(table, dict) else []):
        if " ".join(str(name).lower().split()) != want or not isinstance(value, str):
            continue
        value = value.strip()
        if value.lower() == "skip":
            return "skip"
        parts = urlsplit(value)
        if parts.scheme in ("http", "https") and "." in parts.netloc:
            return value        # anything else written there is ignored, not trusted
    return None


def resolve(company: str, searcher=None) -> dict:
    """Return the cached companies row, working it out first if needed."""
    cfg = config.sources().get("company_feeds", {})
    row = get_row(company)
    fixed = override(company)
    if fixed and fixed.lower() == "skip":
        # Also clears anything cached from before the company was skipped.
        if row and row.get("feed_type") == "skip" and not row.get("careers_url"):
            return row
        return save_row(company, feed_type="skip", feed_token=None, careers_url=None,
                        team_page_url=None)
    if fixed:
        if row and row.get("careers_url") == fixed and row.get("feed_type") in (*feeds.URLS, "page"):
            return row
        hit = feeds.detect(fixed)
        if not hit:
            try:
                hit = feeds.detect(fetch.get(fixed))
            except Exception:  # noqa: BLE001 - unreachable now: still use the page given
                hit = None
        if hit:
            return save_row(company, feed_type=hit[0], feed_token=hit[1], careers_url=fixed,
                            team_page_url=None)
        return save_row(company, feed_type="page", feed_token=None, careers_url=fixed,
                        team_page_url=None)
    if row and row.get("feed_type") == "skip":      # no longer skipped: look again
        row = None
    if row and row.get("feed_type") in feeds.URLS:
        return row
    if row and row.get("feed_type") in ("page", "none") and row.get("last_checked"):
        age = _now() - datetime.fromisoformat(row["last_checked"])
        if age < timedelta(days=cfg.get("redetect_after_days", 7)):
            return row

    if cfg.get("guess_board_name", True):
        hit = feeds.guess(company)
        if hit:
            return save_row(company, feed_type=hit[0], feed_token=hit[1],
                            careers_url=feeds.board_page(*hit))
    if searcher is None:
        return save_row(company, feed_type="none")

    results = [r for r in searcher.search(f'"{company}" careers jobs', 5) if not blocked(r["url"])]
    for r in results:   # a search hit that is itself this company's board
        hit = feeds.detect(r["url"])
        if hit and _token_fits(hit[1], company):
            return save_row(company, feed_type=hit[0], feed_token=hit[1], careers_url=r["url"])
    for r in results[:2]:   # the company's own careers page may link or embed a board
        try:
            html = fetch.get(r["url"])
        except Exception:  # noqa: BLE001 - unreachable or not allowed: try the next
            continue
        hit = feeds.detect(html)
        if hit:
            return save_row(company, feed_type=hit[0], feed_token=hit[1], careers_url=r["url"])
        return save_row(company, feed_type="page", careers_url=r["url"])
    return save_row(company, feed_type="none")


def page_listings(company: str, careers_url: str, llm_client) -> list[dict]:
    """Any other careers page: the LLM extracts the listings, and code keeps
    only titles that really are on the page and links that really are in it."""
    minutes = config.sources().get("cache", {}).get("feed_minutes", 30)
    html = fetch.get(careers_url, max_age_s=minutes * 60)
    data = llm_client.complete(
        LISTINGS_SYSTEM, f"Careers page of {company}:\n\n" +
        html_to_text(html, links=True, base=careers_url)[:14000], LISTINGS_SCHEMA)
    plain = " ".join(html_to_text(html).lower().split())
    links = set(page_links(html, careers_url))
    out = []
    for j in data.get("jobs") or []:
        title = " ".join((j.get("title") or "").split())
        if not title or title.lower() not in plain:
            continue
        url = (j.get("url") or "").strip()
        out.append({"source": "page", "company": company, "title": title,
                    "location": (j.get("location") or "").strip(), "description": "",
                    "url": url if url in links else careers_url,
                    "salary_min": None, "salary_max": None, "salary_is_estimated": False})
    return out


# Words that mark a search hit as a list of jobs or an article, not one posting.
_NOT_A_POSTING = re.compile(
    r"\b(jobs|careers|hiring|salary|salaries|interview|interviews|guide|degree|"
    r"companies|how to|why|top \d+|best)\b|^\s*[\d,]+\s", re.I)


def _result_title(result_title: str, company: str, aliases=()) -> str:
    """The job title inside a search result's headline: the part before the
    site name, without the company name. 'NVIDIA Embedded Software Engineer |
    Careers' -> 'Embedded Software Engineer'."""
    head = re.split(r"\s+[-|–—@:·]\s+", result_title or "")[0]
    for name in sorted((company, *aliases), key=len, reverse=True):
        head = re.sub(rf"\b{re.escape(name)}\b", " ", head, flags=re.I)
    head = re.sub(r"\b(at|job application for)\b\s*$|^\s*\b(job application for)\b", " ", head, flags=re.I)
    return re.sub(r"\s+", " ", head).strip(" ,-|")


def _names_company(result: dict, company: str, aliases=()) -> bool:
    """Does the search hit itself (headline or web address) name the company?
    Words anywhere in the page body are not enough: any article can mention it."""
    if company_matches(result.get("title"), company, aliases):
        return True
    parts = urlsplit(result.get("url") or "")
    labels = set(re.split(r"[.\-]", parts.netloc.lower())) | {
        seg.lower() for seg in parts.path.split("/")[:3] if seg}
    return any(normalize_name(n).replace(" ", "") in labels for n in (company, *aliases)
               if len(normalize_name(n).replace(" ", "")) >= 2)


def _title_similarity(found: str, wanted: str) -> float:
    if not found.strip():
        return 0.0
    return cosine(embeddings.embed_short(found), embeddings.embed_short(wanted))


def fallback(company: str, titles: list[str], searcher, judge=None, aliases=(),
             example_vecs=()) -> list[dict]:
    """"<company>" "<job title>" careers. A hit is kept only if it passes every
    check, because a web search returns articles, job lists and personal sites
    as readily as postings:

    1. its page loads right now (results may be stale);
    2. it is one job posting, not a list or an article. judge(text), when given,
       asks the LLM and also reads the title, company, location and salary;
       without it the headline is screened for list-and-article wording;
    3. it belongs to this company: by the company the LLM read, else by the
       headline or web address naming the company (word tokens and aliases);
    4. its job title is similar enough to the wanted title (embedding similarity);
    5. its text is similar enough to the user's example descriptions."""
    cfg = config.sources().get("fallback_search", {})
    min_title = cfg.get("min_title_similarity", 0.6)
    min_desc = cfg.get("min_description_similarity", 0.35)
    skip = cfg.get("skip_domains", [])
    out, seen = [], set()
    for title in titles[:cfg.get("max_titles", 2)]:
        for r in searcher.search(f'"{company}" "{title}" careers',
                                 cfg.get("results_per_query", 5)):
            host = urlsplit(r["url"]).netloc.lower()
            if blocked(r["url"]) or r["url"] in seen or any(
                    host == d or host.endswith("." + d) for d in skip):
                continue
            seen.add(r["url"])
            headline = _result_title(r["title"], company, aliases)
            try:
                text = html_to_text(fetch.get(r["url"], max_age_s=0))
            except Exception:  # noqa: BLE001 - gone, or not allowed
                continue
            info = judge(text) if judge else None
            if info is not None:
                if not info.get("is_single_job_posting"):
                    continue
                found_title = info.get("title") or headline
                if info.get("company"):
                    if not company_matches(info["company"], company, aliases):
                        continue
                elif not _names_company(r, company, aliases):
                    continue
            else:
                found_title = headline
                if _NOT_A_POSTING.search(headline) or not _names_company(r, company, aliases):
                    continue
                if not shows(text, found_title) or looks_closed(text):   # the job is gone
                    continue
            if _title_similarity(found_title, title) < min_title:
                continue
            vec = None
            if len(example_vecs):
                vec = embeddings.embed_long(text[:20000])
                if max(cosine(vec, v) for v in example_vecs) < min_desc:
                    continue
            info = info or {}
            out.append({"source": "search", "company": company, "title": found_title,
                        "location": info.get("location") or "",
                        "description": text[:20000], "url": r["url"],
                        "salary_min": info.get("salary_min"), "salary_max": info.get("salary_max"),
                        "salary_is_estimated": False,
                        # Already computed for the check above: jobs.ingest reuses
                        # it instead of embedding the same text a second time.
                        "_embedding": None if vec is None else {"text": text[:20000], "vector": vec}})
            break   # one confirmed posting per title is enough
    return out


def forget(name: str) -> None:
    """Drop what was cached about a company so the next run works it out again."""
    with db.connect() as con:
        con.execute("DELETE FROM companies WHERE name=? COLLATE NOCASE", (name,))
