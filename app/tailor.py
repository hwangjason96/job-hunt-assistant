"""Applying to an opening (SPEC section 8).

Below 30% of the day's top score the closest saved resume is reused (8.1).
At or above it the Resume Massager runs (8.2, steps 1-3 and 6):

  1. allocate   the LLM rates each master-resume item for this job
  2. draft      choose items to fit one page, order by relevance, reword bullets
  3. validate   in code: a reworded bullet that has no source item is dropped,
                and one that adds a number, employer, tool or credential its
                source item does not contain goes back to the original wording
  6. output     PDF + JSON saved to the resume library, linked to the job

Steps 4 and 5 (the interactive editor and edit memory) are in editor.py and
memory.py. Wording the user chose in the editor comes back here: reword() shows
it to the LLM as preferred wording for the same line.

Every line of a tailored resume carries the id of the master-resume item it
came from. Nothing is written by the LLM except reworded bullets, and those
only survive the checks in check_bullet()."""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone

import numpy as np

from . import config, db, embeddings, llm, memory, render, resume, specs

ALLOC_SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {
        "type": "object",
        "properties": {"id": {"type": "integer"}, "relevance": {"type": "number"},
                       "reason": {"type": "string"}},
        "required": ["id", "relevance"]}}},
    "required": ["items"],
}
ALLOC_SYSTEM = (
    "You match a person's master resume to one job posting. You are given the posting and "
    "a numbered list of resume items. For every item that matters for this job, return its "
    "id, a relevance from 0 (irrelevant) to 10 (exactly what the posting asks for), and a "
    "one-line reason. Use only ids from the list. Leave out items that do not matter.")

REWORD_SCHEMA = {
    "type": "object",
    "properties": {"bullets": {"type": "array", "items": {
        "type": "object",
        "properties": {"source_id": {"type": "integer"}, "text": {"type": "string"}},
        "required": ["source_id", "text"]}}},
    "required": ["bullets"],
}
REWORD_SYSTEM = (
    "You reword resume bullets so they speak the language of one job posting. For each "
    "bullet return its source_id and the new text. Strict rules: use only facts stated in "
    "that same bullet. Never add a number, employer, tool, technology, product, credential "
    "or result that the bullet does not already contain, even if the posting asks for it. "
    "Keep every number exactly as written. Keep each bullet to one sentence of about the "
    "same length, starting with a strong verb. If a bullet is already well worded for this "
    "job, return it unchanged. Some bullets come with wording the user chose for that same "
    "bullet on an earlier resume. Prefer it: return that wording as written unless this "
    "posting clearly calls for a different emphasis, and it counts as part of that bullet's "
    "facts. You may also be shown recent edits the user made; follow the style they show. "
    "You may be shown bullets from example resumes: copy their style, never their facts.")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---- validation in code (8.2 step 3) -------------------------------------------

_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9+#.&'’/-]*")
_NUM = re.compile(r"(?<![A-Za-z0-9.])\d[\d,]*(?:\.\d+)?")
_STOP = {"the", "a", "an", "and", "or", "of", "to", "in", "for", "with", "on", "at", "by",
         "as", "is", "are", "be", "we", "you", "our", "your", "this", "that", "it", "i"}


def _numbers(text: str) -> set[str]:
    return {m.replace(",", "").rstrip(".") for m in _NUM.findall(text or "")}


def _words(text: str) -> list[tuple[str, bool]]:
    """(word, starts_a_sentence) for each word. Sentences also start after a
    line break, a colon, or a list marker."""
    out, start, pos = [], True, 0
    for m in _WORD.finditer(text or ""):
        gap = text[pos:m.start()]
        if re.search(r"[.!?:;\n•*|]", gap) or (pos and gap.strip() in ("-", "–", "—")):
            start = True
        raw = m.group().rstrip(".,'’/&-")
        raw = re.sub(r"['’]s$", "", raw)
        ended = m.group() != raw and m.group()[len(raw):].startswith(".")
        if raw:
            out.append((raw, start))
        start = ended
        pos = m.end()
    return out


def _forms(word: str) -> set[str]:
    """A word and its plural/singular twin, lower-cased."""
    k = word.lower()
    out = {k, k + "s"}
    if k.endswith("s") and len(k) > 3:
        out.add(k[:-1])
    return out


def _word_set(text: str) -> set[str]:
    out: set[str] = set()
    for w, _ in _words(text):
        out |= _forms(w)
        for part in re.split(r"[/-]", w):
            if part:
                out |= _forms(part)
    return out


def _is_name(word: str, starts_sentence: bool) -> bool:
    """Does this word look like the name of a tool, company or credential?
    True for AWS, PyTorch, C++, S3, and for a capitalized word in mid-sentence."""
    if word.isdigit() or re.fullmatch(r"[\d.,]+", word):
        return False            # plain numbers are checked separately
    if re.search(r"[\d+#]", word):
        return True
    if any(ch.isupper() for ch in word[1:]):
        return True
    return word[0].isupper() and not starts_sentence


def _in(word: str, have: set[str]) -> bool:
    if _forms(word) & have:
        return True
    parts = [p for p in re.split(r"[/-]", word) if p]
    return len(parts) > 1 and all(_forms(p) & have for p in parts)


def _has_phrase(phrase: str, text_lower: str) -> bool:
    return re.search(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9+#])", text_lower) is not None


def posting_names(description: str) -> set[str]:
    """Names the posting uses (tools, products, credentials): words it always
    writes with a capital or a digit. These are what a rewrite is most likely
    to borrow, so check_bullet looks for them in any letter case."""
    words = _words(description or "")
    lower = {w for w, _ in words if w == w.lower()}
    return {w.lower() for w, start in words
            if _is_name(w, start) and len(w) > 1 and w.lower() not in lower
            and w.lower() not in _STOP}


def resume_names(r: dict) -> list[str]:
    """Employers, tools, languages, schools, degrees and certifications in the
    master resume. One of these may appear in a bullet only if that bullet's
    own source item has it."""
    names = [e["employer"] for e in r["experience"]]
    names += [s["text"] for cat in ("technical", "languages") for s in r["skills"][cat]]
    names += [x for e in r["education"] for x in (e["school"], e["degree"])]
    names += [x for e in r["certifications"] for x in (e["name"], e["issuer"])]
    return sorted({n.lower().strip() for n in names if n and len(n.strip()) > 1})


def check_bullet(text: str, source: str, context: str = "",
                 known_names: list[str] | None = None,
                 posting: set[str] | None = None) -> list[str]:
    """Reasons to reject a reworded bullet; an empty list means it may be used.

    source is the master-resume bullet it was made from. context is the role
    that bullet belongs to (title and employer), which the bullet may name."""
    problems: list[str] = []
    extra = sorted(_numbers(text) - _numbers(source))
    if extra:
        problems.append("adds the number " + ", ".join(extra))
    have = _word_set(source + " \n " + context)
    src_lower = (source + " \n " + context).lower()
    out_lower = text.lower()
    added: list[str] = []
    for word, start in _words(text):
        named = _is_name(word, start) or (posting and word.lower() in posting)
        if named and not _in(word, have) and word not in added:
            added.append(word)
    for name in known_names or []:
        if _has_phrase(name, out_lower) and not _has_phrase(name, src_lower):
            if not any(a.lower() in name for a in added):
                added.append(name)
    if added:
        problems.append("adds " + ", ".join(f"“{a}”" for a in added))
    return problems


# ---- step 1: allocate ------------------------------------------------------------

def flatten(r: dict) -> list[dict]:
    """Every master-resume item the LLM may pick, with its id."""
    out = []
    for e in r["experience"]:
        role = ", ".join(x for x in (e["title"], e["employer"]) if x)
        for b in e["bullets"]:
            out.append({"id": b["id"], "kind": "bullet", "text": b["text"], "role": role})
    for e in r["projects"]:
        out.append({"id": e["id"], "kind": "project", "text": e["name"]})
        for b in e["bullets"]:
            out.append({"id": b["id"], "kind": "project bullet", "text": b["text"],
                        "role": e["name"]})
    for cat in resume.SKILL_CATS:
        for s in r["skills"][cat]:
            out.append({"id": s["id"], "kind": f"{cat} skill", "text": s["text"]})
    for e in r["education"]:
        text = ", ".join(x for x in (e["degree"], e["field"], e["school"], e["details"]) if x)
        out.append({"id": e["id"], "kind": "education", "text": text})
        for c in e["coursework"]:
            out.append({"id": c["id"], "kind": "course", "text": c["text"]})
    for a in r["activities"]:
        out.append({"id": a["id"], "kind": "activity", "text": a["text"]})
    for e in r["certifications"]:
        out.append({"id": e["id"], "kind": "certification",
                    "text": ", ".join(x for x in (e["name"], e["issuer"]) if x)})
    return [x for x in out if x["id"] is not None]


def _posting(job: dict, cfg: dict) -> str:
    head = " at ".join(x for x in (job.get("title"), job.get("company")) if x)
    return f"{head}\n\n{(job.get('description') or '')[:cfg['prompt']['description_chars']]}"


def allocate(client, job: dict, items: list[dict], cfg: dict) -> dict[int, dict]:
    """{item id: {relevance 0-10, reason}} from the LLM. Unknown ids are dropped."""
    lines = [f"[{x['id']}] ({x['kind']}{'; ' + x['role'] if x.get('role') else ''}) {x['text']}"
             for x in items]
    data = client.complete(ALLOC_SYSTEM, "Job posting:\n" + _posting(job, cfg) +
                           "\n\nResume items:\n" + "\n".join(lines), ALLOC_SCHEMA)
    valid = {x["id"] for x in items}
    out = {}
    for it in data.get("items") or []:
        if it.get("id") in valid and it["id"] not in out:
            rel = it.get("relevance")
            rel = float(rel) if isinstance(rel, (int, float)) and rel == rel else 0.0
            out[it["id"]] = {"relevance": max(0.0, min(10.0, rel)),
                             "reason": str(it.get("reason") or "").strip()[:200]}
    if not out:
        raise llm.LLMError("The model did not mark any resume item as relevant.")
    return out


def similarity_allocation(job: dict, items: list[dict], cfg: dict) -> dict[int, dict]:
    """Stand-in for allocate() when no LLM is reachable: rate each item by how
    close its wording is to the posting (local embeddings, spread over 0-10)."""
    if not items:
        return {}
    jv = embeddings.embed_long(_posting(job, cfg))
    sims = embeddings.get().embed([x["text"] for x in items]) @ jv
    lo, hi = float(sims.min()), float(sims.max())
    span = (hi - lo) or 1.0
    return {x["id"]: {"relevance": round(10 * (float(s) - lo) / span, 1),
                      "reason": "similar wording to the posting"}
            for x, s in zip(items, sims)}


# ---- step 2: draft ---------------------------------------------------------------

def is_new_grad() -> bool:
    """Little or no experience in the target field: lead with education and projects."""
    try:
        from . import qualify
        return qualify.profile()["years"] < config.tailoring()["layout"]["new_grad_max_years"]
    except Exception:  # noqa: BLE001 - layout only; never a reason to fail
        return False


def master_content(r: dict) -> dict:
    """The master resume as is: every line, original wording and order."""
    return build(r, None, None, config.tailoring(), new_grad=is_new_grad())


def _show_best(lines: list[dict], at_least: int) -> None:
    """Bring back the most relevant hidden lines until at_least are showing."""
    for x in sorted(lines, key=lambda x: -x["relevance"]):
        if sum(not y["hidden"] for y in lines) >= at_least:
            break
        x["hidden"] = False


def build(r: dict, alloc: dict[int, dict] | None, job: dict | None, cfg: dict,
          new_grad: bool = False) -> dict:
    """Choose and order lines. With alloc=None nothing is hidden or reordered."""
    rc = cfg["relevance"]
    picking = alloc is not None
    rel = (lambda i: (alloc.get(i) or {}).get("relevance", 0.0)) if picking else (lambda i: 0.0)
    why = (lambda i: (alloc.get(i) or {}).get("reason", "")) if picking else (lambda i: "")

    def bullets_of(group: dict) -> list[dict]:
        out = [{"source_id": b["id"], "text": b["text"], "original": b["text"],
                "relevance": rel(b["id"]), "reason": why(b["id"]), "flags": [],
                "hidden": False} for b in group["bullets"]]
        if picking:
            out.sort(key=lambda b: -b["relevance"])
            for n, b in enumerate(out):
                b["hidden"] = b["relevance"] < rc["min"] or n >= rc["max_bullets_per_role"]
        return out

    def short(items: list[dict]) -> list[dict]:
        """One-line items (skills, courses, activities), most relevant first."""
        out = [{"source_id": x["id"], "text": x["text"], "relevance": rel(x["id"]),
                "hidden": picking and rel(x["id"]) < rc["min"]} for x in items]
        if picking:
            out.sort(key=lambda x: -x["relevance"])
        return out

    experience = [{"source_id": e["id"], **{k: e[k] for k in resume.EXP_FIELDS},
                   "hidden": False, "bullets": bullets_of(e)} for e in r["experience"]]
    projects = [{"source_id": e["id"], **{k: e[k] for k in resume.PROJ_FIELDS},
                 "relevance": rel(e["id"]), "hidden": False, "bullets": bullets_of(e)}
                for e in r["projects"]]
    skills = {cat: short(r["skills"][cat]) for cat in resume.SKILL_CATS}
    education = [{"source_id": e["id"], **{k: e[k] for k in resume.EDU_FIELDS},
                  "relevance": rel(e["id"]), "hidden": False,
                  "coursework": short(e["coursework"])} for e in r["education"]]
    activities = short(r["activities"])
    certs = [{"source_id": e["id"], **{k: e[k] for k in resume.CERT_FIELDS},
              "relevance": rel(e["id"]), "hidden": False} for e in r["certifications"]]

    layout = cfg["layout"]
    order = list(layout["new_grad_order"] if new_grad else layout["order"])
    order += [s for s in render.SECTIONS if s not in order]
    if picking:
        # Too little chosen: bring back the next best lines.
        all_b = [b for g in experience + projects for b in g["bullets"]]
        _show_best(all_b, rc["min_bullets"])
        for g in experience + projects:   # a role with nothing under it reads as a gap
            if g["bullets"] and all(b["hidden"] for b in g["bullets"]):
                g["bullets"][0]["hidden"] = False
        all_s = [s for cat in skills.values() for s in cat]
        _show_best(all_s, rc["min_skills"])
        courses = [c for e in education for c in e["coursework"]]
        _show_best(courses, rc["min_courses"])
        for e in education:
            for n, c in enumerate([c for c in e["coursework"] if not c["hidden"]]):
                c["hidden"] = n >= rc["max_courses_per_school"]
        _show_best(activities, rc["min_activities"])
        projects.sort(key=lambda p: -max([p["relevance"]] + [b["relevance"] for b in p["bullets"]]))

        if not new_grad:
            def weight(section: str) -> float:
                lines = {"experience": [b for g in experience for b in g["bullets"]],
                         "projects": projects + [b for g in projects for b in g["bullets"]],
                         "skills": all_s, "education": education, "activities": activities,
                         "certifications": certs}[section]
                top = sorted((x["relevance"] for x in lines if not x.get("hidden")),
                             reverse=True)[:3]
                return sum(top) / len(top) if top else -1.0
            order.sort(key=lambda s: -weight(s))    # stable: ties keep the usual order

    return {
        "kind": "tailored" if picking else "master",
        "job": ({k: job.get(k) for k in ("id", "title", "company", "url")} if job else None),
        "contact": r["contact"], "section_order": order, "experience": experience,
        "projects": projects, "skills": skills, "education": education,
        "activities": activities, "certifications": certs, "notes": [],
    }


def _groups(content: dict) -> list[dict]:
    """Roles and projects: the things that carry bullets."""
    return [g for g in content["experience"] + content.get("projects", []) if not g["hidden"]]


def _label(group: dict) -> str:
    return ", ".join(x for x in (group.get("title"), group.get("employer"), group.get("name")) if x)


def _visible_bullets(content: dict):
    for g in _groups(content):
        for b in g["bullets"]:
            if not b["hidden"]:
                yield g, b


def _all_bullets(content: dict) -> list[dict]:
    return [b for g in content.get("experience", []) + content.get("projects", [])
            for b in g["bullets"]]


def memory_settings(cfg: dict) -> dict:
    return {"per_item": 2, "recent": 5, "alternatives": 3, **(cfg.get("memory") or {})}


def recent_edits_text(recent: list[dict]) -> str:
    """The user's latest edits, as a block for a prompt ('' when there are none)."""
    if not recent:
        return ""
    return ("\n\nRecent edits the user made on other resumes (the style they like):\n" +
            "\n".join(f'- the app wrote: "{e["before"]}"\n  the user changed it to: "{e["after"]}"'
                      for e in recent))


def reword(client, job: dict, content: dict, cfg: dict, mem: dict | None = None,
           recent: list[dict] | None = None) -> list[dict]:
    """mem is {source id: the user's past wordings of that bullet}; recent is
    their latest edits overall. Both come from edit memory (8.2 step 5)."""
    # Bullets that are only there to fill the page keep their own wording:
    # there is nothing in the posting to steer them toward.
    mem = mem or {}
    lines = []
    for g, b in _visible_bullets(content):
        if b["relevance"] < cfg["relevance"]["min"]:
            continue
        lines.append(f"[{b['source_id']}] ({_label(g)}) {b['original']}")
        for past in mem.get(b["source_id"], []):
            lines.append(f'    Wording the user chose for this bullet before: "{past["text"]}"')
    if not lines:
        return []
    data = client.complete(REWORD_SYSTEM, "Job posting:\n" + _posting(job, cfg) +
                           "\n\nBullets to reword:\n" + "\n".join(lines) +
                           recent_edits_text(recent or []) + specs.example_style_text(),
                           REWORD_SCHEMA)
    return [b for b in data.get("bullets") or [] if isinstance(b, dict)]


def allowed_source(original: str, past: list[dict] | None) -> str:
    """What a line may draw its facts from: the master-resume item, plus
    anything the user themselves wrote for that same item on an earlier resume."""
    return "\n".join([original] + [p["text"] for p in past or []])


def apply_rewrites(content: dict, rewrites: list[dict], master: dict, job: dict,
                   mem: dict | None = None) -> dict:
    """Step 3. Put each rewrite on its source bullet if it passes check_bullet.
    Returns counts: used, reverted (flagged, original wording kept), and
    rejected (no source id, or an id that is not a bullet on this resume).
    A bullet that comes back in wording the user chose before is marked
    'remembered'."""
    mem = mem or {}
    names, posting = resume_names(master), posting_names(job.get("description") or "")
    targets = {b["source_id"]: (g, b) for g, b in _visible_bullets(content)}
    stats = {"used": 0, "reverted": 0, "rejected": 0}
    seen: set[int] = set()
    for rw in rewrites:
        sid = rw.get("source_id")
        if isinstance(sid, bool) or not isinstance(sid, int) or sid not in targets or sid in seen:
            stats["rejected"] += 1      # no traceable source: never printed
            continue
        seen.add(sid)
        g, b = targets[sid]
        text = re.sub(r"\s+", " ", str(rw.get("text") or "")).strip().lstrip("-•* ").strip()
        if not text or text == b["original"]:
            continue
        b["llm_text"] = text
        past = mem.get(sid) or []
        b["flags"] = check_bullet(text, allowed_source(b["original"], past),
                                  _label(g).replace(",", " "), names, posting)
        if b["flags"]:
            stats["reverted"] += 1      # text stays as the original wording
        else:
            b["text"] = text
            stats["used"] += 1
            if any(memory.key(p["text"]) == memory.key(text) for p in past):
                b["remembered"] = True
    return stats


def fit(content: dict, pages_fn, cfg: dict) -> bool:
    """Hide the least relevant lines until the resume fits the page limit.
    Hidden lines stay in the JSON so they can be restored later."""
    limit, rc = cfg["page"]["max_pages"], cfg["relevance"]
    lowest = lambda xs: min(reversed(xs), key=lambda x: x["relevance"])  # noqa: E731
    for _ in range(300):
        if pages_fn(content) <= limit:
            return True
        groups = _groups(content)
        roles = [e for e in content["experience"] if not e["hidden"]]
        spare = [b for g in groups for b in g["bullets"]
                 if not b["hidden"] and sum(not x["hidden"] for x in g["bullets"]) > 1]
        acts = [a for a in content.get("activities", []) if not a["hidden"]]
        courses = [c for e in content["education"] for c in e.get("coursework", [])
                   if not c["hidden"]]
        skills = [s for cat in content["skills"].values() for s in cat if not s["hidden"]]
        if spare:
            victim = lowest(spare)
        elif len(acts) > rc["min_activities"]:
            victim = lowest(acts)
        elif len(courses) > rc["min_courses"]:
            victim = lowest(courses)
        elif len(skills) > rc["min_skills"]:
            victim = lowest(skills)
        elif len(roles) > 1:
            victim = min(reversed(roles), key=lambda e: max(
                (b["relevance"] for b in e["bullets"]), default=0))
        else:
            return False
        victim["hidden"] = True
    return False


def tailor(job: dict, master: dict, client, pages_fn=None, progress=lambda msg: None) -> dict:
    """Steps 1-3 for one job. client=None (or an LLM that fails) still gives a
    resume: lines are chosen by wording similarity and keep their original text."""
    cfg = config.tailoring()
    pages_fn = pages_fn or render.page_count
    items = flatten(master)
    notes = []
    alloc = None
    if client is not None:
        progress("Step 1 of 3: the LLM is picking the resume lines that matter for this job…")
        try:
            alloc = allocate(client, job, items, cfg)
        except llm.LLMError as e:
            notes.append(f"The LLM could not be used ({e}) so lines were chosen by how "
                         "closely their wording matches the posting, and none were reworded.")
            client = None
    else:
        notes.append("No LLM is available, so lines were chosen by how closely their wording "
                     "matches the posting, and none were reworded.")
    if alloc is None:
        alloc = similarity_allocation(job, items, cfg)
    content = build(master, alloc, job, cfg, new_grad=is_new_grad())

    if client is not None:
        progress("Step 2 of 3: the LLM is rewording the chosen bullets toward the posting…")
        ms = memory_settings(cfg)
        mem = memory.for_items([b["source_id"] for _, b in _visible_bullets(content)],
                               ms["per_item"])
        try:
            stats = apply_rewrites(content, reword(client, job, content, cfg, mem,
                                                   memory.recent(ms["recent"])), master, job, mem)
            content["rewrites"] = stats
            n = sum(1 for b in _all_bullets(content) if b.get("remembered"))
            if n:
                notes.append(f"{n} bullet{'s use' if n > 1 else ' uses'} wording you chose on "
                             "an earlier resume.")
            if stats["reverted"]:
                n = stats["reverted"]
                notes.append(f"{n} reworded bullet{'s' if n > 1 else ''} added something that is "
                             "not in your master resume, so the original wording was kept.")
            if stats["rejected"]:
                n = stats["rejected"]
                notes.append(f"{n} line{'s' if n > 1 else ''} from the LLM could not be traced "
                             "to a resume item and was left out.")
        except llm.LLMError as e:
            notes.append(f"Rewording failed ({e}), so every bullet keeps its original wording.")

    progress("Step 3 of 3: fitting the resume onto one page…")
    if not fit(content, pages_fn, cfg):
        notes.append("The resume could not be trimmed to one page.")
    content["notes"] = notes
    return content


# ---- the 30% rule and the resume library ----------------------------------------

def day_top(job: dict) -> int:
    """Highest total among the day's openings: everything still waiting for a
    choice plus everything first seen today, this job included."""
    midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    with db.connect() as con:
        row = con.execute("SELECT MAX(total) m FROM jobs WHERE status='new' OR first_seen >= ?",
                          (midnight.astimezone(timezone.utc).isoformat(),)).fetchone()
    return max(row["m"] or 0, job.get("total") or 0)


def decide(job: dict) -> tuple[str, float, int]:
    """('tailor' | 'reuse', this job's share of the day's top score, that top score)."""
    top = day_top(job)
    share = (job.get("total") or 0) / top if top else 1.0
    threshold = config.scoring()["apply"]["massage_threshold"]
    return ("tailor" if share >= threshold else "reuse"), share, top


def _job_vector(row) -> np.ndarray:
    v = embeddings.from_blob(row["embedding"])
    if v is None:
        v = embeddings.embed_long(" ".join(x for x in (row["title"], row["company"]) if x))
    return v


def closest_saved(job_id: int, vec: np.ndarray) -> int | None:
    """The saved tailored resume whose target job is most like this one."""
    with db.connect() as con:
        rows = con.execute("SELECT id, job_embedding FROM tailored_resumes WHERE kind='tailored' "
                           "AND job_embedding IS NOT NULL AND (job_id IS NULL OR job_id != ?)",
                           (job_id,)).fetchall()
    best, best_sim = None, -2.0
    for r in rows:
        other = embeddings.from_blob(r["job_embedding"])
        if other.shape != vec.shape:
            continue
        sim = float(other @ vec)
        if sim > best_sim:
            best, best_sim = r["id"], sim
    return best


def _slug(*parts: str) -> str:
    s = "_".join(re.sub(r"[^A-Za-z0-9]+", "-", p or "").strip("-")[:40] for p in parts if p)
    return re.sub(r"_+", "_", s).strip("_") or "resume"


def _store(content: dict, job_row, kind: str) -> int:
    """Save JSON + PDF to the library. A job has one tailored resume (a new one
    replaces it); there is one 'master' entry, refreshed each time it is used."""
    name = content["contact"].get("name") or ""
    with db.connect() as con:
        if kind == "master":
            old = con.execute("SELECT id FROM tailored_resumes WHERE kind='master'").fetchone()
        else:
            old = con.execute("SELECT id FROM tailored_resumes WHERE kind='tailored' AND job_id=?",
                              (job_row["id"],)).fetchone()
        vec = None if kind == "master" else embeddings.to_blob(_job_vector(job_row))
        job_id = None if kind == "master" else job_row["id"]
        if old:
            rid = old["id"]
            # Edits made on the resume being replaced stay as preferred wording.
            con.execute("UPDATE edit_memory SET resume_id=NULL WHERE resume_id=?", (rid,))
            con.execute("UPDATE tailored_resumes SET content=?, job_embedding=?, created=? WHERE id=?",
                        (json.dumps(content), vec, _now(), rid))
        else:
            rid = con.execute("INSERT INTO tailored_resumes(job_id, content, job_embedding, created, kind) "
                              "VALUES(?,?,?,?,?)", (job_id, json.dumps(content), vec, _now(), kind)).lastrowid
    fname = (_slug(name, "master") if kind == "master"
             else _slug(name, job_row["company"], job_row["title"])) + f"_{rid}.pdf"
    path = config.resumes_dir() / fname
    pages = render.write_pdf(content, path)
    with db.connect() as con:
        con.execute("UPDATE tailored_resumes SET pdf_path=?, pages=? WHERE id=?",
                    (str(path), pages, rid))
    return rid


def pdf_path(resume_id: int):
    """The PDF for a library entry, drawn again from its JSON if the file is gone."""
    with db.connect() as con:
        row = con.execute("SELECT content, pdf_path FROM tailored_resumes WHERE id=?",
                          (resume_id,)).fetchone()
    if not row:
        return None
    from pathlib import Path
    path = Path(row["pdf_path"]) if row["pdf_path"] else None
    if path is None or not path.exists():
        path = config.resumes_dir() / f"resume_{resume_id}.pdf"
        render.write_pdf(json.loads(row["content"]), path)
        with db.connect() as con:
            con.execute("UPDATE tailored_resumes SET pdf_path=? WHERE id=?", (str(path), resume_id))
    return path


def _info(row) -> dict:
    c = json.loads(row["content"])
    lines = _all_bullets(c)
    return {
        "id": row["id"], "kind": row["kind"], "created": row["created"], "pages": row["pages"],
        "job_id": row["job_id"], "job_title": row["job_title"], "company": row["company"],
        "job_url": row["job_url"], "pdf_url": f"/api/resumes/{row['id']}/pdf",
        "notes": c.get("notes") or [],
        "reworded": sum(1 for b in lines if not b["hidden"] and b["text"] != b["original"]),
        "edited": sum(1 for b in lines + (c.get("activities") or []) if b.get("edited")),
        "editable": row["kind"] == "tailored",
        "kept_original": [{"original": b["original"], "rewrite": b.get("llm_text"),
                           "problems": b["flags"]} for b in lines if b.get("flags")],
        "used_by": row["used_by"],
    }


_INFO_SQL = ("SELECT t.*, j.title job_title, j.company company, j.url job_url, "
             "(SELECT COUNT(*) FROM jobs u WHERE u.resume_id = t.id AND u.id IS NOT t.job_id) used_by "
             "FROM tailored_resumes t LEFT JOIN jobs j ON j.id = t.job_id ")


def get(resume_id: int) -> dict | None:
    with db.connect() as con:
        row = con.execute(_INFO_SQL + "WHERE t.id=?", (resume_id,)).fetchone()
    return _info(row) if row else None


def content(resume_id: int) -> dict | None:
    with db.connect() as con:
        row = con.execute("SELECT content FROM tailored_resumes WHERE id=?", (resume_id,)).fetchone()
    return json.loads(row["content"]) if row else None


def library() -> list[dict]:
    with db.connect() as con:
        rows = con.execute(_INFO_SQL + "ORDER BY t.created DESC, t.id DESC").fetchall()
    return [_info(r) for r in rows]


# ---- running an application -------------------------------------------------------

RUNS: dict[int, dict] = {}      # job id -> {running, message, error}
_one_at_a_time = threading.Lock()


def _llm_or_none():
    try:
        return llm.current()
    except llm.LLMError:
        return None


def jobs_is_snippet(row) -> bool:
    from . import jobs      # jobs imports nothing from here, but keep start-up order simple
    return jobs.is_snippet(row)


def run(job_id: int, force_tailor: bool = False) -> dict:
    """Produce the resume for this job (SPEC section 8) and record it on the job."""
    state = RUNS.setdefault(job_id, {})
    progress = lambda msg: state.update(message=msg)  # noqa: E731
    with db.connect() as con:
        job = con.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if job is None:
        raise LookupError("Job not found")
    if jobs_is_snippet(job):
        # Only the opening of the posting is saved: read the rest first, so the
        # resume is tailored to the requirements and not just the introduction.
        progress("Reading the full posting…")
        from . import discovery
        try:
            discovery.fetch_full(job_id)
            with db.connect() as con:
                job = con.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        except (ValueError, LookupError):
            pass        # the page could not be read: tailor with what is saved
    mode, share, top = decide(dict(job))
    pct = f"{round(share * 100)}%"
    limit = f"{round(config.scoring()['apply']['massage_threshold'] * 100)}%"
    master = resume.load()

    if mode == "tailor" or force_tailor:
        why = (f"You asked for a new tailored resume (this job scores {pct} of today's top score)."
               if mode != "tailor" else
               f"Strong match: {job['total']} is {pct} of today's top score ({top}), at or above "
               f"the {limit} line, so a new resume was tailored for it.")
        made = tailor({k: job[k] for k in ("id", "title", "company", "url", "description")},
                      master, _llm_or_none(), progress=progress)
        progress("Writing the PDF…")
        rid, used = _store(made, job, "tailored"), "tailored"
    else:
        weak = (f"Weak match: {job['total']} is {pct} of today's top score ({top}), below the "
                f"{limit} line, so ")
        progress("Looking for the closest resume you already have…")
        rid = closest_saved(job_id, _job_vector(job))
        if rid is not None:
            info = get(rid)
            target = " at ".join(x for x in (info["job_title"], info["company"]) if x)
            why, used = weak + f"the resume tailored for {target or 'a similar job'} was reused.", "reused"
        else:
            progress("Writing the PDF…")
            rid, used = _store(master_content(master), job, "master"), "master"
            why = weak + "your master resume is used as it is (no tailored resume is saved yet)."

    with db.connect() as con:
        con.execute("UPDATE jobs SET resume_id=?, resume_mode=?, resume_note=? WHERE id=?",
                    (rid, used, why, job_id))
    return {"resume_id": rid, "mode": used, "note": why}


def start(job_id: int, force_tailor: bool = False, background: bool = True) -> bool:
    """Begin run() for this job unless it is already going."""
    state = RUNS.setdefault(job_id, {})
    if state.get("running"):
        return False
    state.update(running=True, error=None, message="Waiting for another resume to finish…"
                 if _one_at_a_time.locked() else "Getting ready…")

    def work():
        with _one_at_a_time:
            try:
                run(job_id, force_tailor)
            except Exception as e:  # noqa: BLE001 - shown to the user
                state["error"] = str(e) or e.__class__.__name__
            finally:
                state.update(running=False, message="")
    if background:
        threading.Thread(target=work, daemon=True).start()
    else:
        work()
    return True


def status(job_id: int) -> dict:
    """What the job page shows under Apply: progress, a problem, or the result."""
    state = RUNS.get(job_id) or {}
    with db.connect() as con:
        job = con.execute("SELECT resume_id, resume_mode, resume_note, url FROM jobs WHERE id=?",
                          (job_id,)).fetchone()
    if job is None:
        raise LookupError("Job not found")
    out = {"running": bool(state.get("running")), "message": state.get("message") or "",
           "error": state.get("error"), "result": None}
    if job["resume_id"] and not out["running"]:
        info = get(job["resume_id"])
        if info:
            out["result"] = {"mode": job["resume_mode"], "note": job["resume_note"],
                             "job_url": job["url"], "resume": info}
    return out
