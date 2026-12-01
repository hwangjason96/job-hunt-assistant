"""Public JSON job feeds of Greenhouse, Lever and Ashby. Shapes recorded from
the live feeds on 2026-11-30 (see tests/fixtures)."""
from __future__ import annotations

import json
import re

import httpx

from .. import config, fetch
from ..scoring import normalize_name
from ..textutil import html_to_text, unescape

URLS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{token}/jobs",
    "lever": "https://api.lever.co/v0/postings/{token}",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{token}",
}
PARAMS = {"greenhouse": {"content": "true"}, "lever": {"mode": "json"},
          "ashby": {"includeCompensation": "true"}}
BOARD_PAGES = {"greenhouse": "https://job-boards.greenhouse.io/{token}",
               "lever": "https://jobs.lever.co/{token}",
               "ashby": "https://jobs.ashbyhq.com/{token}"}
# How a board shows up in a link on a careers page or in a search result.
PATTERNS = [
    ("greenhouse", r"(?:job-boards|boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board\?for=)?([A-Za-z0-9_-]+)"),
    ("lever", r"jobs\.lever\.co/([A-Za-z0-9_-]+)"),
    ("ashby", r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)"),
]


def detect(text: str) -> tuple[str, str] | None:
    """Find a Greenhouse, Lever or Ashby board reference in a URL or page source."""
    for kind, pat in PATTERNS:
        m = re.search(pat, text or "")
        if m and m.group(1).lower() not in ("embed", "api", "v1"):
            return kind, m.group(1)
    return None


def board_page(kind: str, token: str) -> str:
    return BOARD_PAGES[kind].format(token=token)


def _remote(location: str, workplace: str | None) -> str:
    if (workplace or "").lower() == "remote" and "remote" not in location.lower():
        return f"Remote ({location})" if location else "Remote"
    return location


def parse_greenhouse(payload: dict, company: str) -> list[dict]:
    return [{
        "source": "greenhouse", "company": j.get("company_name") or company,
        "title": (j.get("title") or "").strip(),
        "location": ((j.get("location") or {}).get("name") or "").strip(),
        "description": html_to_text(unescape(j.get("content"))),
        "url": j.get("absolute_url") or "",
        "salary_min": None, "salary_max": None, "salary_is_estimated": False,
    } for j in payload.get("jobs") or []]


def parse_lever(payload: list, company: str) -> list[dict]:
    out = []
    for j in payload or []:
        parts = [j.get("descriptionPlain") or ""]
        for lst in j.get("lists") or []:
            parts.append(f"{lst.get('text', '')}\n{html_to_text(lst.get('content', ''))}")
        parts.append(j.get("additionalPlain") or "")
        sal = j.get("salaryRange") or {}
        yearly = "year" in str(sal.get("interval", "")).lower()
        cats = j.get("categories") or {}
        out.append({
            "source": "lever", "company": company, "title": (j.get("text") or "").strip(),
            "location": _remote((cats.get("location") or "").strip(), j.get("workplaceType")),
            "description": "\n\n".join(p.strip() for p in parts if p and p.strip()),
            "url": j.get("hostedUrl") or "",
            "salary_min": sal.get("min") if yearly else None,
            "salary_max": sal.get("max") if yearly else None, "salary_is_estimated": False,
        })
    return out


def parse_ashby(payload: dict, company: str) -> list[dict]:
    out = []
    for j in payload.get("jobs") or []:
        if j.get("isListed") is False:
            continue
        lo = hi = None
        for tier in ((j.get("compensation") or {}).get("compensationTiers") or [])[:1]:
            for c in tier.get("components") or []:
                if c.get("compensationType") == "Salary" and "YEAR" in str(c.get("interval")):
                    lo, hi = c.get("minValue"), c.get("maxValue")
        out.append({
            "source": "ashby", "company": company, "title": (j.get("title") or "").strip(),
            "location": _remote((j.get("location") or "").strip(), j.get("workplaceType")),
            "description": j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml") or ""),
            "url": j.get("jobUrl") or "",
            "salary_min": lo, "salary_max": hi, "salary_is_estimated": False,
        })
    return out


PARSERS = {"greenhouse": parse_greenhouse, "lever": parse_lever, "ashby": parse_ashby}


def fetch_feed(kind: str, token: str, company: str, max_age_s: float | None = None) -> list[dict]:
    """Read a company's public feed. Raises httpx.HTTPError when it is missing."""
    if max_age_s is None:
        max_age_s = config.sources().get("cache", {}).get("feed_minutes", 30) * 60
    raw = fetch.get(URLS[kind].format(token=token), PARAMS[kind], max_age_s=max_age_s,
                    respect_robots=False, timeout=40)
    return [j for j in PARSERS[kind](json.loads(raw), company) if j["title"]]


def guess(company: str) -> tuple[str, str] | None:
    """Try the company's own name as its board name on each system."""
    plain = normalize_name(company)
    if not plain:
        return None
    best: tuple[int, str, str] | None = None
    for token in dict.fromkeys([plain.replace(" ", ""), plain.replace(" ", "-")]):
        for kind in ("greenhouse", "lever", "ashby"):
            try:
                jobs = fetch_feed(kind, token, company)
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                continue
            if not jobs:
                continue
            # Greenhouse states whose board it is; make sure it is this company.
            if kind == "greenhouse":
                theirs = normalize_name(jobs[0]["company"]).replace(" ", "")
                ours = plain.replace(" ", "")
                if theirs and ours not in theirs and theirs not in ours:
                    continue
            # A company that moved systems can leave a near-empty old board
            # behind, so the board with the most postings wins.
            if best is None or len(jobs) > best[0]:
                best = (len(jobs), kind, token)
    return (best[1], best[2]) if best else None
