"""Labor statistics for the Today page (SPEC section 10, step 2): how many
people were hired in the user's industry, from the Bureau of Labor Statistics
JOLTS survey. Figures are stored locally and rechecked only on the first boot
on or after each 7-day mark from the first boot."""
from __future__ import annotations

import json
import math
import re
from datetime import date, datetime, timedelta, timezone

import httpx

from . import config, db, specs

ELEMENTS = {"hires": "HI", "separations": "TS"}
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December")

SUGGEST_SYSTEM = (
    "You match a job seeker to one industry from a fixed list used by the US Bureau of "
    "Labor Statistics. Pick the single industry whose employers most often hire for the "
    "job titles given. Answer with the industry's code exactly as listed.")


class LaborError(Exception):
    """A problem worth showing on the labor statistics panel."""


def _cfg() -> dict:
    return config.labor()


def industries() -> list[dict]:
    """The list in labor.yaml, skipping any entry that is not a code and a name."""
    rows = _cfg().get("industries")
    out = []
    for i in rows if isinstance(rows, list) else []:
        if isinstance(i, dict) and i.get("code") is not None and isinstance(i.get("name"), str):
            code = str(i["code"])
            if re.fullmatch(r"\d{6}", code):
                out.append({"code": code, "name": i["name"]})
    return out


def industry_name(code: str | None) -> str | None:
    return next((i["name"] for i in industries() if i["code"] == code), None)


def series_id(code: str, what: str) -> str:
    return f"JTS{code}000000000{ELEMENTS[what]}L"


def chosen() -> str | None:
    code = db.get_state("labor_industry")
    return code if industry_name(code) else None


def suggest(llm_client) -> dict:
    """Ask the LLM which industry fits the user's target jobs (the user confirms)."""
    prefs = specs.get_preferences()
    listing = "\n".join(f"{i['code']}: {i['name']}" for i in industries())
    schema = {"type": "object",
              "properties": {"code": {"type": "string", "enum": [i["code"] for i in industries()]},
                             "reason": {"type": "string"}},
              "required": ["code"]}
    data = llm_client.complete(
        SUGGEST_SYSTEM,
        "Job titles wanted: " + ", ".join(t["value"] for t in prefs["titles"]) +
        "\nTarget companies: " + (", ".join(c["value"] for c in prefs["companies"]) or "none") +
        "\n\nIndustries:\n" + listing, schema)
    code = data.get("code") if isinstance(data.get("code"), str) else ""
    if not industry_name(code):
        code = "000000"
    reason = data.get("reason") if isinstance(data.get("reason"), str) else ""
    out = {"code": code, "name": industry_name(code), "reason": " ".join(reason.split())[:240]}
    db.set_state("labor_suggestion", json.dumps(out))
    return out


def suggestion() -> dict | None:
    raw = db.get_state("labor_suggestion")
    try:
        s = json.loads(raw) if raw else None
    except ValueError:
        return None
    if not isinstance(s, dict) or not industry_name(s.get("code")):
        return None
    return {"code": s["code"], "name": industry_name(s["code"]),
            "reason": s.get("reason") if isinstance(s.get("reason"), str) else ""}


def set_industry(code: str) -> None:
    code = code if isinstance(code, str) else ""
    if not industry_name(code):
        raise ValueError("Pick an industry from the list.")
    db.set_state("labor_industry", code)


# ---- the service ----------------------------------------------------------------

def parse(payload: dict) -> dict[str, dict[str, float]]:
    """{series id: {"2026-09": 927.0}} from the service's reply. Only monthly
    figures (M01 to M12) are kept; M13 is the yearly average."""
    if not isinstance(payload, dict):
        raise LaborError("The Bureau of Labor Statistics sent a reply this app could not read.")
    if payload.get("status") != "REQUEST_SUCCEEDED":
        said = payload.get("message")
        said = said if isinstance(said, list) else [said] if said else []
        msg = "; ".join(str(m) for m in said) or "no reason given"
        raise LaborError(f"The Bureau of Labor Statistics refused the request ({msg[:200]}).")
    results = payload.get("Results")
    series = results.get("series") if isinstance(results, dict) else None
    out: dict[str, dict[str, float]] = {}
    for s in series if isinstance(series, list) else []:
        if not isinstance(s, dict) or not isinstance(s.get("seriesID"), str):
            continue
        months = {}
        rows = s.get("data")
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            period, year = str(row.get("period") or ""), str(row.get("year") or "")
            try:
                n = int(period[1:])
                value = float(str(row.get("value")).replace(",", ""))
            except (TypeError, ValueError):
                continue
            # A count of people: a real, non-negative number, in a real month and year.
            if not (period.startswith("M") and 1 <= n <= 12 and re.fullmatch(r"(19|20)\d\d", year)):
                continue
            if not math.isfinite(value) or value < 0 or value > 1e7:
                continue
            months.setdefault(f"{year}-{n:02d}", value)     # the service lists newest first
        out[s["seriesID"]] = months
    return out


def fetch_series(code: str, today: date | None = None) -> dict[str, dict[str, float]]:
    today = today or date.today()
    cfg = _cfg()
    body = {"seriesid": [series_id(code, w) for w in ELEMENTS],
            "startyear": str(today.year - 2), "endyear": str(today.year)}
    key = config.env("BLS_API_KEY")
    url = cfg["api_url"]
    if key:
        url, body["registrationkey"] = cfg["api_url_with_key"], key
    try:
        r = httpx.post(url, json=body, timeout=30,
                       headers={"User-Agent": config.USER_AGENT})
        r.raise_for_status()
        payload = r.json()
    except (httpx.HTTPError, ValueError, TypeError) as e:
        raise LaborError("The Bureau of Labor Statistics could not be reached "
                         f"({type(e).__name__}).")
    try:
        keep = max(2, int(cfg.get("months_of_history", 12)) + 1)
    except (TypeError, ValueError):
        keep = 13
    return {sid: dict(sorted(months.items())[-keep:]) for sid, months in parse(payload).items()}


# ---- storage and the weekly check -----------------------------------------------

def _stored(sid: str) -> dict[str, float]:
    with db.connect() as con:
        rows = con.execute("SELECT period, value FROM labor_stats WHERE series_id=? "
                           "AND superseded=0 ORDER BY period", (sid,)).fetchall()
    return {r["period"]: r["value"] for r in rows
            if isinstance(r["value"], (int, float)) and re.fullmatch(r"\d{4}-\d{2}", r["period"] or "")}


def label(period: str) -> str:
    y, m = period.split("-")
    return f"{MONTHS[int(m) - 1]} {y}"


def amount(thousands: float) -> str:
    """The survey counts in thousands of people."""
    if thousands >= 1000:
        return f"{thousands / 1000:.1f}M"
    return f"{thousands:,.0f}K"


def _pct(new: float, old: float) -> str:
    if not old:
        return ""
    p = (new - old) / old * 100
    if abs(p) < 0.5:
        return "level with"
    return f"{'up' if p > 0 else 'down'} {abs(p):.0f}% from"


def store(fetched: dict[str, dict[str, float]], code: str) -> list[str]:
    """Save fetched figures, keeping replaced ones as history. Returns one plain
    sentence per change: a newly published month, or a revised earlier month."""
    now = datetime.now(timezone.utc).isoformat()
    changes: list[str] = []
    for what in ELEMENTS:
        sid = series_id(code, what)
        have, got = _stored(sid), fetched.get(sid) or {}
        newest = max(have) if have else None
        with db.connect() as con:
            for period, value in sorted(got.items()):
                if period in have and abs(have[period] - value) < 1e-9:
                    continue
                if period in have:
                    con.execute("UPDATE labor_stats SET superseded=1 WHERE series_id=? "
                                "AND period=? AND superseded=0", (sid, period))
                    changes.append(f"{what.capitalize()}: {label(period)} revised from "
                                   f"{amount(have[period])} to {amount(value)}")
                elif newest and period > newest:
                    before = max(p for p in {**have, **got} if p < period)
                    prev = got.get(before, have.get(before))
                    changes.append(
                        f"{what.capitalize()}: new month, {label(period)}, {amount(value)}" +
                        (f", {_pct(value, prev)} {label(before).split()[0]}" if prev else ""))
                con.execute("INSERT INTO labor_stats(series_id, period, value, fetched_at, "
                            "superseded) VALUES(?,?,?,?,0)", (sid, period, value, now))
    return changes


def _first_boot() -> date:
    raw = db.get_state("first_boot_date")
    try:
        return date.fromisoformat(raw) if raw else date.today()
    except ValueError:
        return date.today()


def _every() -> int:
    try:
        return max(1, int(_cfg().get("check_every_days", 7)))
    except (TypeError, ValueError):
        return 7


def _marks(today: date) -> int:
    return max(0, (today - _first_boot()).days // _every())


def next_check(today: date | None = None) -> date:
    today = today or date.today()
    try:
        return _first_boot() + timedelta(days=_every() * (_marks(today) + 1))
    except OverflowError:       # a first-boot date at the very end of the calendar
        return today


def due(today: date | None = None) -> bool:
    """True on the first boot (nothing stored), and on the first boot on or
    after each 7-day mark. Several missed marks still mean one check."""
    today = today or date.today()
    code = chosen()
    if not code:
        return False
    if not _stored(series_id(code, "hires")):
        return True
    last = db.get_state("labor_last_mark")
    try:
        return last is None or _marks(today) > int(last)
    except ValueError:          # the saved mark is unreadable: check, and save a good one
        return True


def check(today: date | None = None, force: bool = False) -> dict | None:
    """Fetch and compare if a check is due (or forced). Never raises: a failed
    check is recorded and tried again on the next boot."""
    today = today or date.today()
    code = chosen()
    if not code or not (force or due(today)):
        return None
    first_time = not _stored(series_id(code, "hires"))
    try:
        fetched = fetch_series(code, today)
        if not fetched.get(series_id(code, "hires")):
            raise LaborError("The Bureau of Labor Statistics sent no monthly figures for "
                             "this industry.")
        changes = store(fetched, code)
    except LaborError as e:
        db.set_state("labor_error", str(e))
        return {"error": str(e)}
    db.set_state("labor_error", None)
    db.set_state("labor_last_mark", str(_marks(today)))
    db.set_state("labor_last_check", today.isoformat())
    db.set_state("labor_changes", json.dumps(
        {"first": first_time, "changes": [] if first_time else changes}))
    return {"changes": changes, "first": first_time}


def panel(today: date | None = None) -> dict:
    """Everything the Today page's labor statistics panel shows."""
    today = today or date.today()
    code = chosen()
    out = {"industry": code, "industry_name": industry_name(code), "industries": industries(),
           "suggestion": suggestion(), "error": db.get_state("labor_error"),
           "last_check": db.get_state("labor_last_check"), "latest": None, "trend": [],
           "next_check": next_check(today).isoformat() if code else None,
           "changes": [], "first": False}
    if not code:
        return out
    hires = _stored(series_id(code, "hires"))
    seps = _stored(series_id(code, "separations"))
    if not hires:
        return out
    periods = sorted(hires)
    last = periods[-1]
    prev = periods[-2] if len(periods) > 1 else None
    out["latest"] = {
        "period": last, "label": label(last), "hires": hires[last],
        "hires_text": amount(hires[last]),
        "separations_text": amount(seps[last]) if last in seps else None,
        "previous_label": label(prev) if prev else None,
        "previous_text": amount(hires[prev]) if prev else None,
        "change_text": (f"{_pct(hires[last], hires[prev])} {label(prev).split()[0]}"
                        if prev else None),
        "change_pct": (round((hires[last] - hires[prev]) / hires[prev] * 100, 1)
                       if prev and hires[prev] else None)}
    out["trend"] = [{"period": p, "label": label(p), "value": hires[p], "text": amount(hires[p])}
                    for p in periods[-13:]]
    try:
        saved = json.loads(db.get_state("labor_changes") or "{}")
    except ValueError:
        saved = {}
    saved = saved if isinstance(saved, dict) else {}
    listed = saved.get("changes")
    out["changes"] = [c for c in listed if isinstance(c, str)] if isinstance(listed, list) else []
    out["first"] = saved.get("first") is True
    return out
