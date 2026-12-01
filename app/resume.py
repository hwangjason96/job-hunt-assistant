"""Master resume: reading files, LLM parsing into structure, and storage as
resume_items. Item ids are stable across edits because later milestones link
tailored bullets and edit memory back to them."""
from __future__ import annotations

import io
import json
import re

from . import db

_S = {"type": "string"}
_SL = {"type": "array", "items": _S}
RESUME_SCHEMA = {
    "type": "object",
    "properties": {
        "contact": {"type": "object", "properties": {
            "name": _S, "email": _S, "phone": _S, "location": _S, "links": _SL}},
        "experience": {"type": "array", "items": {"type": "object", "properties": {
            "employer": _S, "title": _S, "start": _S, "end": _S, "location": _S,
            "bullets": _SL}, "required": ["employer", "title", "bullets"]}},
        "education": {"type": "array", "items": {"type": "object", "properties": {
            "school": _S, "location": _S, "degree": _S, "field": _S, "start": _S, "end": _S,
            "gpa": _S, "coursework": _SL, "details": _S},
            "required": ["school"]}},
        "projects": {"type": "array", "items": {"type": "object", "properties": {
            "name": _S, "tech": _S, "context": _S, "start": _S, "end": _S, "link": _S,
            "bullets": _SL},
            "required": ["name"]}},
        "activities": _SL,
        "skills": {"type": "object", "properties": {
            "technical": _SL, "languages": _SL, "professional": _SL}},
        "certifications": {"type": "array", "items": {"type": "object", "properties": {
            "name": _S, "issuer": _S, "date": _S}, "required": ["name"]}},
    },
    "required": ["contact", "experience", "education", "skills", "certifications"],
}

PARSE_SYSTEM = (
    "You convert resume text into structured data. Copy facts exactly as written. "
    "Never add, infer, or improve anything: no new employers, titles, dates, degrees, "
    "skills, or numbers. Keep each bullet's original wording. Use an empty string or "
    "empty list for anything the text does not state. In skills, 'languages' means "
    "spoken human languages; programming languages go under 'technical'. "
    "Break lists apart so every line can be used on its own: under each school put the "
    "GPA in 'gpa' and each course as its own entry in 'coursework' (the course name only, "
    "one course per entry); put personal, class and ongoing projects in 'projects', each "
    "with its name and any description lines as bullets; put clubs, committees, student "
    "government, honor societies and volunteering in 'activities', one role per entry, "
    "naming the organization. Use a school's 'details' only for what fits none of these. "
    "For a project, 'tech' is the list of languages and tools written beside its name, "
    "copied as written, and 'context' is the course or setting it was done for (for "
    "example a course name, or 'Personal'); leave either empty when the text does not "
    "give it. A school's 'location' is its city, when stated. "
    "For a job, 'employer' is the organization worked for, never a copy of the job "
    "title; when the resume gives a department or organization on the line with the "
    "place, that is the employer and the city is the location.")

ADD_SYSTEM = (
    "The user describes, in plain language, something to add to their resume: a job with "
    "what they did there, a project, a course, a club or volunteer activity, a skill, a "
    "certification, or an education entry. Turn it into "
    "structured data. Write experience bullets in resume style, but use only facts the "
    "user stated: never add employers, titles, dates, tools, or numbers they did not "
    "mention. Leave every section they did not mention empty.")

SKILL_CATS = ("technical", "languages", "professional")
EXP_FIELDS = ("employer", "title", "start", "end", "location")
EDU_FIELDS = ("school", "degree", "field", "start", "end", "gpa", "details", "location")
PROJ_FIELDS = ("name", "start", "end", "link", "tech", "context")
CERT_FIELDS = ("name", "issuer", "date")
CONTACT_FIELDS = ("name", "email", "phone", "location")


def extract_text(filename: str, data: bytes) -> str:
    name = (filename or "").lower()
    if name.endswith(".pdf"):
        from pypdf import PdfReader
        return "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages)
    if name.endswith(".docx"):
        import docx
        d = docx.Document(io.BytesIO(data))
        parts = [p.text for p in d.paragraphs]
        for t in d.tables:
            for row in t.rows:
                parts.append(" | ".join(c.text for c in row.cells))
        return "\n".join(parts)
    return data.decode("utf-8", errors="replace")


def _s(v) -> str:
    return v.strip() if isinstance(v, str) else ""


def _texts(lst) -> list[dict]:
    out = []
    for x in lst or []:
        if isinstance(x, dict):
            t, i = _s(x.get("text")), x.get("id")
        else:
            t, i = _s(x), None
        t = re.sub(r"^[-–•*●○■▪◦·]\s+", "", t)     # a list mark copied in from the file
        if t:
            out.append({"id": i, "text": t})
    return out


def normalize(r: dict) -> dict:
    """Fill gaps so the UI and the saver can rely on one shape."""
    r = r or {}
    c = r.get("contact") or {}
    sk = r.get("skills") or {}
    return {
        "contact": {**{k: _s(c.get(k)) for k in CONTACT_FIELDS},
                    "links": [_s(x) for x in c.get("links") or [] if _s(x)]},
        "experience": [{"id": e.get("id"), **{k: _s(e.get(k)) for k in EXP_FIELDS},
                        "bullets": _texts(e.get("bullets"))}
                       for e in r.get("experience") or []],
        "education": [{"id": e.get("id"), **{k: _s(e.get(k)) for k in EDU_FIELDS},
                       "coursework": _texts(e.get("coursework"))}
                      for e in r.get("education") or []],
        "projects": [{"id": e.get("id"), **{k: _s(e.get(k)) for k in PROJ_FIELDS},
                      "bullets": _texts(e.get("bullets"))}
                     for e in r.get("projects") or [] if isinstance(e, dict)],
        "activities": _texts(r.get("activities")),
        "skills": {cat: _texts(sk.get(cat)) for cat in SKILL_CATS},
        "certifications": [{"id": e.get("id"), **{k: _s(e.get(k)) for k in CERT_FIELDS}}
                           for e in r.get("certifications") or []],
    }


def _digits(s: str) -> str:
    return re.sub(r"[,\s]", "", s)


def unsupported_numbers(text: str, source: str) -> list[str]:
    """Numbers in text that do not appear anywhere in source."""
    src = _digits(source)
    return [n for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text or "")
            if _digits(n).rstrip(".") not in src]


def parse_warnings(r: dict, source: str) -> list[str]:
    """Code-level check on the LLM's parse: flag numbers the source never had."""
    out = []

    def check(text, where):
        bad = unsupported_numbers(text, source)
        if bad:
            out.append(f"{where}: \"{text[:80]}\" contains {', '.join(bad)}, "
                       "which is not in the text you provided.")
    for e in r["experience"]:
        where = f"{e['title']} at {e['employer']}"
        for k in ("start", "end"):
            check(e[k], where)
        for b in e["bullets"]:
            check(b["text"], where)
    for e in r["education"]:
        for k in EDU_FIELDS:
            check(e[k], "Education")
        for c in e["coursework"]:
            check(c["text"], "Coursework")
    for e in r["projects"]:
        for b in e["bullets"]:
            check(b["text"], f"Project {e['name']}")
    for a in r["activities"]:
        check(a["text"], "Activities")
    for e in r["certifications"]:
        for k in CERT_FIELDS:
            check(e[k], "Certification")
    return out


_LIST_HEAD = re.compile(r"course|coursework|involvement|project|volunteer|activit|honors?$|gpa", re.I)


def tidy_details(r: dict) -> dict:
    """After courses, projects and activities have been moved to their own
    entries, a school's 'details' is often left holding only the list headings
    and bullet marks they sat under. Drop those; keep real sentences."""
    moved = [c["text"] for e in r["education"] for c in e["coursework"]]
    moved += [a["text"] for a in r["activities"]] + [p["name"] for p in r["projects"]]
    for e in r["education"]:
        text = e["details"]
        for m in sorted((m for m in moved + [e["gpa"]] if m), key=len, reverse=True):
            text = text.replace(m, "")
        keep = []
        for part in re.split(r"[\n●○■•▪◦·]+", text):
            part = part.strip(" \t-–:;,.")
            if not part or (_LIST_HEAD.search(part) and len(part.split()) <= 5):
                continue
            keep.append(part)
        e["details"] = "; ".join(keep)
    return r


def parse(llm_client, text: str, addition: bool = False) -> dict:
    system = ADD_SYSTEM if addition else PARSE_SYSTEM
    label = "What the user wants to add" if addition else "Resume text"
    data = llm_client.complete(system, f"{label}:\n\n{text}", RESUME_SCHEMA)
    r = tidy_details(normalize(data))
    return {"resume": r, "warnings": parse_warnings(r, text)}


# ---- adding a second resume to the one already saved ----------------------------

def _key(text) -> str:
    """How two entries are compared: letters and digits only, any case.
    + and # are kept so C, C++ and C# stay apart."""
    return re.sub(r"[^a-z0-9+#]+", " ", (text or "").lower()).strip()


def _same_name(a: str, b: str) -> bool:
    """The same employer, school or project, allowing one to be written out
    more fully ("Columbia University" / "Columbia University in the City of New York")."""
    a, b = _key(a), _key(b)
    return bool(a and b) and (a == b or f" {a} " in f" {b} " or f" {b} " in f" {a} ")


def _overlap(mine: list[dict], theirs: list[dict]) -> bool:
    """At least half of their lines are already among mine."""
    inc = {_key(x["text"]) for x in theirs} - {""}
    return bool(inc) and 2 * len(inc & {_key(x["text"]) for x in mine}) >= len(inc)


def merge(current: dict, incoming: dict, front: bool = False) -> tuple[dict, dict]:
    """Add to current whatever incoming has that current lacks. Nothing in
    current is reworded, removed or reordered: an entry found in both keeps
    current's wording, gains only lines it did not have, and has only its
    blank fields filled in. New items carry "_new": True so the editor can
    highlight them; nothing is saved here.

    front=True puts new roles and projects first (a newly described job is
    usually the latest one). Returns (merged resume, how many of each were added)."""
    cur, inc = normalize(current), normalize(incoming)
    added = dict.fromkeys(("roles", "bullets", "education", "courses", "projects", "activities",
                           "skills", "certifications", "contact"), 0)

    def fresh(line: dict) -> dict:
        return {"id": None, "text": line["text"], "_new": True}

    def add_lines(have: list, new: list, count: str, also: set | None = None) -> None:
        keys = {_key(x["text"]) for x in have} | (also or set())
        for x in new:
            k = _key(x["text"])
            if k and k not in keys:
                keys.add(k)
                have.append(fresh(x))
                added[count] += 1

    def fill(mine: dict, theirs: dict, fields) -> None:
        for f in fields:
            if not mine[f] and theirs[f]:
                mine[f] = theirs[f]

    def place(group: list, entry: dict) -> None:
        group.insert(0, entry) if front else group.append(entry)

    for f in CONTACT_FIELDS:
        if not cur["contact"][f] and inc["contact"][f]:
            cur["contact"][f] = inc["contact"][f]
            added["contact"] += 1
    links = {_key(x) for x in cur["contact"]["links"]}
    for link in inc["contact"]["links"]:
        if _key(link) not in links:
            links.add(_key(link))
            cur["contact"]["links"].append(link)
            added["contact"] += 1

    for e in inc["experience"]:
        if not (e["employer"] or e["title"] or e["bullets"]):
            continue
        same = next((r for r in cur["experience"]
                     if _key(r["title"]) == _key(e["title"]) and
                     (_same_name(r["employer"], e["employer"]) or
                      not _key(r["employer"]) or not _key(e["employer"]))), None)
        same = same or next((r for r in cur["experience"] if _overlap(r["bullets"], e["bullets"])), None)
        if same:
            fill(same, e, EXP_FIELDS)
            add_lines(same["bullets"], e["bullets"], "bullets")
        else:
            place(cur["experience"], {"id": None, **{k: e[k] for k in EXP_FIELDS}, "_new": True,
                                      "bullets": [fresh(b) for b in e["bullets"]]})
            added["roles"] += 1
            added["bullets"] += len(e["bullets"])

    for e in inc["education"]:
        if not (any(e[k] for k in EDU_FIELDS) or e["coursework"]):
            continue
        study = lambda x: _key(f"{x['degree']} {x['field']}")  # noqa: E731
        same = next((r for r in cur["education"] if _same_name(r["school"], e["school"]) or
                     (not (_key(r["school"]) and _key(e["school"])) and study(r) and study(r) == study(e))),
                    None)
        if same:
            fill(same, e, EDU_FIELDS)
            add_lines(same["coursework"], e["coursework"], "courses")
        else:
            cur["education"].append({"id": None, **{k: e[k] for k in EDU_FIELDS}, "_new": True,
                                     "coursework": [fresh(c) for c in e["coursework"]]})
            added["education"] += 1
            added["courses"] += len(e["coursework"])

    for e in inc["projects"]:
        if not (e["name"] or e["bullets"]):
            continue
        same = next((r for r in cur["projects"] if _same_name(r["name"], e["name"])), None)
        same = same or next((r for r in cur["projects"] if _overlap(r["bullets"], e["bullets"])), None)
        if same:
            fill(same, e, PROJ_FIELDS)
            add_lines(same["bullets"], e["bullets"], "bullets")
        else:
            place(cur["projects"], {"id": None, **{k: e[k] for k in PROJ_FIELDS}, "_new": True,
                                    "bullets": [fresh(b) for b in e["bullets"]]})
            added["projects"] += 1
            added["bullets"] += len(e["bullets"])

    add_lines(cur["activities"], inc["activities"], "activities")
    for cat in SKILL_CATS:      # a skill already listed under another heading is not added again
        everywhere = {_key(s["text"]) for c in SKILL_CATS for s in cur["skills"][c]}
        add_lines(cur["skills"][cat], inc["skills"][cat], "skills", everywhere)

    for e in inc["certifications"]:
        if not e["name"]:
            continue
        same = next((r for r in cur["certifications"] if _key(r["name"]) == _key(e["name"])), None)
        if same:
            fill(same, e, CERT_FIELDS)
        else:
            cur["certifications"].append({"id": None, **{k: e[k] for k in CERT_FIELDS}, "_new": True})
            added["certifications"] += 1
    return cur, added


# ---- storage -----------------------------------------------------------------

def load() -> dict:
    with db.connect() as con:
        rows = [dict(x) for x in con.execute(
            "SELECT * FROM resume_items ORDER BY position, id")]
    for x in rows:
        x["fields"] = json.loads(x["fields"])
        x["tags"] = json.loads(x["tags"])
    r = normalize({})
    roles, schools, projects = {}, {}, {}
    for x in rows:
        f, sec = x["fields"], x["section"]
        if sec == "contact":
            if f.get("kind") == "link":
                r["contact"]["links"].append(x["text"])
            elif f.get("kind") in CONTACT_FIELDS:
                r["contact"][f["kind"]] = x["text"]
        elif sec == "experience" and x["parent_id"] is None:
            roles[x["id"]] = {"id": x["id"], **{k: f.get(k, "") for k in EXP_FIELDS},
                              "bullets": []}
            r["experience"].append(roles[x["id"]])
        elif sec == "education":
            schools[x["id"]] = {"id": x["id"], **{k: f.get(k, "") for k in EDU_FIELDS},
                                "coursework": []}
            r["education"].append(schools[x["id"]])
        elif sec == "project" and x["parent_id"] is None:
            projects[x["id"]] = {"id": x["id"], **{k: f.get(k, "") for k in PROJ_FIELDS},
                                 "bullets": []}
            r["projects"].append(projects[x["id"]])
        elif sec == "activity":
            r["activities"].append({"id": x["id"], "text": x["text"]})
        elif sec == "certification":
            r["certifications"].append({"id": x["id"], **{k: f.get(k, "") for k in CERT_FIELDS}})
        elif sec == "skill":
            cat = x["tags"][0] if x["tags"] and x["tags"][0] in SKILL_CATS else "technical"
            r["skills"][cat].append({"id": x["id"], "text": x["text"]})
    for x in rows:
        line = {"id": x["id"], "text": x["text"]}
        if x["section"] == "experience" and x["parent_id"] in roles:
            roles[x["parent_id"]]["bullets"].append(line)
        elif x["section"] == "project" and x["parent_id"] in projects:
            projects[x["parent_id"]]["bullets"].append(line)
        elif x["section"] == "coursework" and x["parent_id"] in schools:
            schools[x["parent_id"]]["coursework"].append(line)
    return r


def has_resume() -> bool:
    with db.connect() as con:
        return con.execute("SELECT 1 FROM resume_items LIMIT 1").fetchone() is not None


def save(resume: dict) -> dict:
    """Replace the stored resume with this one. Items that carry an id keep it;
    items without one are created; stored items that are missing are deleted."""
    r = normalize(resume)
    with db.connect() as con:
        con.execute("DELETE FROM resume_items WHERE section='contact'")
        existing = {x["id"] for x in con.execute("SELECT id FROM resume_items")}
        kept: set[int] = set()
        pos = [0]

        def put(item_id, section, parent, text, fields=None, tags=None):
            pos[0] += 1
            vals = (section, parent, text, json.dumps(fields or {}), json.dumps(tags or []), pos[0])
            if item_id in existing and item_id not in kept:
                con.execute("UPDATE resume_items SET section=?, parent_id=?, text=?, fields=?, "
                            "tags=?, position=? WHERE id=?", (*vals, item_id))
            else:
                item_id = con.execute(
                    "INSERT INTO resume_items(section, parent_id, text, fields, tags, position) "
                    "VALUES(?,?,?,?,?,?)", vals).lastrowid
            kept.add(item_id)
            return item_id

        for k in CONTACT_FIELDS:
            if r["contact"][k]:
                put(None, "contact", None, r["contact"][k], {"kind": k})
        for link in r["contact"]["links"]:
            put(None, "contact", None, link, {"kind": "link"})
        for e in r["experience"]:
            if not (e["employer"] or e["title"] or e["bullets"]):
                continue
            rid = put(e["id"], "experience", None, f"{e['title']}, {e['employer']}".strip(", "),
                      {k: e[k] for k in EXP_FIELDS})
            for b in e["bullets"]:
                put(b["id"], "experience", rid, b["text"])
        for e in r["education"]:
            if any(e[k] for k in EDU_FIELDS) or e["coursework"]:
                sid = put(e["id"], "education", None,
                          ", ".join(x for x in (e["degree"], e["field"], e["school"]) if x),
                          {k: e[k] for k in EDU_FIELDS})
                for c in e["coursework"]:
                    put(c["id"], "coursework", sid, c["text"])
        for e in r["projects"]:
            if e["name"] or e["bullets"]:
                pid = put(e["id"], "project", None, e["name"], {k: e[k] for k in PROJ_FIELDS})
                for b in e["bullets"]:
                    put(b["id"], "project", pid, b["text"])
        for a in r["activities"]:
            put(a["id"], "activity", None, a["text"])
        for cat in SKILL_CATS:
            for s in r["skills"][cat]:
                put(s["id"], "skill", None, s["text"], tags=[cat])
        for e in r["certifications"]:
            if e["name"]:
                put(e["id"], "certification", None, e["name"], {k: e[k] for k in CERT_FIELDS})
        gone = existing - kept
        if gone:
            con.executemany("DELETE FROM resume_items WHERE id=?", [(i,) for i in gone])
    return load()
