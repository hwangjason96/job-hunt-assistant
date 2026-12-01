"""Preferences, example job descriptions, and key phrases (SPEC 5 and 5.1)."""
from __future__ import annotations

import math
import re
from datetime import datetime, timezone

from . import db, embeddings, geo

LIST_KINDS = {"areas": "area", "titles": "title", "companies": "company"}

PHRASE_SCHEMA = {
    "type": "object",
    "properties": {"phrases": {"type": "array", "items": {
        "type": "object",
        "properties": {"phrase": {"type": "string"},
                       "weight": {"type": "number", "minimum": 1, "maximum": 10}},
        "required": ["phrase", "weight"]}}},
    "required": ["phrases"],
}
PHRASE_SYSTEM = (
    "You read job descriptions a person considers ideal and list the key phrases that "
    "define what they are looking for: skills, tools, responsibilities, domains, and "
    "seniority signals. Use short phrases (1 to 4 words) copied from the text. Give each "
    "an importance weight from 1 (minor) to 10 (defining). Return 15 to 30 phrases and "
    "skip generic filler such as 'team player' or 'fast-paced'.")


def get_preferences() -> dict:
    out = {"areas": [], "titles": [], "companies": [], "income": None}
    with db.connect() as con:
        for r in con.execute("SELECT * FROM preferences ORDER BY rank, id"):
            if r["kind"] == "income":
                try:
                    v = float(r["value"])
                except ValueError:
                    v = float("nan")
                out["income"] = v if math.isfinite(v) and v > 0 else None
            elif r["kind"] == "area":
                out["areas"].append({"value": r["value"], "rank": r["rank"], "lat": r["lat"],
                                     "lon": r["lon"], "resolved": r["resolved"]})
            else:
                out["titles" if r["kind"] == "title" else "companies"].append(
                    {"value": r["value"], "rank": r["rank"]})
    return out


def has_preferences() -> bool:
    with db.connect() as con:
        return con.execute("SELECT 1 FROM preferences LIMIT 1").fetchone() is not None


def _clean_list(items) -> list[str]:
    seen, out = set(), []
    for x in items if isinstance(items, (list, tuple)) else []:
        v = x.get("value") if isinstance(x, dict) else x
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            v = str(v)
        v = v.strip() if isinstance(v, str) else ""
        if v and v.lower() not in seen:
            seen.add(v.lower())
            out.append(v)
    return out


def save_preferences(body: dict) -> dict:
    for key in ("areas", "titles", "companies"):
        if isinstance(body.get(key), str):   # one name sent as plain text, not a list
            body = {**body, key: [body[key]]}
    income = body.get("income")
    if isinstance(income, bool):
        raise ValueError("Threshold income must be a number, for example 120000.")
    if income not in (None, ""):
        try:
            income = float(income)
        except (TypeError, ValueError):
            raise ValueError("Threshold income must be a number, for example 120000.")
        if not math.isfinite(income) or income < 0 or income > 1e9:
            raise ValueError("Threshold income must be a positive number, for example 120000.")
    old = {a["value"].lower(): a for a in get_preferences()["areas"]}
    rows = []
    for rank, v in enumerate(_clean_list(body.get("areas"))):
        prev = old.get(v.lower())
        if prev and prev["lat"] is not None:
            g = (prev["lat"], prev["lon"], prev["resolved"])
        else:
            g = geo.geocode(v) or (None, None, None)
        rows.append(("area", v, rank, *g))
    for key in ("titles", "companies"):
        for rank, v in enumerate(_clean_list(body.get(key))):
            rows.append((LIST_KINDS[key], v, rank, None, None, None))
    if income not in (None, "", 0):
        rows.append(("income", str(income), 0, None, None, None))
    with db.connect() as con:
        con.execute("DELETE FROM preferences")
        con.executemany("INSERT INTO preferences(kind, value, rank, lat, lon, resolved) "
                        "VALUES(?,?,?,?,?,?)", rows)
    return get_preferences()


# ---- example job descriptions ------------------------------------------------

def list_examples() -> list[dict]:
    with db.connect() as con:
        return [{"id": r["id"], "text": r["text"]} for r in
                con.execute("SELECT id, text FROM example_descriptions ORDER BY id")]


def add_example(text: str) -> dict:
    text = text.strip()
    if not text:
        raise ValueError("The description is empty.")
    blob = embeddings.to_blob(embeddings.embed_long(text))
    with db.connect() as con:
        i = con.execute("INSERT INTO example_descriptions(text, embedding, created) VALUES(?,?,?)",
                        (text, blob, datetime.now(timezone.utc).isoformat())).lastrowid
    return {"id": i, "text": text}


def delete_example(example_id: int) -> None:
    with db.connect() as con:
        con.execute("DELETE FROM example_descriptions WHERE id=?", (example_id,))


def example_vectors() -> list:
    with db.connect() as con:
        return [embeddings.from_blob(r["embedding"]) for r in
                con.execute("SELECT embedding FROM example_descriptions") if r["embedding"]]


# ---- example resumes (style references for tailoring) ------------------------

STYLE_MAX_LINES = 16
STYLE_MAX_CHARS = 2400
_BULLET = re.compile(r"^\s*(?:[-*\u2022\u25aa\u25cf\u2023\u2013\u2043>]|\d+[.)])\s+")


def list_example_resumes() -> list[dict]:
    with db.connect() as con:
        return [{"id": r["id"], "name": r["name"] or "", "text": r["text"]} for r in
                con.execute("SELECT id, name, text FROM example_resumes ORDER BY id")]


def add_example_resume(text: str, name: str = "") -> dict:
    text = (text or "").strip()
    if not text:
        raise ValueError("No resume text was found. Paste the text or choose a PDF or DOCX file.")
    name = (name or "").strip()[:200] or text.splitlines()[0].strip()[:80]
    with db.connect() as con:
        i = con.execute("INSERT INTO example_resumes(name, text, created) VALUES(?,?,?)",
                        (name, text, datetime.now(timezone.utc).isoformat())).lastrowid
    return {"id": i, "name": name, "text": text}


def delete_example_resume(example_id: int) -> None:
    with db.connect() as con:
        con.execute("DELETE FROM example_resumes WHERE id=?", (example_id,))


def _style_lines(text: str) -> list[str]:
    """The lines of a resume that read like bullets: marked ones first, else
    sentence-length lines. Headings, names and contact lines are skipped."""
    marked, plain = [], []
    for raw in text.splitlines():
        line = raw.strip()
        is_marked = bool(_BULLET.match(line))
        line = _BULLET.sub("", line).strip()
        if not 35 <= len(line) <= 260 or "@" in line or line.count("|") > 1:
            continue
        (marked if is_marked else plain).append(line)
    return marked or [l for l in plain if len(l.split()) >= 7]


def example_style_text() -> str:
    """A prompt block of bullets from the example resumes, spread across them,
    kept short so it fits a local model's context ('' when there are none)."""
    pools = [_style_lines(e["text"]) for e in list_example_resumes()]
    picked, total, i = [], 0, 0
    while any(i < len(p) for p in pools) and len(picked) < STYLE_MAX_LINES:
        for p in pools:
            if i < len(p) and len(picked) < STYLE_MAX_LINES and total + len(p[i]) <= STYLE_MAX_CHARS:
                picked.append(p[i])
                total += len(p[i])
        i += 1
    if not picked:
        return ""
    return ("\n\nBullets from example resumes the user admires. Match their tone, structure, "
            "length and verb choice only. They describe other people: never take a fact, "
            "number, tool, employer or result from them.\n" +
            "\n".join(f"- {l}" for l in picked))


# ---- key phrases -------------------------------------------------------------

def get_phrases() -> list[dict]:
    with db.connect() as con:
        return [{"phrase": r["phrase"], "weight": r["weight"]} for r in
                con.execute("SELECT phrase, weight FROM key_phrases ORDER BY weight DESC, id")]


def save_phrases(phrases: list[dict]) -> list[dict]:
    seen, rows = set(), []
    for p in phrases or []:
        if not isinstance(p, dict) or not isinstance(p.get("phrase"), str):
            continue
        ph = p["phrase"].strip()
        try:
            w = float(p.get("weight") or 0)
        except (TypeError, ValueError):
            w = 0
        if ph and ph.lower() not in seen and math.isfinite(w) and w > 0:
            seen.add(ph.lower())
            rows.append((ph, min(w, 10.0)))
    with db.connect() as con:
        con.execute("DELETE FROM key_phrases")
        con.executemany("INSERT INTO key_phrases(phrase, weight) VALUES(?,?)", rows)
    return get_phrases()


def extract_phrases(llm_client) -> list[dict]:
    examples = list_examples()
    if not examples:
        return save_phrases([])
    joined = "\n\n---\n\n".join(e["text"][:6000] for e in examples)
    data = llm_client.complete(PHRASE_SYSTEM, "Ideal job descriptions:\n\n" + joined,
                               PHRASE_SCHEMA)
    return save_phrases(data["phrases"])
