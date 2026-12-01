"""Edit memory (SPEC 8.2 step 5): what the user changed a resume line to.

One row per (resume, source item): the wording the app had drafted, the wording
the user replaced it with, the job it was for, and when. Later tailoring reads
these back as preferred wording. A resume that is tailored again lets go of its
rows (resume_id becomes NULL) so they count as past edits from then on."""
from __future__ import annotations

import re
from datetime import datetime, timezone

from . import db


def clean(text) -> str:
    return re.sub(r"\s+", " ", text if isinstance(text, str) else "").strip()


def key(text: str) -> str:
    """Two wordings are 'the same' if they differ only in case, spacing or a final period."""
    return clean(text).lower().rstrip(". ")


def record(resume_id: int, job_id: int | None, source_id: int, llm_wording: str,
           user_wording: str, job_title: str) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with db.connect() as con:
        old = con.execute("SELECT id FROM edit_memory WHERE resume_id=? AND source_item_id=?",
                          (resume_id, source_id)).fetchone()
        if old:
            con.execute("UPDATE edit_memory SET llm_wording=?, user_wording=?, job_title=?, "
                        "job_id=?, created=? WHERE id=?",
                        (llm_wording, user_wording, job_title, job_id, now, old["id"]))
        else:
            con.execute("INSERT INTO edit_memory(source_item_id, llm_wording, user_wording, "
                        "job_title, created, resume_id, job_id) VALUES(?,?,?,?,?,?,?)",
                        (source_id, llm_wording, user_wording, job_title, now, resume_id, job_id))


def forget(resume_id: int, source_id: int) -> None:
    """The user put the line back as the app had it: that was not an edit."""
    with db.connect() as con:
        con.execute("DELETE FROM edit_memory WHERE resume_id=? AND source_item_id=?",
                    (resume_id, source_id))


def detach(resume_id: int) -> None:
    with db.connect() as con:
        con.execute("UPDATE edit_memory SET resume_id=NULL WHERE resume_id=?", (resume_id,))


def for_items(source_ids, per_item: int = 3, exclude_resume: int | None = None) -> dict[int, list[dict]]:
    """{source item id: the user's past wordings for it, newest first}."""
    ids = sorted({i for i in source_ids if isinstance(i, int) and not isinstance(i, bool)})
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    with db.connect() as con:
        rows = con.execute(
            f"SELECT * FROM edit_memory WHERE source_item_id IN ({marks}) "
            "ORDER BY created DESC, id DESC", ids).fetchall()
    out: dict[int, list[dict]] = {}
    seen: set[tuple[int, str]] = set()
    for r in rows:
        if exclude_resume is not None and r["resume_id"] == exclude_resume:
            continue
        k = (r["source_item_id"], key(r["user_wording"]))
        if k in seen or not k[1]:
            continue
        seen.add(k)
        got = out.setdefault(r["source_item_id"], [])
        if len(got) < per_item:
            got.append({"text": r["user_wording"], "job_title": r["job_title"] or "",
                        "created": r["created"]})
    return out


def recent(n: int = 5) -> list[dict]:
    """The user's latest edits overall: what the app wrote and what they made of it."""
    if n <= 0:
        return []
    with db.connect() as con:
        rows = con.execute("SELECT * FROM edit_memory ORDER BY created DESC, id DESC LIMIT ?",
                           (n * 4,)).fetchall()
    out, seen = [], set()
    for r in rows:
        k = (r["source_item_id"], key(r["user_wording"]))
        if k in seen or key(r["llm_wording"]) == k[1]:
            continue
        seen.add(k)
        out.append({"source_id": r["source_item_id"], "before": r["llm_wording"] or "",
                    "after": r["user_wording"], "job_title": r["job_title"] or ""})
        if len(out) == n:
            break
    return out


def times_written(source_id: int, wording: str) -> int:
    """On how many resumes the user gave this item this same wording."""
    with db.connect() as con:
        rows = con.execute("SELECT user_wording FROM edit_memory WHERE source_item_id=?",
                           (source_id,)).fetchall()
    return sum(key(r["user_wording"]) == key(wording) for r in rows)
