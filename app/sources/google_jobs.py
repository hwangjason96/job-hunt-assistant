"""Google's jobs panel, read through SerpAPI (SPEC section 6, step 2). Optional:
it runs only when a SERPAPI_KEY is saved. This is SerpAPI's paid service doing
the reading; the app itself never opens a Google page.

The field names below follow SerpAPI's google_jobs documentation. They have not
been checked against a live reply, because no key was available when this was
written; parse() skips anything that is not in the expected shape."""
from __future__ import annotations

import json

from .. import config, fetch
from . import company as companies

URL = "https://serpapi.com/search.json"


def key() -> str | None:
    return config.env("SERPAPI_KEY")


def _text(v) -> str:
    return " ".join(v.split()) if isinstance(v, str) else ""


def _link(row: dict) -> str:
    """The employer's or job board's own page when one is offered that the app
    is allowed to read; otherwise SerpAPI's share link, for the user to open."""
    options = row.get("apply_options")
    for o in options if isinstance(options, list) else []:
        link = o.get("link") if isinstance(o, dict) else None
        if isinstance(link, str) and link.startswith("http") and not companies.blocked(link):
            return link
    share = row.get("share_link")
    return share if isinstance(share, str) and share.startswith("http") else ""


def parse(payload: dict) -> list[dict]:
    out = []
    rows = payload.get("jobs_results") if isinstance(payload, dict) else None
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict) or not _text(r.get("title")):
            continue
        desc = r.get("description")
        out.append({
            "source": "google_jobs", "title": _text(r.get("title")),
            "company": _text(r.get("company_name")), "location": _text(r.get("location")),
            "description": desc.strip() if isinstance(desc, str) else "",
            "url": _link(r),
            # Salaries arrive as free text ("$120K-$150K a year"); they are left
            # out rather than guessed, so the job is labeled "salary not listed".
            "salary_min": None, "salary_max": None, "salary_is_estimated": False,
        })
    return out


def search(title: str, where: str | None = None) -> list[dict]:
    k = key()
    if not k:
        return []
    minutes = config.sources().get("cache", {}).get("feed_minutes", 30)
    params = {"engine": "google_jobs", "q": f"{title} {where}".strip() if where else title,
              "hl": "en"}
    raw = fetch.get(URL, params, secret_params={"api_key": k}, max_age_s=minutes * 60,
                    respect_robots=False)
    return parse(json.loads(raw))
