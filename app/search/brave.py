"""Brave Search API. Endpoint, header and response shape checked against
Brave's documentation on 2026-11-30."""
from __future__ import annotations

import json
import re

from .. import config, fetch

URL = "https://api.search.brave.com/res/v1/web/search"


class BraveSearch:
    def __init__(self, api_key: str):
        self.api_key = api_key

    def search(self, query: str, n: int = 10) -> list[dict]:
        minutes = config.sources().get("cache", {}).get("feed_minutes", 30)
        raw = fetch.get(URL, {"q": query, "count": min(n, 20)},
                        headers={"X-Subscription-Token": self.api_key,
                                 "Accept": "application/json"},
                        max_age_s=minutes * 60, respect_robots=False)
        return parse(json.loads(raw))[:n]


def parse(payload: dict) -> list[dict]:
    out = []
    for r in (payload.get("web") or {}).get("results") or []:
        if r.get("url"):
            out.append({"title": _plain(r.get("title")), "url": r["url"],
                        "snippet": _plain(r.get("description"))})
    return out


def _plain(s) -> str:
    return re.sub(r"<[^>]+>", "", s or "").strip()
