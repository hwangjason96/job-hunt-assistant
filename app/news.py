"""News for the Today page: the user's target companies, then topics set in
sources.yaml (OPT, CPT and immigration as shipped).

Headlines come from the search provider's news search (Brave; request, reply
shape and the site: filter checked against the live service on 2026-11-30).
A short list of named outlets is tried first; other sources fill in only when
those have too little. Headlines are stored locally and fetched again at most
once a day, the first time the Today page is opened that day. No LLM is
involved, and only the headline, a short summary and the link are kept: the
articles themselves are never fetched."""
from __future__ import annotations

import html
import json
import re
import threading
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

from . import config, db, fetch, specs
from .sources import company as companies

URL = "https://api.search.brave.com/res/v1/news/search"
FRESHNESS = ("pd", "pw", "pm", "py")

_state = {"running": False}
_lock = threading.Lock()


def _cfg() -> dict:
    cfg = config.sources().get("news")
    return cfg if isinstance(cfg, dict) else {}


def _limit(key: str, default: int, top: int) -> int:
    try:
        return max(1, min(top, int(_cfg().get(key, default))))
    except (TypeError, ValueError):
        return default


def _fresh(value=None) -> str:
    for v in (value, _cfg().get("freshness")):
        if v in FRESHNESS:
            return v
    return "pw"


def _plain(s, n: int) -> str:
    s = re.sub(r"<[^>]+>", "", s) if isinstance(s, str) else ""
    return " ".join(s.split())[:n]


def _words(text) -> str:
    return " " + " ".join(re.sub(r"[^a-z0-9]+", " ", str(text).lower()).split()) + " "


def _mentions(text: str, name) -> bool:
    """Whole words only: "OPT" is not in "adopt", "Tech" is not in "Initech"."""
    words = _words(name).strip()
    return bool(words) and f" {words} " in _words(text)


def outlets() -> list[dict]:
    """The named outlets in sources.yaml, skipping entries in the wrong shape."""
    rows = _cfg().get("outlets")
    out = []
    for o in rows if isinstance(rows, list) else []:
        if not isinstance(o, dict) or not isinstance(o.get("name"), str):
            continue
        domains = [d.lower().strip() for d in (o.get("domains") or []) if isinstance(d, str)
                   and re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", d.lower().strip())] \
            if isinstance(o.get("domains"), list) else []
        feeds = [f for f in (o.get("feeds") or []) if isinstance(f, str)
                 and f.startswith("https://") and len(f) < 300] \
            if isinstance(o.get("feeds"), list) else []
        if domains:
            out.append({"name": o["name"], "domains": domains, "feeds": feeds,
                        "headline_only": o.get("headline_only") is True})
    return out


def topics() -> list[dict]:
    rows = _cfg().get("topics")
    out = []
    for t in rows if isinstance(rows, list) else []:
        if not isinstance(t, dict) or not isinstance(t.get("name"), str) or \
                not isinstance(t.get("query"), str) or not t["query"].strip():
            continue
        lists = {k: [x for x in (t.get(k) or []) if isinstance(x, str) and x.strip()]
                 if isinstance(t.get(k), list) else [] for k in ("strong", "weak", "context")}
        if lists["strong"] or lists["weak"]:
            out.append({"name": t["name"][:80], "query": t["query"].strip()[:200],
                        "freshness": t.get("freshness"), **lists})
    return out


def outlet_of(host: str, named: list[dict]) -> dict | None:
    host = host.lower().removeprefix("www.")
    for o in named:
        if any(host == d or host.endswith("." + d) for d in o["domains"]):
            return o
    return None


def about_company(text: str, company: str, aliases=()) -> bool:
    return any(_mentions(text, n) for n in (company, *aliases))


def _weak(text: str, word: str) -> bool:
    """An abbreviation written in capitals in the settings must be in capitals
    in the headline too, so "OPT" does not match "opt out of"."""
    if word.isupper():
        return re.search(rf"(?<![A-Za-z0-9]){re.escape(word)}(?![A-Za-z0-9])", text) is not None
    return _mentions(text, word)


def about_topic(text: str, topic: dict) -> bool:
    if any(_mentions(text, p) for p in topic["strong"]):
        return True
    return any(_weak(text, w) for w in topic["weak"]) and \
        any(_mentions(text, c) for c in topic["context"])


# ---- outlets read from their own headline feeds -----------------------------------------

def _ago(when: datetime) -> str:
    mins = int((datetime.now(timezone.utc) - when).total_seconds() // 60)
    if mins < 0:
        return ""
    if mins < 60:
        return f"{max(mins, 1)} minute{'s' if mins != 1 else ''} ago"
    if mins < 48 * 60:
        return f"{mins // 60} hour{'s' if mins // 60 != 1 else ''} ago"
    return f"{mins // 1440} days ago"


def parse_feed(xml: str, outlet: dict) -> list[dict]:
    """Headlines from one RSS feed. Read with patterns, not an XML parser, so a
    hostile feed cannot make the parser do anything; only the title, link and
    date of each item are taken."""
    out = []
    for item in re.findall(r"<item\b[^>]*>(.*?)</item>", xml if isinstance(xml, str) else "", flags=re.S)[:200]:
        def tag(name: str) -> str:
            m = re.search(rf"<{name}\b[^>]*>(.*?)</{name}>", item, flags=re.S)
            raw = m.group(1) if m else ""
            raw = re.sub(r"^\s*<!\[CDATA\[(.*?)\]\]>\s*$", r"\1", raw, flags=re.S)
            return html.unescape(raw).strip()
        title, url = _plain(tag("title"), 200), tag("link")
        try:
            parts = urlsplit(url)
        except ValueError:
            continue
        host = parts.netloc.lower().removeprefix("www.")
        if not title or parts.scheme != "https" or len(url) > 600 or \
                not any(host == d or host.endswith("." + d) for d in outlet["domains"]):
            continue                     # a feed may only link to its own outlet
        try:
            when = parsedate_to_datetime(tag("pubDate"))
            when = when if when.tzinfo else when.replace(tzinfo=timezone.utc)
            published, age = when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"), _ago(when)
        except (TypeError, ValueError, OverflowError):
            published, age = "", ""
        out.append({"title": title, "url": url.split("?")[0], "source": host,
                    "outlet": outlet["name"], "snippet": "", "published": published, "age": age})
    return out


def feed_headlines() -> list[dict]:
    """Everything currently in the feeds of outlets that publish one. A feed
    that cannot be read is skipped."""
    out, seen = [], set()
    for outlet in outlets():
        for url in outlet["feeds"]:
            try:
                items = parse_feed(fetch.get(url, max_age_s=6 * 3600), outlet)
            except Exception:  # noqa: BLE001
                continue
            for x in items:
                if x["url"] not in seen:
                    seen.add(x["url"])
                    out.append(x)
    return out


def parse(payload, group: str, relevant, named: list[dict] | None = None) -> list[dict]:
    """Headlines from one reply that pass relevant(text). Links must be ordinary
    web addresses, sites this app never reads are left out, and a headline
    carried by a second site is kept once. Newest first."""
    named = outlets() if named is None else named
    rows = payload.get("results") if isinstance(payload, dict) else None
    out, seen = [], set()
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        title, url = _plain(r.get("title"), 200), r.get("url")
        if not title or not isinstance(url, str) or len(url) > 600:
            continue
        try:
            parts = urlsplit(url)
        except ValueError:
            continue
        if parts.scheme not in ("http", "https") or "." not in parts.netloc or companies.blocked(url):
            continue
        snippet = _plain(r.get("description"), 300)
        if not relevant(f"{title} {snippet}"):
            continue
        key = _words(title).strip()
        if key in seen:
            continue
        seen.add(key)
        published = r.get("page_age") if isinstance(r.get("page_age"), str) else ""
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T[\d:.]+(Z|[+-]\d\d:\d\d)?", published):
            published = ""
        host = parts.netloc.lower().removeprefix("www.")
        outlet = outlet_of(host, named)
        out.append({"company": group, "title": title, "url": url, "source": host,
                    "outlet": outlet["name"] if outlet else None,
                    # Some outlets are headline only: no summary is kept for them.
                    "snippet": "" if outlet and outlet["headline_only"] else snippet,
                    "published": published, "age": _plain(r.get("age"), 30)})
    out.sort(key=lambda x: x["published"], reverse=True)
    return out


def pick(found: list[dict], n: int) -> list[dict]:
    """The n to show: the newest from each named outlet in turn, so one outlet
    cannot fill a section, then other sources if there is still room."""
    named = [x for x in found if x["outlet"]]
    by_outlet: dict[str, list[dict]] = {}
    for x in named:
        by_outlet.setdefault(x["outlet"], []).append(x)
    chosen = [rows[rank] for rank in range(max(map(len, by_outlet.values()), default=0))
              for rows in by_outlet.values() if rank < len(rows)]
    chosen += [x for x in found if not x["outlet"]]
    return chosen[:n]


def _search(query: str, key: str, freshness: str) -> dict:
    raw = fetch.get(URL, {"q": query, "count": 20, "freshness": freshness},
                    headers={"X-Subscription-Token": key, "Accept": "application/json"},
                    max_age_s=6 * 3600, respect_robots=False)
    return json.loads(raw)


def fetch_group(group: str, query: str, relevant, key: str, n: int, freshness: str,
                from_feeds: list[dict] = ()) -> list[dict]:
    """Named outlets first (their search results, plus matching headlines from
    their own feeds); one wider search only if they came up short."""
    named = outlets()
    found: list[dict] = []
    if named:
        sites = " OR ".join(f"site:{d}" for o in named for d in o["domains"] if not o["feeds"])
        if sites:
            found = [x for x in parse(_search(f"{query} ({sites})", key, freshness), group, relevant, named)
                     if x["outlet"]]
        have = {_words(x["title"]).strip() for x in found}
        found += [{**x, "company": group} for x in from_feeds
                  if relevant(x["title"]) and _words(x["title"]).strip() not in have]
        found.sort(key=lambda x: x["published"], reverse=True)
    if len(pick(found, n)) < n and (not named or _cfg().get("other_sources_when_short", True) is not False):
        have = {_words(x["title"]).strip() for x in found}
        try:
            wider = parse(_search(query, key, freshness), group, relevant, named)
        except Exception:  # noqa: BLE001 - keep what the named outlets gave
            wider = []
        found += [x for x in wider if _words(x["title"]).strip() not in have]
    return pick(found, n)


def due(today: date | None = None) -> bool:
    """True once a day: the first time it is asked on a day with nothing
    fetched yet. A day on which the fetch failed outright may try again."""
    return db.get_state("news_date") != (today or date.today()).isoformat()


def refresh(today: date | None = None) -> dict:
    """Fetch headlines for the highest-ranked target companies and for each
    topic, and replace the stored ones. Yesterday's are kept if nothing at all
    could be fetched."""
    today = today or date.today()
    names = [c["value"] for c in specs.get_preferences()["companies"]][:_limit("max_companies", 8, 30)]
    subjects = topics()
    key = config.env("BRAVE_API_KEY")
    if not key:
        db.set_state("news_error", "News needs the Brave Search key, which is not saved. "
                                   "Add it under Specs, Settings.")
        return status()
    found, failed = [], 0
    feeds = feed_headlines()
    for name in names:
        aliases = config.aliases_for(name)
        try:
            rows = fetch_group(name, f'"{name}"', lambda t, n=name, a=aliases: about_company(t, n, a),
                               key, _limit("per_company", 3, 10), _fresh(), feeds)
            found += [{**r, "kind": "company"} for r in rows]
        except Exception:  # noqa: BLE001 - one company failing must not lose the rest
            failed += 1
    for t in subjects:
        try:
            rows = fetch_group(t["name"], t["query"], lambda text, t=t: about_topic(text, t),
                               key, _limit("per_topic", 5, 15), _fresh(t["freshness"]), feeds)
            found += [{**r, "kind": "topic"} for r in rows]
        except Exception:  # noqa: BLE001
            failed += 1
    if failed and failed == len(names) + len(subjects):
        db.set_state("news_error", "The news search could not be reached, so the last "
                                   "headlines fetched are shown. It will try again the next "
                                   "time this page is opened.")
        return status()
    with db.connect() as con:
        con.execute("DELETE FROM news")
        con.executemany(
            "INSERT INTO news(company, title, url, source, snippet, published, age, fetched_on, "
            "kind, outlet) VALUES(?,?,?,?,?,?,?,?,?,?)",
            [(n["company"], n["title"], n["url"], n["source"], n["snippet"], n["published"],
              n["age"], today.isoformat(), n["kind"], n["outlet"]) for n in found])
    db.set_state("news_error", None)
    db.set_state("news_date", today.isoformat())
    db.set_state("news_fetched_at", datetime.now(timezone.utc).isoformat())
    db.set_state("news_companies", json.dumps(names))
    db.set_state("news_topics", json.dumps([t["name"] for t in subjects]))
    return status()


def _guarded() -> None:
    try:
        refresh()
    except Exception as e:  # noqa: BLE001 - shown on the panel, never crashes the app
        db.set_state("news_error", f"The news could not be refreshed ({type(e).__name__}).")
    finally:
        _state["running"] = False


def refresh_if_due(background: bool = True) -> bool:
    """Called when the Today page opens. Starts at most one refresh a day."""
    with _lock:
        if _state["running"] or not due():
            return False
        _state["running"] = True
    if background:
        threading.Thread(target=_guarded, daemon=True).start()
    else:
        _guarded()
    return True


def _names(key: str) -> list[str]:
    try:
        names = json.loads(db.get_state(key) or "[]")
    except ValueError:
        return []
    return [n for n in names if isinstance(n, str)] if isinstance(names, list) else []


def status() -> dict:
    """What the Today page shows: headlines grouped by company in the user's
    ranking order, then by topic, with when they were fetched."""
    with db.connect() as con:
        rows = [dict(r) for r in con.execute("SELECT * FROM news ORDER BY id")]

    def groups(kind: str, names: list[str]) -> list[dict]:
        return [{"company": n, "items": [r for r in rows if r["company"] == n
                                         and (r.get("kind") or "company") == kind]} for n in names]
    return {"loading": _state["running"], "date": db.get_state("news_date"),
            "fetched_at": db.get_state("news_fetched_at"), "error": db.get_state("news_error"),
            "groups": groups("company", _names("news_companies")),
            "topics": groups("topic", _names("news_topics")),
            "outlets": [o["name"] for o in outlets()], "count": len(rows)}
