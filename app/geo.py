"""Turning place names into coordinates (OpenStreetMap Nominatim, cached)."""
from __future__ import annotations

import json
import re

from . import config, fetch

NOMINATIM = "https://nominatim.openstreetmap.org/search"

# Shorthand people type that a map lookup gets wrong.
ALIASES = {
    "nyc": "New York City, NY", "ny": "New York City, NY", "jersey": "New Jersey",
    "nj": "New Jersey", "la": "Los Angeles, CA", "sf": "San Francisco, CA",
    "bay area": "San Francisco Bay Area, CA", "dc": "Washington, DC",
    "philly": "Philadelphia, PA", "tx": "Texas", "ca": "California",
}


def is_remote(location: str | None) -> bool:
    loc = (location or "").lower()
    if re.search(r"\b(no|not|non)[- ]remote\b", loc):
        return False
    return bool(re.search(r"\b(remote|anywhere|work from home|wfh)\b", loc)) and "hybrid" not in loc


def clean(location: str) -> str:
    s = re.sub(r"\([^)]*\)", " ", location or "")
    s = re.sub(r"\b(hybrid|on-?site|in-?office)\b", " ", s, flags=re.I)
    return re.sub(r"\s+", " ", s).strip(" ,-/|")


def geocode(place: str | None, restrict: bool = True):
    """Return (lat, lon, matched_name) or None. Never raises on network errors.

    restrict=True limits the lookup to the configured country, which suits the
    short names people type as preferences ("Jersey"). Job locations are looked
    up with restrict=False so that "Warsaw, Poland" is not matched to a US town."""
    q = clean(place or "")
    if not q:
        return None
    q = ALIASES.get(q.lower(), q)
    params = {"q": q, "format": "json", "limit": 1}
    cc = (config.scoring().get("geo") or {}).get("country_codes")
    if cc and restrict:
        params["countrycodes"] = cc
    rows = None
    for _ in range(2):  # one retry: the map service occasionally drops a request
        try:
            # An API endpoint, not a crawled page, so robots.txt does not apply.
            rows = json.loads(fetch.get(NOMINATIM, params, respect_robots=False))
            break
        except Exception:
            continue
    if not rows:
        return None
    return float(rows[0]["lat"]), float(rows[0]["lon"]), rows[0].get("display_name", q)
