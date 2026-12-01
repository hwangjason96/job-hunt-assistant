"""The interactive resume editor (SPEC 8.2 steps 4 and 5).

The browser shows a saved tailored resume and sends back the whole content
after each change. Nothing in that reply is trusted to add a line: save() walks
the stored resume and takes from the reply only what the editor allows, which
is the order of lines, which are hidden, and new wording for bullets and
activity lines. Every line therefore keeps the id of its master-resume item.

Wording the user types is theirs to decide, so it is saved even when it adds
something its source item does not say; the line is marked so the editor can
point that out. Wording the LLM suggests is held to the same check as in
tailoring and is dropped if it fails."""
from __future__ import annotations

import json
from pathlib import Path

from . import config, db, latex, memory, render, resume, specs, tailor

MAX_LINE = 600
DECLINED_KEY = "master_offers_declined"

ALT_SCHEMA = {
    "type": "object",
    "properties": {"alternatives": {"type": "array", "items": {"type": "string"}}},
    "required": ["alternatives"],
}
ALT_SYSTEM = (
    "You offer other ways to word one resume line for one job posting. Return the number "
    "of alternatives asked for. Each is one sentence starting with a strong verb, clearly "
    "different from the others and from the current wording. Strict rules: use only facts "
    "stated in the original line. Never add a number, employer, tool, technology, product, "
    "credential or result that the original does not contain, even if the posting asks for "
    "it. Keep every number exactly as written. If you are shown wording the user wrote "
    "before, match its style. If you are shown bullets from example resumes, copy their "
    "style only, never their facts.")


class NotEditable(Exception):
    """Shown to the user in plain language."""


def _row(resume_id: int):
    with db.connect() as con:
        row = con.execute("SELECT * FROM tailored_resumes WHERE id=?", (resume_id,)).fetchone()
    if row is None:
        raise LookupError("Resume not found")
    if row["kind"] != "tailored":
        raise NotEditable("This is your master resume printed as it is. "
                          "Change it in Edit specs, Master resume.")
    return row


def _job(content: dict) -> dict:
    job_id = (content.get("job") or {}).get("id")
    if job_id is None:
        return {}
    with db.connect() as con:
        row = con.execute("SELECT id, title, company, url, description FROM jobs WHERE id=?",
                          (job_id,)).fetchone()
    return dict(row) if row else {}


def text_lines(content: dict):
    """(line, the role or project it sits under) for every line whose wording
    can be edited: bullets and activity lines."""
    for g in (content.get("experience") or []) + (content.get("projects") or []):
        for b in g.get("bullets") or []:
            yield b, tailor._label(g)
    for a in content.get("activities") or []:
        yield a, ""


def draft(line: dict) -> str:
    """The wording the app put on this line before the user touched it."""
    if line.get("llm_text") and not line.get("flags"):
        return line["llm_text"]
    return line.get("original", line["text"])


# ---- taking a change from the browser ----------------------------------------------

def _merge(stored: list, incoming, changes: list | None, child: str | None = None,
           child_changes: list | None = None) -> None:
    """Reorder stored to follow incoming and copy 'hidden' across. Lines are
    matched by source id; one the reply leaves out keeps its place at the end,
    and one the reply invents is ignored. New wording is only noted, in changes."""
    if not isinstance(incoming, list):
        return
    by_id = {x.get("source_id"): x for x in stored}
    out, seen = [], set()
    for inc in incoming:
        sid = inc.get("source_id") if isinstance(inc, dict) else None
        if isinstance(sid, bool) or not isinstance(sid, int) or sid not in by_id or sid in seen:
            continue
        seen.add(sid)
        x = by_id[sid]
        if isinstance(inc.get("hidden"), bool):
            x["hidden"] = inc["hidden"]
        if changes is not None and isinstance(inc.get("text"), str):
            changes.append((x, inc["text"]))
        if child and isinstance(x.get(child), list):
            _merge(x[child], inc.get(child), child_changes)
        out.append(x)
    out += [x for x in stored if x.get("source_id") not in seen]
    stored[:] = out


def apply(content: dict, incoming: dict) -> list[tuple[dict, str]]:
    """Fold the browser's copy into the stored resume. Returns (line, wanted
    wording) for each line the reply carries wording for."""
    changes: list[tuple[dict, str]] = []
    if not isinstance(incoming, dict):
        return changes
    order = incoming.get("section_order")
    if isinstance(order, list):
        order = [s for s in dict.fromkeys(x for x in order if isinstance(x, str))
                 if s in render.SECTIONS]
        content["section_order"] = order + [s for s in content.get("section_order") or []
                                            if s in render.SECTIONS and s not in order]
    for sec in ("experience", "projects"):
        _merge(content.get(sec) or [], incoming.get(sec), None, "bullets", changes)
    _merge(content.get("education") or [], incoming.get("education"), None, "coursework")
    _merge(content.get("activities") or [], incoming.get("activities"), changes)
    _merge(content.get("certifications") or [], incoming.get("certifications"), None)
    skills = incoming.get("skills") if isinstance(incoming.get("skills"), dict) else {}
    for cat, items in (content.get("skills") or {}).items():
        _merge(items, skills.get(cat), None)
    return changes


def _declined() -> list:
    try:
        return json.loads(db.get_state(DECLINED_KEY) or "[]")
    except ValueError:
        return []


def _master_text(source_id: int) -> str | None:
    with db.connect() as con:
        row = con.execute("SELECT text FROM resume_items WHERE id=?", (source_id,)).fetchone()
    return row["text"] if row else None


def _offer(source_id: int, wording: str) -> dict | None:
    """SPEC 8.2 step 5: the same item edited the same way twice."""
    current = _master_text(source_id)
    if current is None or memory.key(current) == memory.key(wording):
        return None
    if memory.times_written(source_id, wording) < 2:
        return None
    if [source_id, memory.key(wording)] in _declined():
        return None
    return {"source_id": source_id, "wording": wording, "master": current}


def _persist(resume_id: int, row, content: dict, write_pdf: bool = True) -> None:
    with db.connect() as con:
        con.execute("UPDATE tailored_resumes SET content=? WHERE id=?",
                    (json.dumps(content), resume_id))
    if not write_pdf:
        return
    path = Path(row["pdf_path"]) if row["pdf_path"] else config.resumes_dir() / f"resume_{resume_id}.pdf"
    try:
        pages = render.write_pdf(content, path)
    except render.RenderError:
        return      # the wording is saved; the PDF is drawn again when it is next opened
    with db.connect() as con:
        con.execute("UPDATE tailored_resumes SET pdf_path=?, pages=? WHERE id=?",
                    (str(path), pages, resume_id))


def save(resume_id: int, incoming: dict) -> dict:
    """One change from the editor: reorder, hide, restore, or reword."""
    row = _row(resume_id)
    content = json.loads(row["content"])
    changes = apply(content, incoming)
    context = {id(line): label for line, label in text_lines(content)}
    job = _job(content)
    job_title = job.get("title") or (content.get("job") or {}).get("title") or ""
    names = posting = None
    past = memory.for_items([line["source_id"] for line, _ in changes], 20, exclude_resume=resume_id)
    offers = []
    for line, wanted in changes:
        new = memory.clean(wanted)[:MAX_LINE]
        if not new or new == memory.clean(line["text"]):
            continue        # stored text may hold a line break from the original file
        sid = line["source_id"]
        line.setdefault("original", line["text"])
        line["text"] = new
        was = draft(line)
        if new == memory.clean(was):
            line.pop("edited", None)
            line.pop("user_flags", None)
            memory.forget(resume_id, sid)
            continue
        if names is None:
            names = tailor.resume_names(resume.load())
            posting = tailor.posting_names(job.get("description") or "")
        line["edited"] = True
        line["user_flags"] = tailor.check_bullet(
            new, tailor.allowed_source(line["original"], past.get(sid)),
            context.get(id(line), "").replace(",", " "), names, posting)
        memory.record(resume_id, job.get("id"), sid, was, new, job_title)
        offer = _offer(sid, new)
        if offer:
            offers.append(offer)
    _persist(resume_id, row, content)
    return state(resume_id, offers)


def state(resume_id: int, offers: list | None = None) -> dict:
    """Everything the editor shows: the resume as data, the same resume as the
    page that gets printed, and the user's past wordings for its lines."""
    _row(resume_id)
    info, content = tailor.get(resume_id), tailor.content(resume_id)
    cfg = config.tailoring()
    mem = memory.for_items([line["source_id"] for line, _ in text_lines(content)],
                           3, exclude_resume=resume_id)
    return {**info, "content": content, "html": render.render_html(content, fonts_url="/api/fonts" if latex.find_font(latex.FONTS[0]) else None),
            "engine": render.engine(),
            "page": cfg["page"], "memory": {str(k): v for k, v in mem.items()},
            "offers": offers or []}


# ---- asking the LLM for other wordings -----------------------------------------------

def alternatives(resume_id: int, source_id: int, client) -> dict:
    """Other ways to word one line. Only ones that add nothing to the line's
    source item come back; 'rejected' counts the ones that were thrown away."""
    row = _row(resume_id)
    content = json.loads(row["content"])
    found = [(line, label) for line, label in text_lines(content)
             if line.get("source_id") == source_id]
    if not found:
        raise LookupError("That line is not on this resume.")
    line, label = found[0]
    cfg = config.tailoring()
    ms = tailor.memory_settings(cfg)
    original = line.get("original", line["text"])
    past = memory.for_items([source_id], ms["per_item"]).get(source_id, [])
    job = _job(content) or (content.get("job") or {})
    prompt = (f"Job posting:\n{tailor._posting(job, cfg)}\n\n"
              f"Original line (the only source of facts){' from ' + label if label else ''}:\n"
              f"{original}\n\nCurrent wording:\n{line['text']}\n\n"
              f"How many alternatives: {ms['alternatives']}")
    if past:
        prompt += "\n\nWording the user wrote for this line before:\n" + "\n".join(
            f'- "{p["text"]}"' for p in past)
    prompt += tailor.recent_edits_text(memory.recent(ms["recent"]))
    prompt += specs.example_style_text()
    data = client.complete(ALT_SYSTEM, prompt, ALT_SCHEMA)
    names = tailor.resume_names(resume.load())
    posting = tailor.posting_names(job.get("description") or "")
    allowed = tailor.allowed_source(original, past)
    out, rejected, seen = [], 0, {memory.key(line["text"])}
    for alt in data.get("alternatives") or []:
        text = memory.clean(alt).lstrip("-•* ").strip()[:MAX_LINE]
        if not text or memory.key(text) in seen:
            continue
        seen.add(memory.key(text))
        if tailor.check_bullet(text, allowed, label.replace(",", " "), names, posting):
            rejected += 1
        else:
            out.append(text)
    return {"source_id": source_id, "alternatives": out[:ms["alternatives"]], "rejected": rejected}


# ---- "you edited this the same way twice" ------------------------------------------------

def answer_offer(resume_id: int, source_id: int, wording: str, accept: bool) -> dict:
    """Update the master-resume item to the user's wording, or remember that
    they said no so the same offer is not made again."""
    row = _row(resume_id)
    wording = memory.clean(wording)[:MAX_LINE]
    if not accept:
        declined = _declined()
        if [source_id, memory.key(wording)] not in declined:
            declined.append([source_id, memory.key(wording)])
            db.set_state(DECLINED_KEY, json.dumps(declined[-200:]))
        return state(resume_id)
    if not wording or memory.times_written(source_id, wording) < 1:
        raise NotEditable("That wording is not one of your saved edits.")
    with db.connect() as con:
        item = con.execute("SELECT section, parent_id FROM resume_items WHERE id=?",
                           (source_id,)).fetchone()
        is_line = item is not None and (
            item["section"] == "activity" or
            (item["section"] in ("experience", "project") and item["parent_id"] is not None))
        if not is_line:
            raise LookupError("That line is no longer in your master resume.")
        con.execute("UPDATE resume_items SET text=? WHERE id=?", (wording, source_id))
    # On this resume the line now matches its source, so nothing is left to point out.
    content = json.loads(row["content"])
    for line, _ in text_lines(content):
        if line.get("source_id") == source_id:
            line["original"] = wording
            if memory.key(line["text"]) == memory.key(wording):
                line.pop("user_flags", None)
    _persist(resume_id, row, content, write_pdf=False)
    return state(resume_id)
