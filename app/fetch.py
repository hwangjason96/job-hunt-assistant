"""Polite fetching (SPEC section 2): generic user agent, every response cached
in page_cache, about one request per second per site, robots.txt respected for
web pages (API endpoints pass respect_robots=False)."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlencode, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from . import config, db

MIN_INTERVAL = 1.0
_last: dict[str, float] = {}
_locks: dict[str, threading.Lock] = {}
_robots: dict[str, RobotFileParser | None] = {}
_guard = threading.Lock()


def _host_lock(host: str) -> threading.Lock:
    with _guard:
        return _locks.setdefault(host, threading.Lock())


def _allowed(url: str) -> bool:
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    if origin not in _robots:
        rp = RobotFileParser()
        try:
            r = httpx.get(origin + "/robots.txt", headers={"User-Agent": config.USER_AGENT},
                          timeout=10, follow_redirects=True)
            rp.parse(r.text.splitlines() if r.status_code == 200 else [])
            _robots[origin] = rp
        except httpx.HTTPError:
            _robots[origin] = None  # robots unreachable: allow
    rp = _robots[origin]
    return True if rp is None else rp.can_fetch(config.USER_AGENT, url)


# Called at the start of every get(). The online search uses it to stop
# between requests when the user presses Stop.
before_get = None


def get(url: str, params: dict | None = None, *, headers: dict | None = None,
        secret_params: dict | None = None, use_cache: bool = True,
        max_age_s: float | None = None, respect_robots: bool = True,
        timeout: float = 20) -> str:
    """GET a URL and return its text. Raises PermissionError when robots.txt
    forbids it and httpx.HTTPError on network or HTTP failure. secret_params
    (API keys) are sent with the request but never written to the cache."""
    if before_get is not None:
        before_get()
    full = url + ("?" + urlencode(params) if params else "")
    target = full
    if secret_params:
        target += ("&" if "?" in full else "?") + urlencode(secret_params)
    if use_cache:
        with db.connect() as con:
            row = con.execute("SELECT fetched_at, content FROM page_cache WHERE url=?",
                              (full,)).fetchone()
        if row:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(row["fetched_at"])).total_seconds()
            if max_age_s is None or age <= max_age_s:
                return row["content"]
    if respect_robots and not _allowed(full):
        raise PermissionError(f"robots.txt does not allow fetching {full}")
    host = urlsplit(full).netloc
    with _host_lock(host):
        wait = MIN_INTERVAL - (time.monotonic() - _last.get(host, 0))
        if wait > 0:
            time.sleep(wait)
        try:
            r = httpx.get(target, headers={"User-Agent": config.USER_AGENT, **(headers or {})},
                          timeout=timeout, follow_redirects=True)
        finally:
            _last[host] = time.monotonic()
    r.raise_for_status()
    with db.connect() as con:
        con.execute("INSERT OR REPLACE INTO page_cache(url, fetched_at, content) VALUES(?,?,?)",
                    (full, datetime.now(timezone.utc).isoformat(), r.text))
    return r.text
