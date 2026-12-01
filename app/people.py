"""The People Module (SPEC section 10): people who hold the kind of job the
user wants at their target companies, each confirmed on a second page, with a
drafted message where the person published a way to reach them.

Nothing here contacts anyone. LinkedIn is never read. Every fact kept about a
person is checked in code against the page it came from."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from . import config, db, embeddings, fetch, llm, resume
from .scoring import _fold, company_matches, cosine
from .sources import company as companies
from .textutil import html_to_text, page_links

SESSION_START = datetime.now(timezone.utc).isoformat()

PEOPLE_SCHEMA = {
    "type": "object",
    "properties": {"people": {"type": "array", "items": {
        "type": "object",
        "properties": {"name": {"type": "string"}, "title": {"type": "string"},
                       "links": {"type": "array", "items": {"type": "string"}}},
        "required": ["name", "title"]}}},
    "required": ["people"],
}
PEOPLE_SYSTEM = (
    "You are given the text of a company's team or about page. Links appear as <address> "
    "after their text. List the people on the page: each person's full name exactly as "
    "written, their job title exactly as written, and any links shown for that person. "
    "Do not invent people or titles. If the page names nobody, return an empty list.")

PROFILE_SCHEMA = {
    "type": "object",
    "properties": {"summary": {"type": "string"},
                   "experience": {"type": "array", "items": {"type": "string"}},
                   "qualifications": {"type": "array", "items": {"type": "string"}},
                   "email": {"type": "string"}, "phone": {"type": "string"},
                   "contact_form_url": {"type": "string"}},
    "required": ["summary"],
}
PROFILE_SYSTEM = (
    "You are given the text of one person's own website. Links appear as <address> after "
    "their text. Summarize in two sentences what this person does, using only what the "
    "page says. List their work experience and qualifications as short lines copied "
    "closely from the page. Give an email address, phone number, or contact form link "
    "only if the page itself shows one; otherwise leave that field empty. Never guess.")

DRAFT_SCHEMA = {
    "type": "object",
    "properties": {"subject": {"type": "string"}, "message": {"type": "string"}},
    "required": ["message"],
}
DRAFT_SYSTEM = (
    "You write a short, specific cold outreach message for a job seeker to send to someone "
    "who holds the kind of job they want. Rules: mention one real detail about the "
    "recipient taken from the notes given; mention the sender's real background taken from "
    "the notes given; state no fact that is not in the notes; ask for a brief chat or one "
    "piece of advice, not for a job; plain text, no placeholders in brackets, no flattery. "
    "Keep it under {words} words. Sign with the sender's name.")

_GH_PROFILE = re.compile(r"^https?://(?:www\.)?github\.com/([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/?$")
_GH_RESERVED = {"about", "features", "topics", "orgs", "organizations", "pricing", "login",
                "join", "explore", "marketplace", "sponsors", "settings", "search", "apps",
                "collections", "events", "enterprise", "security", "site", "contact", "readme"}
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_NOT_A_PERSON = re.compile(r"^(info|hello|contact|support|admin|sales|press|jobs|careers|"
                           r"noreply|no-reply|privacy|legal|team|hi|mail|office)@", re.I)
_ATS = ("greenhouse.io", "lever.co", "ashbyhq.com")


def _cfg() -> dict:
    return config.people()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _norm(text) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", _fold(str(text or "")).lower()).split())


def _host(url: str) -> str:
    try:
        return urlsplit(url).netloc.lower().removeprefix("www.")
    except ValueError:          # not an address at all, such as "[[["
        return ""


def _in_domains(url: str, domains) -> bool:
    host = _host(url)
    return any(host == d or host.endswith("." + d) for d in domains)


def mentions(text: str, company: str, aliases=()) -> bool:
    """Does this page text name the company (or one of its other names)?"""
    hay = f" {_norm(text)} "
    for name in (company, *aliases):
        n = re.sub(r" (inc|llc|ltd|corp|corporation|co|company)$", "", _norm(name))
        if n and f" {n} " in hay:
            return True
    return False


_NAME = re.compile(r"[^\W\d_](?:[^\W\d_]|[.'’\- ])*")


def _name_ok(name) -> bool:
    """A person's name as people write one: two to five words of letters, with
    at most apostrophes, hyphens and full stops. No markup, digits or symbols."""
    if not isinstance(name, str) or len(name) > 80 or not _NAME.fullmatch(" ".join(name.split())):
        return False
    parts = _norm(name).split()
    return 2 <= len(parts) <= 5 and all(p.isalpha() for p in parts)


def _same_person(a: str, b: str) -> bool:
    """Two spellings of one name: same last word, and first words that agree."""
    x, y = _norm(a).split(), _norm(b).split()
    if len(x) < 2 or len(y) < 2 or x[-1] != y[-1]:
        return False
    return x[0] == y[0] or x[0].startswith(y[0]) or y[0].startswith(x[0])


def title_similarity(title: str, wanted: list[str]) -> float:
    if not title or not wanted:
        return 0.0
    v = embeddings.embed_short(title.lower())
    return max(cosine(v, embeddings.embed_short(w.lower())) for w in wanted)


# ---- the company's team page ------------------------------------------------------

def _site_roots(company: str, searcher) -> list[str]:
    row = companies.get_row(company) or {}
    roots, url = [], row.get("careers_url") or ""
    if url and not _in_domains(url, _ATS):
        parts = urlsplit(url)
        host = parts.netloc.lower()
        bare = re.sub(r"^(careers|jobs|www|work|join)\.", "", host)
        for h in dict.fromkeys([bare, "www." + bare, host]):
            roots.append(f"{parts.scheme}://{h}")
    return roots


def _usable(url: str) -> str | None:
    """The page's HTML if it loads and has real text, else None."""
    if companies.blocked(url):
        return None
    try:
        html = fetch.get(url, max_age_s=_cfg().get("recheck_company_after_days", 14) * 86400)
    except Exception:  # noqa: BLE001 - missing, refused, or robots says no
        return None
    return html if len(html_to_text(html)) >= 200 else None


def team_page(company: str, searcher=None) -> str | None:
    """Find and cache the company's team page: the usual paths on its own site
    first, then the search provider."""
    if (companies.override(company) or "").lower() == "skip":
        return None     # its name leads web search to another business (sources.yaml)
    row = companies.get_row(company) or {}
    if row.get("team_page_url"):
        return row["team_page_url"]
    found = None
    for root in _site_roots(company, searcher):
        for path in _cfg().get("team_paths", []):
            if _usable(root + path):
                found = root + path
                break
        if found:
            break
    if not found and searcher is not None:
        compact = _norm(company).replace(" ", "")
        known = {".".join(_host(r).split(".")[-2:]) for r in _site_roots(company, searcher)}
        for r in searcher.search(f'"{company}" team', 5):
            url = r["url"]
            if companies.blocked(url) or _in_domains(url, _cfg().get("not_personal_sites", [])):
                continue
            # On the company's own site when that is known; otherwise the
            # address must carry the company's name.
            if known and ".".join(_host(url).split(".")[-2:]) not in known:
                continue
            label = re.sub(r"[^a-z0-9]", "", _host(url).split(".")[-2] if "." in _host(url) else _host(url))
            if compact and (compact in label or label in compact) and _usable(url):
                found = url
                break
    if found:
        companies.save_row(company, team_page_url=found)
    return found


def from_team_page(company: str, url: str, llm_client, wanted: list[str]) -> list[dict]:
    """People on the team page whose title is close to a wanted title. Code
    keeps only names and titles that really are on the page."""
    html = _usable(url)
    if html is None:
        return []
    data = llm_client.complete(PEOPLE_SYSTEM, f"Team page of {company}:\n\n" +
                               html_to_text(html, links=True, base=url)[:14000], PEOPLE_SCHEMA)
    plain = f" {_norm(html_to_text(html))} "
    links = set(page_links(html, url))
    out, seen = [], set()
    for p in data.get("people") or []:
        name = " ".join(str(p.get("name") or "").split())
        title = " ".join(str(p.get("title") or "").split())
        if not _name_ok(name) or not title or _norm(name) in seen:
            continue
        if f" {_norm(name)} " not in plain or f" {_norm(title)} " not in plain:
            continue
        sim = title_similarity(title, wanted)
        if sim < _cfg().get("min_title_similarity", 0.5):
            continue
        seen.add(_norm(name))
        out.append({"name": name, "title": title, "company": company, "sources": [url],
                    "links": [x for x in (p.get("links") or []) if x in links],
                    "similarity": sim, "origin": "team"})
    out.sort(key=lambda p: -p["similarity"])
    return out


# ---- GitHub, through its official API ---------------------------------------------

def github_login(url) -> str | None:
    m = _GH_PROFILE.match(url) if isinstance(url, str) else None
    return m.group(1) if m and m.group(1).lower() not in _GH_RESERVED else None


def github_user(login: str) -> dict | None:
    headers = {"Accept": "application/vnd.github+json"}
    token = config.env("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        raw = fetch.get(f"{_cfg().get('github_api', 'https://api.github.com')}/users/{login}",
                        headers=headers, respect_robots=False, max_age_s=7 * 86400)
        user = json.loads(raw)
    except Exception:  # noqa: BLE001 - unknown login, rate limit, or bad reply
        return None
    if not isinstance(user, dict) or user.get("type") != "User":
        return None
    # Only text is ever read from a profile; anything else in a text field is dropped.
    for k in ("name", "company", "bio", "blog", "email", "location", "html_url"):
        if not isinstance(user.get(k), (str, type(None))):
            user[k] = None
    return user


def _github_confirms(user: dict, company: str, aliases) -> bool:
    org = str(user.get("company") or "").lstrip("@")
    return bool(company_matches(org, company, aliases)) or \
        mentions(str(user.get("bio") or ""), company, aliases)


def github_search(company: str, title: str) -> list[str]:
    """Logins from GitHub's own people search (its official API), which looks
    through names, companies and bios. Web search is no use here: it returns
    repositories, not profiles."""
    api = _cfg().get("github_api", "https://api.github.com")
    headers = {"Accept": "application/vnd.github+json"}
    token = config.env("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    # The full title first; if nobody's profile has every word, its last word
    # ("Engineer", "Analyst") with the company name.
    for words in dict.fromkeys([title, title.split()[-1] if title.split() else ""]):
        if not words:
            continue
        try:
            raw = fetch.get(f"{api}/search/users",
                            {"q": f'"{company}" {words} type:user', "per_page": 5},
                            headers=headers, respect_robots=False, max_age_s=7 * 86400)
            items = json.loads(raw).get("items") or []
            items = items if isinstance(items, list) else []
        except Exception:  # noqa: BLE001 - rate limit or bad reply: nobody found this time
            return []
        logins = [i["login"] for i in items if isinstance(i, dict)
                  and isinstance(i.get("login"), str)
                  and re.fullmatch(r"[A-Za-z0-9-]{1,39}", i["login"])]
        if logins:
            return logins
    return []


def from_github_search(company: str, wanted: list[str], aliases=()) -> list[dict]:
    """For companies with no usable team page: people GitHub lists for the
    company and title, kept only if their own profile names the company."""
    out, seen = [], set()
    for title in wanted[:2]:
        for login in github_search(company, title):
            if login.lower() in seen:
                continue
            seen.add(login.lower())
            user = github_user(login)
            if not user or not _name_ok(user.get("name")):
                continue
            if not _github_confirms(user, company, aliases):
                continue
            bio = str(user.get("bio") or "")
            out.append({"name": " ".join(user["name"].split()), "title": title,
                        "title_assumed": not companies.shows(bio, title), "company": company,
                        "sources": [user.get("html_url") or f"https://github.com/{login}"],
                        "links": [], "github": user, "origin": "search", "similarity": 1.0})
    return out


# ---- the second page ----------------------------------------------------------------

def _personal_site(url: str, company: str) -> bool:
    if not _web_link(url) or companies.blocked(url):
        return False
    if _in_domains(url, _cfg().get("not_personal_sites", [])):
        return False
    row = companies.get_row(company) or {}
    own = {_host(u) for u in (row.get("careers_url"), row.get("team_page_url")) if u}
    host = _host(url)
    return not any(host == h or host.endswith("." + h) or h.endswith("." + host) for h in own)


def _supported(line: str, page_words: set[str]) -> bool:
    words = [w for w in _norm(line).split() if len(w) > 3]
    return bool(words) and sum(w in page_words for w in words) >= 0.7 * len(words)


def read_site(url: str, person: dict, llm_client, aliases=()) -> dict | None:
    """Read a personal site. Returns what it confirms and what it publishes, or
    None when the page is not this person's. Contact details are kept only if
    they are literally on the page."""
    try:
        html = fetch.get(url, max_age_s=7 * 86400)
    except Exception:  # noqa: BLE001
        return None
    text = html_to_text(html)
    plain = _norm(text)
    last = _norm(person["name"]).split()[-1]
    if f" {last} " not in f" {plain} ":
        return None
    out = {"url": url, "company": mentions(text, person["company"], aliases),
           "title": companies.shows(text, person["title"]) and not person.get("title_assumed"),
           "summary": "", "experience": [], "qualifications": [],
           "email": None, "phone": None, "form": None}
    emails = [e for e in dict.fromkeys(_EMAIL.findall(html)) if not _NOT_A_PERSON.match(e)
              and not e.lower().endswith((".png", ".jpg", ".gif", ".svg", ".webp"))]
    if llm_client is not None:
        try:
            d = llm_client.complete(PROFILE_SYSTEM, f"Website of {person['name']}:\n\n" +
                                    html_to_text(html, links=True, base=url)[:12000],
                                    PROFILE_SCHEMA)
        except llm.LLMError:
            d = {}
        words = set(plain.split())
        out["summary"] = " ".join(str(d.get("summary") or "").split())[:500]
        for k in ("experience", "qualifications"):
            out[k] = [" ".join(str(x).split())[:200] for x in (d.get(k) or [])
                      if isinstance(x, str) and _supported(x, words)][:6]
        said = str(d.get("email") or "").strip()
        if said and said.lower() in html.lower() and _EMAIL.fullmatch(said):
            emails = [said] + [e for e in emails if e.lower() != said.lower()]
        digits = re.sub(r"\D", "", str(d.get("phone") or ""))
        if len(digits) >= 10 and digits[-10:] in re.sub(r"\D", "", text):
            out["phone"] = " ".join(str(d["phone"]).split())[:40]
        form = str(d.get("contact_form_url") or "").strip()
        if form in set(page_links(html, url)) and _web_link(form):
            out["form"] = form
    if out["form"] is None:
        out["form"] = next((l for l in page_links(html, url)
                            if re.search(r"/contact(-me|-us)?/?$", urlsplit(l).path, re.I)
                            and _host(l) == _host(url)), None)
    out["email"] = emails[0] if emails else None
    return out


def enrich(cand: dict, searcher, llm_client, aliases=()) -> dict | None:
    """Look for the person's GitHub profile and personal site, and keep the
    person only if a second page confirms the company or the title."""
    company = cand["company"]
    user = cand.get("github")
    site_urls = [l for l in cand.get("links", []) if _personal_site(l, company)]
    logins = [github_login(l) for l in cand.get("links", [])]
    if searcher is not None:
        for r in searcher.search(f'"{cand["name"]}" "{company}"', 5):
            logins.append(github_login(r["url"]))
            if _personal_site(r["url"], company) and _same_person_in(r, cand["name"]):
                site_urls.append(r["url"])
    confirmed: list[str] = []
    sources = list(cand["sources"])
    if user is None:
        for login in dict.fromkeys(l for l in logins if l):
            u = github_user(login)
            if u and _name_ok(u.get("name")) and _same_person(u["name"], cand["name"]):
                user = u
                break
    contact = {"email": None, "phone": None, "form": None, "github": None, "site": None}
    summary, details = "", {"experience": [], "qualifications": []}
    if user:
        contact["github"] = user.get("html_url")
        if _github_confirms(user, company, aliases):
            confirmed.append("GitHub profile names the company")
            sources.append(user.get("html_url"))
            if companies.shows(str(user.get("bio") or ""), cand["title"]):
                confirmed.append("GitHub profile shows the title")
        if user.get("email") and _EMAIL.fullmatch(str(user["email"])):
            contact["email"] = user["email"]
        summary = " ".join(str(user.get("bio") or "").split())[:300]
        blog = str(user.get("blog") or "").strip()
        if blog and not blog.startswith("http"):
            blog = "https://" + blog
        if _personal_site(blog, company):
            site_urls.insert(0, blog)
    for url in list(dict.fromkeys(site_urls))[:2]:
        site = read_site(url, cand, llm_client, aliases)
        if site is None:
            continue
        contact["site"] = url
        if site["company"]:
            confirmed.append("personal site names the company")
        if site["title"]:
            confirmed.append("personal site shows the title")
        if site["company"] or site["title"]:
            sources.append(url)
        summary = site["summary"] or summary
        details = {"experience": site["experience"], "qualifications": site["qualifications"]}
        for k in ("email", "phone", "form"):
            contact[k] = contact[k] or site[k]
        break
    if not confirmed:
        return None
    return {"name": cand["name"], "title": cand["title"], "company": company,
            "title_assumed": bool(cand.get("title_assumed")),
            "sources": list(dict.fromkeys(s for s in sources if s)),
            "summary": summary, "contact": contact,
            "details": {**details, "confirmed": confirmed, "origin": cand["origin"]},
            # High only when two separate pages agree; several facts on one page
            # are still one page.
            "confidence": "high" if len({c.split()[0] for c in confirmed}) >= 2 else "medium"}


def _same_person_in(result: dict, name: str) -> bool:
    """A search hit counts as this person's own site if its headline or its
    address carries their name."""
    parts = _norm(name).split()
    head = f" {_norm(result.get('title'))} "
    host = re.sub(r"[^a-z0-9]", "", _host(result["url"]))
    return f" {' '.join(parts)} " in head or (parts[0] + parts[-1]) in host or \
        (len(parts[-1]) > 4 and parts[-1] in host and parts[0][0] in host)


# ---- the drafted message ------------------------------------------------------------

def background() -> str:
    """The user's own background, from the master resume, for the draft."""
    r = resume.load()
    lines = []
    if r["contact"].get("name"):
        lines.append("Name: " + r["contact"]["name"])
    for role in r["experience"][:2]:
        lines.append("Role: " + ", ".join(x for x in (role.get("title"), role.get("employer"),
                                                      role.get("start"), role.get("end")) if x))
        lines += ["  - " + b["text"] for b in role["bullets"][:2]]
    for e in r["education"][:1]:
        lines.append("Education: " + ", ".join(x for x in (e.get("degree"), e.get("field"),
                                                           e.get("school")) if x))
    skills = [s["text"] for s in r["skills"].get("technical", [])[:8]]
    if skills:
        lines.append("Skills: " + ", ".join(skills))
    return "\n".join(lines)


def draft(person: dict, llm_client, wanted_title: str, asked: bool = False) -> dict | None:
    """A short message for a person who published an email or contact form.
    Returns None when there is nothing to send it to, or no usable draft.
    asked=True is the "Draft a message" button: the user wants one whatever
    contact details are saved, and LLM errors are raised for the page to show."""
    c = person["contact"]
    channel = "email" if c.get("email") else "form" if c.get("form") else None
    if channel is None and asked:
        channel = "message"
    if channel is None or llm_client is None:
        return None
    role = " at ".join(x for x in (person.get("title"), person.get("company")) if x)
    about = [f"Name: {person['name']}"] + ([f"Title: {role}"] if role else [])
    if person["details"].get("notes"):
        about.append("The sender's own notes about them: " + person["details"]["notes"][:600])
    if person.get("summary"):
        about.append("About: " + person["summary"])
    about += ["- " + x for x in person["details"].get("experience", [])[:4]]
    about += ["- " + x for x in person["details"].get("qualifications", [])[:3]]
    words = int(_cfg().get("draft", {}).get("max_words", 130))
    try:
        d = llm_client.complete(
            DRAFT_SYSTEM.format(words=words),
            "Recipient notes:\n" + "\n".join(about) + "\n\nSender notes:\n" + background() +
            f"\n\nThe sender is looking for work as: {wanted_title}", DRAFT_SCHEMA)
    except llm.LLMError:
        if asked:
            raise
        return None
    text = str(d.get("message") or "").strip()
    if not text or re.search(r"\[[^\]]{2,40}\]", text) or len(text.split()) > words * 2:
        return None
    subject = " ".join(str(d.get("subject") or "").split())[:120]
    return {"channel": channel, "text": (f"Subject: {subject}\n\n" if subject and channel == "email"
                                         else "") + text}


# ---- storage ------------------------------------------------------------------------

def _key(name: str, company: str) -> str:
    return f"{_norm(name)}|{_norm(company)}"


def save(person: dict, message: dict | None = None) -> tuple[int, bool]:
    """Store a person once per name and company. Returns (id, is_new)."""
    key = person.get("key") or _key(person["name"], person["company"])
    now, kind = _now(), person.get("kind", "contact")
    details = {**person["details"], "title_assumed": person.get("title_assumed", False)}
    title, contact = person["title"], dict(person["contact"])
    for k in ("form", "github", "site"):
        contact[k] = _web_link(contact.get(k))
    person = {**person, "sources": [u for u in person["sources"] if _web_link(u)]}
    with db.connect() as con:
        old = con.execute("SELECT * FROM people WHERE dedup_key=?", (key,)).fetchone()
        if old:
            # What the user corrected after their own research always wins over
            # what a later search reads from a page.
            was = json.loads(old["details"] or "{}")
            edited = was.get("edited") or []
            before = json.loads(old["contact_info"] or "{}")
            for k in CONTACT_KEYS:
                if k in edited:
                    contact[k] = before.get(k)
            if "title" in edited:
                title, details["title_assumed"] = old["title"], False
            details.update({k: was[k] for k in ("edited", "notes", "draft_edited") if k in was})
            if details.get("draft_edited"):
                message = None
            con.execute("UPDATE people SET title=?, source_urls=?, summary=?, contact_info=?, "
                        "confidence=?, fetched_at=?, details=?, category=? WHERE id=?",
                        (title, json.dumps(person["sources"]), person["summary"],
                         json.dumps(contact), person["confidence"], now,
                         json.dumps(details), person.get("category"), old["id"]))
            pid, new = old["id"], False
        else:
            pid = con.execute(
                "INSERT INTO people(name, title, company, source_urls, summary, contact_info, "
                "confidence, first_seen, fetched_at, shown_to_user, dedup_key, details, kind, "
                "category) VALUES(?,?,?,?,?,?,?,?,?,0,?,?,?,?)",
                (person["name"], title, person["company"],
                 json.dumps(person["sources"]), person["summary"], json.dumps(contact),
                 person["confidence"], now, now, key, json.dumps(details), kind,
                 person.get("category"))).lastrowid
            new = True
        if message:
            con.execute("DELETE FROM outreach_drafts WHERE person_id=?", (pid,))
            con.execute("INSERT INTO outreach_drafts(person_id, channel, text) VALUES(?,?,?)",
                        (pid, message["channel"], message["text"]))
    return pid, new


def _public(row, con) -> dict:
    d = dict(row)
    d["source_urls"] = json.loads(d["source_urls"] or "[]")
    d["contact"] = json.loads(d.pop("contact_info") or "{}")
    d["details"] = json.loads(d.get("details") or "{}")
    d["shown_to_user"] = bool(d["shown_to_user"])
    d["drafts"] = [dict(x) for x in con.execute(
        "SELECT channel, text FROM outreach_drafts WHERE person_id=? ORDER BY id", (d["id"],))]
    d.pop("dedup_key", None)
    return d


def list_people(view: str = "new", kind: str | None = None) -> list[dict]:
    """new: people not shown before, plus those first found in this session
    (so they stay on Today until the app is closed). history: everyone.
    kind narrows to "contact" (at a target company) or "friend"."""
    where, args = "", []
    if kind in ("contact", "friend"):
        where, args = " AND COALESCE(kind, 'contact')=?", [kind]
    with db.connect() as con:
        if view == "history":
            rows = con.execute("SELECT * FROM people WHERE 1=1" + where +
                               " ORDER BY first_seen DESC, id DESC", args).fetchall()
        else:
            rows = con.execute(
                "SELECT * FROM people WHERE (shown_to_user=0 OR first_seen>=?)" + where +
                " ORDER BY CASE category WHEN 'has_job' THEN 0 WHEN 'looking' THEN 1 ELSE 2 END,"
                " CASE confidence WHEN 'high' THEN 0 ELSE 1 END, id",
                [SESSION_START, *args]).fetchall()
        out = [_public(r, con) for r in rows]
        if view != "history":
            con.execute("UPDATE people SET shown_to_user=1 WHERE shown_to_user=0" + where, args)
    return out


def get(person_id: int) -> dict | None:
    with db.connect() as con:
        row = con.execute("SELECT * FROM people WHERE id=?", (person_id,)).fetchone()
        return _public(row, con) if row else None


# ---- the user's own corrections -------------------------------------------------------

CONTACT_KEYS = ("email", "phone", "form", "github", "site")
_PHONE = re.compile(r"[0-9+()\-. x]{7,40}")


def _clean_field(key: str, value) -> str | None:
    """One edited field, checked. Empty means "remove it"."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"The {key} must be text.")
    v = " ".join(value.split()) if key != "notes" else value.strip()
    if not v:
        return None
    if key == "email":
        if len(v) > 254 or not _EMAIL.fullmatch(v):
            raise ValueError("That does not look like an email address.")
    elif key == "phone":
        if not _PHONE.fullmatch(v) or sum(c.isdigit() for c in v) < 7:
            raise ValueError("A phone number may hold digits, spaces and + ( ) - . only.")
    elif key in ("form", "github", "site"):
        parts = urlsplit(v)
        if parts.scheme not in ("http", "https") or "." not in parts.netloc or len(v) > 500:
            raise ValueError(f"The {key} link must be a full web address starting with "
                             "http:// or https://.")
    elif key in ("title", "company"):
        if len(v) > 160:
            raise ValueError(f"The {key} is too long.")
    elif key == "notes" and len(v) > 4000:
        raise ValueError("Notes can hold up to 4,000 characters.")
    return v


def update(person_id: int, body: dict) -> dict:
    """Save what the user found out themselves. Only the fields present in
    body change; each is remembered as edited so a later search keeps it."""
    if not isinstance(body, dict):
        raise ValueError("That edit is not in the expected shape.")
    with db.connect() as con:
        row = con.execute("SELECT * FROM people WHERE id=?", (person_id,)).fetchone()
        if row is None:
            raise LookupError("Person not found")
        contact = json.loads(row["contact_info"] or "{}")
        details = json.loads(row["details"] or "{}")
        edited = set(details.get("edited") or [])
        title, company = row["title"], row["company"]
        for key in ("title", "company", "notes", *CONTACT_KEYS):
            if key not in body:
                continue
            value = _clean_field(key, body[key])
            if key == "title":
                if value != title:
                    details["title_assumed"] = False
                title = value or ""
            elif key == "company":
                company = value or ""
            elif key == "notes":
                details["notes"] = value or ""
            else:
                contact[key] = value
            edited.add(key)
        details["edited"] = sorted(edited)
        con.execute("UPDATE people SET title=?, company=?, contact_info=?, details=? WHERE id=?",
                    (title, company, json.dumps(contact), json.dumps(details), person_id))
    return get(person_id)


def set_draft(person_id: int, text, edited: bool = True, channel: str | None = None) -> dict:
    """Replace the drafted message with the user's wording (empty removes it)."""
    if text is not None and not isinstance(text, str):
        raise ValueError("The message must be text.")
    text = (text or "").strip()
    if len(text) > 6000:
        raise ValueError("The message can hold up to 6,000 characters.")
    with db.connect() as con:
        row = con.execute("SELECT * FROM people WHERE id=?", (person_id,)).fetchone()
        if row is None:
            raise LookupError("Person not found")
        contact = json.loads(row["contact_info"] or "{}")
        details = json.loads(row["details"] or "{}")
        old = con.execute("SELECT channel FROM outreach_drafts WHERE person_id=?",
                          (person_id,)).fetchone()
        channel = channel or (old["channel"] if old else None) or (
            "email" if contact.get("email") else "form" if contact.get("form") else "message")
        con.execute("DELETE FROM outreach_drafts WHERE person_id=?", (person_id,))
        if text:
            con.execute("INSERT INTO outreach_drafts(person_id, channel, text) VALUES(?,?,?)",
                        (person_id, channel, text))
        details["draft_edited"] = bool(edited and text)
        con.execute("UPDATE people SET details=? WHERE id=?", (json.dumps(details), person_id))
    return get(person_id)


def write_draft(person_id: int, llm_client, wanted_title: str) -> dict:
    """The "Draft a message" button: write a fresh draft from what is saved now,
    including the user's edits and notes."""
    p = get(person_id)
    if p is None:
        raise LookupError("Person not found")
    made = draft({**p, "contact": p["contact"]}, llm_client, wanted_title, asked=True)
    if made is None:
        raise ValueError("The LLM's draft was not usable (it was empty, far too long, or "
                         "left blanks to fill in). Press the button to try again.")
    return set_draft(person_id, made["text"], edited=False, channel=made["channel"])


# ---- the run ------------------------------------------------------------------------

def _checked() -> dict:
    try:
        seen = json.loads(db.get_state("people_checked") or "{}")
    except ValueError:
        return {}
    return {k: v for k, v in seen.items() if isinstance(v, str)} if isinstance(seen, dict) else {}


def _limit(key: str, default: int) -> int:
    try:
        return max(0, int(_cfg().get(key, default)))
    except (TypeError, ValueError):
        return default


def _web_link(url) -> str | None:
    """Only http and https addresses are ever stored or shown as links."""
    if not isinstance(url, str) or len(url) > 600:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    return url if parts.scheme in ("http", "https") and "." in parts.netloc else None


def pick_companies(targets: list[str]) -> list[str]:
    """The next few target companies to look at: those never looked at first,
    in rank order, then the ones looked at longest ago. Each press of Search
    people therefore moves on through the list and comes back round."""
    seen = _checked()
    order = sorted(range(len(targets)), key=lambda i: (seen.get(targets[i].lower(), ""), i))
    return [targets[i] for i in order][:_limit("max_companies_per_run", 3)]


def run(targets: list[str], titles: list[str], searcher, llm_client,
        step=lambda msg: None, note=lambda msg: None) -> int:
    """Look for people at a few target companies. Returns how many new people
    were stored. One company failing never stops the others."""
    cfg = _cfg()
    if cfg.get("enabled", True) is False or not targets or not titles:
        return 0
    if searcher is None:
        note("The people search needs web search to confirm each person on a second page, "
             "and web search is off, so no people were looked for.")
        return 0
    found = 0
    for company in pick_companies(targets):
        step(f"Looking for people at {company}")
        aliases = config.aliases_for(company)
        try:
            cands, page = [], team_page(company, searcher)
            if page and llm_client is not None:
                cands = from_team_page(company, page, llm_client, titles)
            elif page:
                note(f"{company}: its team page needs the LLM to read, and the LLM is unavailable.")
            if not cands:
                cands = from_github_search(company, titles, aliases)
            for cand in cands[:_limit("max_people_per_company", 3)]:
                step(f"Checking {cand['name']} at {company} on a second page")
                person = enrich(cand, searcher, llm_client, aliases)
                if person is None:
                    continue
                _, new = save(person, draft(person, llm_client, titles[0]))
                found += int(new)
        except llm.LLMError as e:
            note(f"{company}: the LLM could not read a page while looking for people ({e}).")
            continue
        except Exception as e:  # noqa: BLE001 - one company must not stop the rest
            note(f"{company}: people could not be looked up ({str(e).splitlines()[0][:120]}).")
            continue
        seen = _checked()
        seen[company.lower()] = _now()
        db.set_state("people_checked", json.dumps(seen))
    return found


# ---- market count (SPEC section 10, step 1) -----------------------------------------

def record_market(count: int) -> None:
    """How many open postings matched the target titles in today's run."""
    try:
        count = max(0, int(count))
    except (TypeError, ValueError, OverflowError):
        return
    today = datetime.now().date().isoformat()
    hist = [h for h in _market_history() if h["date"] != today] + [{"date": today, "count": count}]
    db.set_state("market_counts", json.dumps(hist[-90:]))


def _market_history() -> list[dict]:
    try:
        hist = json.loads(db.get_state("market_counts") or "[]")
    except ValueError:
        return []
    return [{"date": h["date"], "count": h["count"]} for h in (hist if isinstance(hist, list) else [])
            if isinstance(h, dict) and isinstance(h.get("date"), str)
            and re.fullmatch(r"\d{4}-\d{2}-\d{2}", h["date"])
            and isinstance(h.get("count"), int) and not isinstance(h["count"], bool)]


def market() -> dict:
    hist = _market_history()
    if not hist:
        return {"today": None, "previous": None, "history": []}
    last = hist[-1]
    prev = hist[-2] if len(hist) > 1 else None
    return {"today": last, "previous": prev, "history": hist[-14:],
            "change": last["count"] - prev["count"] if prev else None}
