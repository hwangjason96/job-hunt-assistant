"""Search providers behind one small interface (SPEC 4.2):

    search(query, n=10) -> list[{title, url, snippet}]

Pick one with search_provider in config/sources.yaml, or SEARCH_PROVIDER in
.env. Google's Custom Search JSON API is deliberately not offered."""
from __future__ import annotations

from .. import config
from .brave import BraveSearch
from .stubs import SerpApiSearch, SerperSearch

PROVIDERS = {"brave": (BraveSearch, "BRAVE_API_KEY"),
             "serper": (SerperSearch, "SERPER_API_KEY"),
             "serpapi": (SerpApiSearch, "SERPAPI_KEY")}


def provider():
    """Return (provider or None, plain-language reason when None)."""
    name = (config.env("SEARCH_PROVIDER") or config.sources().get("search_provider")
            or "brave").lower()
    if name not in PROVIDERS:
        return None, f"Unknown search provider '{name}'."
    cls, key_name = PROVIDERS[name]
    key = config.env(key_name)
    if not key:
        return None, f"Web search is off: no {key_name} is saved."
    if not getattr(cls, "built", True):
        return None, f"The {name} search provider is not built yet; use brave."
    return cls(key), None
