"""SQLite schema (SPEC section 9) and small helpers."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS preferences (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,              -- area | title | company | income
    value TEXT NOT NULL,
    rank INTEGER NOT NULL DEFAULT 0, -- 0 is most preferred
    lat REAL, lon REAL,
    resolved TEXT                    -- the place name the area was matched to
);
CREATE TABLE IF NOT EXISTS example_descriptions (
    id INTEGER PRIMARY KEY, text TEXT NOT NULL, embedding BLOB, created TEXT
);
CREATE TABLE IF NOT EXISTS example_resumes (
    id INTEGER PRIMARY KEY, name TEXT, text TEXT NOT NULL, created TEXT
);
CREATE TABLE IF NOT EXISTS key_phrases (
    id INTEGER PRIMARY KEY, phrase TEXT NOT NULL, weight REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS resume_items (
    id INTEGER PRIMARY KEY,
    section TEXT NOT NULL,           -- experience | skill | education | certification | contact
    parent_id INTEGER REFERENCES resume_items(id) ON DELETE CASCADE,
    text TEXT NOT NULL DEFAULT '',
    fields TEXT NOT NULL DEFAULT '{}',  -- JSON: employer, title, dates, ...
    tags TEXT NOT NULL DEFAULT '[]',    -- JSON list
    position INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    source TEXT, company TEXT, title TEXT, location TEXT,
    lat REAL, lon REAL, is_remote INTEGER DEFAULT 0,
    salary_min REAL, salary_max REAL, salary_is_estimated INTEGER DEFAULT 0,
    description TEXT, url TEXT, embedding BLOB,
    components TEXT,                 -- JSON: per-component score and note
    total INTEGER,
    dedup_key TEXT UNIQUE,
    first_seen TEXT, shown_to_user INTEGER DEFAULT 0,
    status TEXT DEFAULT 'new',       -- new | apply | unsure | discarded | hired
    availability TEXT, last_checked TEXT
);
CREATE TABLE IF NOT EXISTS companies (
    id INTEGER PRIMARY KEY, name TEXT UNIQUE, careers_url TEXT, feed_type TEXT,
    team_page_url TEXT, last_checked TEXT
);
CREATE TABLE IF NOT EXISTS people (
    id INTEGER PRIMARY KEY, name TEXT, title TEXT, company TEXT, source_urls TEXT,
    summary TEXT, contact_info TEXT, confidence TEXT, first_seen TEXT,
    fetched_at TEXT, shown_to_user INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS outreach_drafts (
    id INTEGER PRIMARY KEY, person_id INTEGER REFERENCES people(id), channel TEXT, text TEXT
);
CREATE TABLE IF NOT EXISTS tailored_resumes (
    id INTEGER PRIMARY KEY, job_id INTEGER REFERENCES jobs(id), content TEXT,
    pdf_path TEXT, job_embedding BLOB, created TEXT
);
CREATE TABLE IF NOT EXISTS edit_memory (
    id INTEGER PRIMARY KEY, source_item_id INTEGER, llm_wording TEXT, user_wording TEXT,
    job_title TEXT, created TEXT
);
CREATE TABLE IF NOT EXISTS page_cache (
    url TEXT PRIMARY KEY, fetched_at TEXT, content TEXT
);
CREATE TABLE IF NOT EXISTS labor_stats (
    id INTEGER PRIMARY KEY, series_id TEXT, period TEXT, value REAL, fetched_at TEXT,
    superseded INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS news (
    id INTEGER PRIMARY KEY, company TEXT, title TEXT, url TEXT, source TEXT,
    snippet TEXT, published TEXT, age TEXT, fetched_on TEXT
);
CREATE TABLE IF NOT EXISTS app_state (key TEXT PRIMARY KEY, value TEXT);
"""


@contextmanager
def connect():
    con = sqlite3.connect(config.db_path(), timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    try:
        yield con
        con.commit()
    finally:
        con.close()


# Columns added after the first release: (table, column, definition).
ADDED_COLUMNS = [
    ("companies", "feed_token", "TEXT"),
    # Milestone 3. kind: tailored | master (the master resume rendered as is).
    ("tailored_resumes", "kind", "TEXT DEFAULT 'tailored'"),
    ("tailored_resumes", "pages", "INTEGER"),
    # Which resume the user was given for this job, how it was chosen
    # (tailored | reused | master), and the one-line explanation shown with it.
    ("jobs", "resume_id", "INTEGER"),
    ("jobs", "resume_mode", "TEXT"),
    ("jobs", "resume_note", "TEXT"),
    # JSON: what the posting asks for against what you have (app/qualify.py).
    ("jobs", "qual", "TEXT"),
    # Milestone 4. Which resume an edit was made on (NULL once that resume has
    # been tailored again) and the job it was for.
    # 1 once the whole posting has been read or pasted in. Adzuna's feed gives
    # only the opening of each posting, which usually stops before the requirements.
    ("jobs", "full_text", "INTEGER DEFAULT 0"),
    ("edit_memory", "resume_id", "INTEGER"),
    ("edit_memory", "job_id", "INTEGER"),
    # Milestone 5. One row per name and company; details is JSON (experience,
    # qualifications, what the second page confirmed).
    ("people", "dedup_key", "TEXT"),
    ("people", "details", "TEXT"),
    # contact: someone at a target company. friend: someone with a background
    # like the user's (Find a friend); category is has_job | looking | other.
    ("people", "kind", "TEXT DEFAULT 'contact'"),
    ("people", "category", "TEXT"),
    # kind: company | topic. outlet: the named outlet, or NULL for another source.
    ("news", "kind", "TEXT DEFAULT 'company'"),
    ("news", "outlet", "TEXT"),
]


def init() -> None:
    with connect() as con:
        con.executescript(SCHEMA)
        for table, col, ddl in ADDED_COLUMNS:
            have = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
            if col not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


def get_state(key: str, default: str | None = None) -> str | None:
    with connect() as con:
        row = con.execute("SELECT value FROM app_state WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_state(key: str, value: str | None) -> None:
    with connect() as con:
        if value is None:
            con.execute("DELETE FROM app_state WHERE key=?", (key,))
        else:
            con.execute(
                "INSERT INTO app_state(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
