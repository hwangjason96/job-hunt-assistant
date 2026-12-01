"""Adzuna job search API. Request and response fields checked against
https://developer.adzuna.com/docs/search on 2026-11-30."""
from __future__ import annotations

import json
import re

from .. import config, fetch

BASE = "https://api.adzuna.com/v1/api/jobs/{country}/search/1"


def keys() -> tuple[str, str] | None:
    app_id, app_key = config.env("ADZUNA_APP_ID"), config.env("ADZUNA_APP_KEY")
    return (app_id, app_key) if app_id and app_key else None


def search(what: str, where: str | None = None) -> list[dict]:
    k = keys()
    if not k:
        return []
    cfg = config.sources()
    a = cfg.get("adzuna", {})
    params = {"what": what, "results_per_page": a.get("results_per_page", 20),
              "content-type": "application/json"}
    if where:
        params["where"] = where
    raw = fetch.get(BASE.format(country=a.get("country", "us")), params,
                    secret_params={"app_id": k[0], "app_key": k[1]},
                    max_age_s=cfg.get("cache", {}).get("feed_minutes", 30) * 60,
                    respect_robots=False)
    return parse(json.loads(raw))


def _plain(s) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", s if isinstance(s, str) else "")).strip()


def _name(v):
    return v.get("display_name") if isinstance(v, dict) else None


def parse(payload: dict) -> list[dict]:
    out = []
    for r in payload.get("results") or []:
        if not isinstance(r, dict):
            continue
        title = _plain(r.get("title"))
        if not title:
            continue
        out.append({
            "source": "adzuna", "title": title,
            "company": _plain(_name(r.get("company"))),
            "location": _plain(_name(r.get("location"))),
            "lat": r.get("latitude"), "lon": r.get("longitude"),
            # Adzuna descriptions are truncated snippets.
            "description": _plain(r.get("description")),
            "url": r.get("redirect_url") or "",
            "salary_min": r.get("salary_min"), "salary_max": r.get("salary_max"),
            # Some salaries are Adzuna's own estimate, not the employer's figure.
            "salary_is_estimated": str(r.get("salary_is_predicted", "0")) == "1",
        })
    return out
