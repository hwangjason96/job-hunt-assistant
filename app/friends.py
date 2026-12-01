"""Find a friend: people whose background is like the user's, wherever they
work. Those who hold the job the user wants are highlighted; people between
jobs and people working in another field are still listed.

Everything comes from GitHub's official people search and public profiles. No
LLM is used and nobody is contacted. A profile is one unconfirmed page, so
these people are stored as kind "friend" with low confidence, apart from the
people found at target companies."""
from __future__ import annotations

import json
import re
import time

from . import config, embeddings, fetch, people, resume, specs
from .scoring import cosine

LOOKING = re.compile(
    r"\b(open to work|opentowork|looking for (a |an |my )?(new |next |full[- ]time )?"
    r"(job|role|position|opportunit\w+|work|internship)|seeking (a |an |my )?(new |next )?"
    r"(job|role|position|opportunit\w+|work|employment|internship)|job ?hunting|job ?seeker|"
    r"between jobs|unemployed|available for hire|for hire|actively (looking|interviewing|"
    r"seeking)|on the job market|laid off|recent(ly)? grad\w*|new grad\w*)\b", re.I)


def _cfg() -> dict:
    cfg = config.people().get("friends") if isinstance(config.people(), dict) else None
    return cfg if isinstance(cfg, dict) else {}


def _int(key: str, default: int) -> int:
    try:
        return max(0, int(_cfg().get(key, default)))
    except (TypeError, ValueError):
        return default


def profile_of_user() -> dict:
    """What "like you" means, read from the master resume and preferences."""
    r = resume.load()
    prefs = specs.get_preferences()
    skills = [s["text"].strip() for s in r["skills"].get("technical", []) if s.get("text", "").strip()]
    schools = [e["school"].strip() for e in r["education"] if e.get("school", "").strip()]
    fields = [e["field"].strip() for e in r["education"] if e.get("field", "").strip()]
    titles = [t["value"] for t in prefs["titles"]]
    held = [x["title"].strip() for x in r["experience"] if x.get("title", "").strip()]
    text = " ".join([*titles, *held, *fields, *skills[:20], *schools])
    return {"skills": skills, "schools": schools, "fields": fields, "titles": titles,
            "name": r["contact"].get("name") or "", "text": text}


def _q(s: str) -> str:
    """Safe to put in a GitHub search: no quotes or operators of its own."""
    return " ".join(re.sub(r'["\\:<>]', " ", s).split())[:80]


def _school(name: str) -> str:
    """The part of a school's name people actually write in a bio:
    "Columbia University, Fu Foundation School of Engineering" -> "Columbia University"."""
    short = re.split(r"[,(\[–—|/]| - | in the city ", name, maxsplit=1, flags=re.I)[0]
    return " ".join(_q(short).split()[:6])


def queries(me: dict) -> list[tuple[str, str]]:
    """A few searches, each with a looser one to fall back on when GitHub finds
    nobody. Checked against the live service: it matches plain words and quoted
    phrases in names, companies and bios, and finds nothing for words with
    symbols in them (C++, C#), so those are never sent."""
    school = _school(me["schools"][0]) if me["schools"] else ""
    plain = [s.strip() for s in me["skills"] if re.fullmatch(r"[A-Za-z][A-Za-z0-9 ]{1,24}", s.strip())][:3]
    title = _q(me["titles"][0]) if me["titles"] else ""
    last = title.split()[-1] if title else ""
    field = _q(me["fields"][0]) if me["fields"] else ""
    out: list[tuple[str, str]] = []
    if title:
        out.append((title, last))                              # people who hold the job
    if school:
        out.append((f'"{school}" {last}'.strip(), f'"{school}"'))   # people from your school
    if last or plain:
        out.append((f'"open to work" {last or plain[0]}', '"open to work"'))    # people looking
    if school and plain:
        out.append((f'"{school}" {plain[0]}', ""))
    if last:
        out.append((f'"looking for" {last}', ""))
    if field and plain:
        out.append((f'"{field}" {plain[0]}', f'"{field}"'))     # your field, any kind of work
    if len(plain) > 1:
        out.append((" ".join(plain[:2]), ""))
    seen, kept = set(), []
    for q, fallback in out:
        if q and q not in seen:
            seen.add(q)
            kept.append((q, fallback if fallback != q else ""))
    return kept[:_int("max_queries", 6)]


_last_network_search = 0.0


def search(query: str) -> list[str]:
    """Logins from one people search. GitHub answers about ten searches a
    minute for callers without a token, so real requests are spaced out."""
    global _last_network_search
    api = config.people().get("github_api", "https://api.github.com")
    headers = {"Accept": "application/vnd.github+json"}
    token = config.env("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        gap = float(_cfg().get("search_gap_seconds", 6.5))
    except (TypeError, ValueError):
        gap = 6.5
    wait = gap - (time.monotonic() - _last_network_search)
    if _last_network_search and 0 < wait <= gap:
        time.sleep(wait)
    began = time.monotonic()
    try:
        raw = fetch.get(f"{api}/search/users",
                        {"q": f"{query} type:user", "per_page": _int("results_per_query", 8)},
                        headers=headers, respect_robots=False, max_age_s=86400)
        items = json.loads(raw).get("items") or []
    except Exception:  # noqa: BLE001 - rate limit or an unreadable reply: nobody this time
        return []
    finally:
        if time.monotonic() - began > 0.2:      # slow enough to have gone over the network
            _last_network_search = time.monotonic()
    return [i["login"] for i in items if isinstance(i, dict) and isinstance(i.get("login"), str)
            and re.fullmatch(r"[A-Za-z0-9-]{1,39}", i["login"])]


def _clauses(bio: str) -> list[str]:
    parts = re.split(r"[|,;.\n•·/]|\s[-–—@]\s|\bat\b|@", bio)
    return [p.strip() for p in parts if 2 < len(p.strip()) < 80]


def assess(user: dict, me: dict) -> dict | None:
    """How a GitHub profile relates to the user: what they share, and whether
    the person has the job, is looking for work, or works in another field.
    None when the profile shares nothing with the user's background."""
    name = user.get("name")
    if not isinstance(name, str) or not people._name_ok(name):
        return None
    if me["name"] and people._norm(name) == people._norm(me["name"]):
        return None                      # the user's own profile
    bio = user.get("bio") if isinstance(user.get("bio"), str) else ""
    org = str(user.get("company") or "").lstrip("@").strip() if isinstance(
        user.get("company"), (str, type(None))) else ""
    about = " ".join(x for x in (bio, org) if x)
    if not about.strip():
        return None
    hay = f" {people._norm(about)} "
    reasons = []
    for school in me["schools"]:
        if people.mentions(about, school):
            reasons.append(f"same school: {school}")
    shared = [s for s in me["skills"] if len(people._norm(s)) > 1 and f" {people._norm(s)} " in hay]
    if shared:
        reasons.append("shares skills: " + ", ".join(shared[:6]))
    for field in me["fields"]:
        if people.mentions(about, field):
            reasons.append(f"same field of study: {field}")
    best, best_title = 0.0, ""
    for clause in _clauses(bio)[:8]:
        for t in me["titles"]:
            s = cosine(embeddings.embed_short(clause.lower()), embeddings.embed_short(t.lower()))
            if s > best:
                best, best_title = s, clause
    try:
        need = float(_cfg().get("min_title_similarity", 0.6))
    except (TypeError, ValueError):
        need = 0.6
    has_job = best >= need
    looking = bool(LOOKING.search(bio)) or (user.get("hireable") is True and not org)
    similarity = cosine(embeddings.embed_short(about.lower()[:600]),
                        embeddings.embed_short(me["text"].lower()[:600])) if me["text"] else 0.0
    if has_job:
        reasons.insert(0, f"has the job you want: “{best_title}”")
    reasons = list(dict.fromkeys(reasons))
    if not reasons:
        return None
    if looking:
        reasons.append("says they are looking for work")
    return {"category": "has_job" if has_job else "looking" if looking else "other",
            "looking": looking, "title": best_title if has_job else "", "company": org,
            "reasons": reasons, "match": round(float(similarity), 3)}


def to_person(user: dict, found: dict) -> dict:
    link = user.get("html_url")
    link = link if isinstance(link, str) and link.startswith("https://github.com/") \
        else f"https://github.com/{user.get('login')}"
    blog = str(user.get("blog") or "").strip() if isinstance(user.get("blog"), str) else ""
    if blog and not blog.lower().startswith(("http://", "https://")):
        blog = "https://" + blog
    site = blog if people._personal_site(blog, found["company"] or "") else None
    email = user.get("email") if isinstance(user.get("email"), str) and \
        people._EMAIL.fullmatch(user["email"]) else None
    bio = " ".join(str(user.get("bio") or "").split())[:400]
    return {"kind": "friend", "key": f"friend|{str(user.get('login')).lower()}",
            "category": found["category"], "name": " ".join(user["name"].split()),
            "title": found["title"], "company": found["company"], "title_assumed": False,
            "sources": [link], "summary": bio,
            "contact": {"email": email, "phone": None, "form": None, "github": link, "site": site},
            "details": {"experience": [], "qualifications": [], "confirmed": found["reasons"],
                        "origin": "friend", "looking": found["looking"], "match": found["match"],
                        "location": " ".join(str(user.get("location") or "").split())[:80]},
            "confidence": "low"}


def run(step=lambda msg: None, note=lambda msg: None) -> int:
    """Search, read each profile once, keep those sharing something with the
    user. Returns how many new people were stored."""
    me = profile_of_user()
    todo = queries(me)
    if not todo:
        note("Find a friend needs your master resume (schools or skills) or a job title in "
             "Edit specs to know who is like you.")
        return 0
    found_by: list[list[str]] = []
    for q, fallback in todo:
        step(f"Searching GitHub for people like you: {q}")
        hits = search(q)
        if not hits and fallback:
            step(f"Nobody for that; trying a wider search: {fallback}")
            hits = search(fallback)
        found_by.append(hits)
    # Take one from each search in turn, so the profile limit is shared between
    # people with your title, people from your school and people with your skills.
    logins = [l.lower() for rank in range(max(map(len, found_by), default=0))
              for hits in found_by if rank < len(hits) for l in [hits[rank]]]
    logins = list(dict.fromkeys(logins))[:_int("max_profiles", 30)]
    if not logins:
        note("GitHub returned nobody for those searches. It limits how many searches a "
             "minute it answers; try again in a little while.")
        return 0
    new = read = 0
    for n, login in enumerate(logins, 1):
        step(f"Reading profile {n} of {len(logins)}")
        user = people.github_user(login)
        if user is None:
            continue
        read += 1
        found = assess(user, me)
        if found is None:
            continue
        new += int(people.save(to_person(user, found))[1])
    if not read:
        note("GitHub would not show any profiles just now (it allows about 60 an hour "
             "without a token). Try again later, or add a GitHub token in Settings.")
    return new
