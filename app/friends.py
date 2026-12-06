"""Find a friend: people whose background is like the user's, wherever they
work. Those who hold the job the user wants are highlighted; people between
jobs and people working in another field are still listed.

People are found through GitHub's official people search (by title, school,
skills, field and location), and, when a web search key is saved, through web
search for GitHub profiles and personal sites. "Your school" also covers
universities and colleges near your preferred areas and your own school, looked
up on OpenStreetMap. Each person is then looked for on a second page, their own
website, as Search people does: when it names them, its details are added and
the person's confidence rises from low to medium. The LLM is used only to read
personal sites, and every line it returns is checked against the page. Nobody
is contacted. Friends are stored as kind "friend", apart from the people found
at target companies."""
from __future__ import annotations

import json
import math
import re
import time
from urllib.parse import urlsplit

from . import config, embeddings, fetch, geo, llm, people, resume, specs
from .scoring import cosine, haversine_miles
from .sources import company as companies
from .textutil import html_to_text, page_links

SITE_SCHEMA = {
    "type": "object",
    "properties": {"name": {"type": "string"}, "headline": {"type": "string"},
                   "schools": {"type": "array", "items": {"type": "string"}},
                   "location": {"type": "string"}, "summary": {"type": "string"},
                   "experience": {"type": "array", "items": {"type": "string"}},
                   "qualifications": {"type": "array", "items": {"type": "string"}},
                   "email": {"type": "string"}},
    "required": ["name"],
}
SITE_SYSTEM = (
    "You are given the text of a web page that may be one person's own website or "
    "portfolio. If it is not one person's own site (a company page, a list of people, a "
    "job board, an article), return an empty name. Otherwise give their full name exactly "
    "as written, their headline or current job title as written, the schools they "
    "attended, their city, a two-sentence summary of what they do, and their experience "
    "and qualifications as short lines copied closely from the page. Give an email "
    "address only if the page shows one. Use only what the page says; never guess.")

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
    areas = [{"value": a["value"], "lat": a["lat"], "lon": a["lon"]} for a in prefs["areas"]
             if a.get("lat") is not None and a.get("lon") is not None]
    # nearby and anchors are filled in by run(), which may use the network.
    return {"skills": skills, "schools": schools, "fields": fields, "titles": titles,
            "name": r["contact"].get("name") or "", "text": text, "areas": areas,
            "nearby": [], "anchors": []}


def _q(s: str) -> str:
    """Safe to put in a GitHub search: no quotes or operators of its own."""
    return " ".join(re.sub(r'["\\:<>]', " ", s).split())[:80]


def _school(name: str) -> str:
    """The part of a school's name people actually write in a bio:
    "Columbia University, Fu Foundation School of Engineering" -> "Columbia University"."""
    short = re.split(r"[,(\[–—|/]| - | in the city ", name, maxsplit=1, flags=re.I)[0]
    short = re.sub(r"^the\s+", "", short.strip(), flags=re.I)
    return " ".join(_q(short).split()[:6])


def _place(area: str) -> str:
    """An area as people write it in a GitHub profile's location: "NYC" ->
    "New York City", "Austin, TX" -> "Austin"."""
    full = geo.ALIASES.get(geo.clean(area).lower(), geo.clean(area))
    return _q(full.split(",")[0])


# ---- schools near you (OpenStreetMap) ------------------------------------------------

def _float(key: str, default: float) -> float:
    try:
        v = float(_cfg().get(key, default))
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) and v >= 0 else default


def anchors(me: dict) -> list[dict]:
    """The places "near you" is measured from: your preferred areas (already
    on the map) and the schools on your resume."""
    out = [{"label": a["value"], "lat": a["lat"], "lon": a["lon"]} for a in me.get("areas", [])]
    for school in me["schools"][:2]:
        g = geo.geocode(school, restrict=False)
        if g:
            out.append({"label": _school(school), "lat": g[0], "lon": g[1]})
    return out[:_int("max_anchors", 4)]


def _near(lat: float, lon: float, places: list[dict], miles: float):
    best = None
    for a in places:
        d = haversine_miles(lat, lon, a["lat"], a["lon"])
        if d <= miles and (best is None or d < best[1]):
            best = (a["label"], d)
    return best


def nearby_schools(me: dict, places: list[dict]) -> list[dict]:
    """Universities and colleges within nearby_school_miles of any anchor,
    best known first (OpenStreetMap's importance), then nearest, leaving out
    the user's own schools."""
    miles = _float("nearby_school_miles", 40)
    limit = _int("max_nearby_schools", 8)
    if not places or not miles or not limit:
        return _listed()
    found: dict[str, dict] = {}
    for a in places:
        dlat = miles / 69.0
        dlon = miles / (69.0 * max(0.2, math.cos(math.radians(a["lat"]))))
        box = f"{a['lon'] - dlon},{a['lat'] + dlat},{a['lon'] + dlon},{a['lat'] - dlat}"
        for term in ("university", "college"):
            try:
                rows = json.loads(fetch.get(geo.NOMINATIM, {
                    "q": term, "format": "jsonv2", "limit": 25, "viewbox": box, "bounded": 1},
                    respect_robots=False, max_age_s=30 * 86400))
            except Exception:  # noqa: BLE001 - the map service is down or busy: fewer schools
                continue
            for r in rows if isinstance(rows, list) else []:
                if not isinstance(r, dict) or r.get("type") not in ("university", "college"):
                    continue
                name = " ".join(str(r.get("name") or "").split())
                try:
                    lat, lon = float(r["lat"]), float(r["lon"])
                except (KeyError, TypeError, ValueError):
                    continue
                if not name or len(name) > 90 or len(_school(name).split()) < 2:
                    continue
                if any(people.mentions(name, _school(s)) or people.mentions(s, _school(name))
                       for s in me["schools"]):
                    continue                      # one of the user's own schools
                near = _near(lat, lon, places, miles)
                if near is None:
                    continue
                try:
                    weight = float(r.get("importance") or 0)
                except (TypeError, ValueError):
                    weight = 0.0
                key = people._norm(_school(name))
                if key not in found or near[1] < found[key]["miles"]:
                    found[key] = {"name": name, "near": near[0], "miles": round(near[1]),
                                  "_w": weight if math.isfinite(weight) else 0.0}
    ranked = sorted(found.values(), key=lambda x: (-x["_w"], x["miles"]))[:limit]
    return _listed() + [{k: v for k, v in x.items() if k != "_w"} for x in ranked
                        if people._norm(_school(x["name"])) not in {people._norm(_school(l["name"])) for l in _listed()}]


def _listed() -> list[dict]:
    """Schools named by hand under friends.nearby_schools in people.yaml."""
    names = _cfg().get("nearby_schools") or []
    return [{"name": " ".join(n.split())[:90], "near": "", "miles": None}
            for n in names if isinstance(n, str) and n.strip()][:20]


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
    # Schools near you and people who live in your areas, woven in so the
    # query limit keeps some of each.
    extra: list[tuple[str, str]] = []
    nearby = [_school(n["name"]) for n in me.get("nearby", [])][:3]
    places = list(dict.fromkeys(p for p in (_place(a["value"]) for a in me.get("areas", [])) if p))[:2]
    word = last or (plain[0] if plain else "")
    for i in range(3):
        if i < len(nearby):
            extra.append((f'"{nearby[i]}" {word}'.strip(), f'"{nearby[i]}"'))
        if i < len(places) and word:
            extra.append((f'{word} location:"{places[i]}"', f'location:"{places[i]}"'))
    out = [q for pair in zip(out, extra) for q in pair] + out[len(extra):] + extra[len(out):]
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
        if people.mentions(about, school) or people.mentions(about, _school(school)):
            reasons.append(f"same school: {school}")
    if not any(r.startswith("same school") for r in reasons):
        for n in me.get("nearby", []):
            if people.mentions(about, n["name"]) or people.mentions(about, _school(n["name"])):
                where = f" ({n['miles']} mi from {n['near']})" if n.get("near") else ""
                reasons.append(f"school near you: {n['name']}{where}")
                break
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
    if user.get("login"):
        link = link if isinstance(link, str) and link.startswith("https://github.com/") \
            else f"https://github.com/{user.get('login')}"
    else:
        link = None                       # found through their own website only
    blog = str(user.get("blog") or "").strip() if isinstance(user.get("blog"), str) else ""
    if blog and not blog.lower().startswith(("http://", "https://")):
        blog = "https://" + blog
    site = blog if people._personal_site(blog, found["company"] or "") else None
    email = user.get("email") if isinstance(user.get("email"), str) and \
        people._EMAIL.fullmatch(user["email"]) else None
    bio = " ".join(str(user.get("bio") or "").split())[:400]
    key = f"friend|{str(user['login']).lower()}" if user.get("login") else \
        f"friend|site|{people._host(site or '')}"
    return {"kind": "friend", "key": key,
            "category": found["category"], "name": " ".join(user["name"].split()),
            "title": found["title"], "company": found["company"], "title_assumed": False,
            "sources": [x for x in (link, site if not link else None) if x], "summary": bio,
            "contact": {"email": email, "phone": None, "form": None, "github": link, "site": site},
            "details": {"experience": [], "qualifications": [], "confirmed": found["reasons"],
                        "origin": "friend", "looking": found["looking"], "match": found["match"],
                        "location": " ".join(str(user.get("location") or "").split())[:80]},
            "confidence": "low"}


# ---- the web: more GitHub profiles, and personal sites ------------------------------

def _github_io_login(url: str) -> str | None:
    host = people._host(url)
    if host.endswith(".github.io") and host.count(".") == 2:
        login = host.split(".")[0]
        return login if re.fullmatch(r"[A-Za-z0-9-]{1,39}", login) else None
    return None


def web_queries(me: dict) -> list[str]:
    title = _q(me["titles"][0]) if me["titles"] else ""
    if not title:
        return []
    schools = [_school(s) for s in me["schools"][:1]] + [_school(n["name"]) for n in me.get("nearby", [])[:2]]
    out = [f'"{title}" "{s}" github' for s in schools]
    out += [f'"{title}" "{_place(a["value"])}" portfolio' for a in me.get("areas", [])[:2]]
    if not out:
        out.append(f'"{title}" portfolio "about me"')
    return list(dict.fromkeys(out))[:_int("max_web_queries", 4)]


def web_finds(me: dict, searcher, step) -> tuple[list[str], list[str]]:
    """GitHub logins and personal-site addresses that web search turns up."""
    logins, sites = [], []
    skip = config.people().get("not_personal_sites", [])
    for q in web_queries(me):
        step(f"Searching the web for people like you: {q}")
        try:
            hits = searcher.search(q, 10)
        except Exception:  # noqa: BLE001 - one failed search must not stop the rest
            continue
        for h in hits:
            url = h.get("url") if isinstance(h, dict) else None
            if not people._web_link(url):
                continue
            login = people.github_login(url) or _github_io_login(url)
            if login:
                logins.append(login)
            elif not companies.blocked(url) and not people._in_domains(url, skip) and \
                    not re.search(r"/(jobs?|careers?|search|tag|category|list)\b", urlsplit(url).path, re.I):
                sites.append(url)
    return list(dict.fromkeys(logins)), list(dict.fromkeys(sites))


def _on_page(line: str, plain: str, words: set[str]) -> bool:
    n = people._norm(line)
    return bool(n) and (f" {n} " in f" {plain} " or people._supported(line, words))


def read_person_site(url: str, llm_client) -> dict | None:
    """A personal site found by web search, read into the same shape as a
    GitHub profile. None unless it is one named person's own page; every line
    kept appears on the page."""
    try:
        html = fetch.get(url, max_age_s=7 * 86400)
    except Exception:  # noqa: BLE001
        return None
    text = html_to_text(html)
    plain, words = people._norm(text), set(people._norm(text).split())
    try:
        d = llm_client.complete(SITE_SYSTEM, "Web page:\n\n" +
                                html_to_text(html, links=True, base=url)[:12000], SITE_SCHEMA)
    except llm.LLMError:
        return None
    name = " ".join(str(d.get("name") or "").split())
    if not people._name_ok(name) or f" {people._norm(name)} " not in f" {plain} ":
        return None
    keep = lambda v: " ".join(str(v or "").split())[:200] if _on_page(str(v or ""), plain, words) else ""
    headline = keep(d.get("headline"))
    schools = [keep(x) for x in (d.get("schools") or []) if isinstance(x, str)]
    schools = [x for x in schools if x][:4]
    summary = keep(d.get("summary"))
    email = str(d.get("email") or "").strip()
    gh = next((l for l in page_links(html, url) if people.github_login(l)), None)
    return {"login": None, "name": name, "html_url": None, "blog": url,
            "bio": ". ".join(x for x in (headline, *schools, summary) if x),
            "company": "", "location": keep(d.get("location")),
            "email": email if email and email.lower() in html.lower() else None,
            "_github": gh,
            "_details": {k: [" ".join(str(x).split())[:200] for x in (d.get(k) or [])
                             if isinstance(x, str) and people._supported(x, words)][:6]
                         for k in ("experience", "qualifications")}}


def second_page(person: dict, searcher, llm_client, budget: dict, step) -> dict:
    """Look for the person's own website, as Search people does, and add what
    it confirms. The person is kept either way; a site that names them raises
    confidence from low to medium."""
    site = person["contact"].get("site")
    if not site and searcher is not None and budget["web"] > 0:
        budget["web"] -= 1
        hint = person["company"] or (person["title"].split()[-1] if person["title"] else "")
        step(f"Looking for {person['name']}'s own website")
        try:
            for r in searcher.search(f'"{person["name"]}" {_q(hint)}'.strip(), 5):
                if people._personal_site(r.get("url"), person["company"] or "") and \
                        people._same_person_in(r, person["name"]):
                    site = r["url"]
                    break
        except Exception:  # noqa: BLE001
            site = None
    if not site or budget["sites"] <= 0:
        return person
    budget["sites"] -= 1
    step(f"Reading {person['name']}'s website")
    read = people.read_site(site, {"name": person["name"], "company": person["company"] or "",
                                   "title": person["title"] or "", "title_assumed": True},
                            llm_client)
    if read is None:
        return person
    c = person["contact"]
    for k in ("email", "phone", "form"):
        c[k] = c[k] or read[k]
    c["site"] = site
    det = person["details"]
    det["experience"] = read["experience"] or det["experience"]
    det["qualifications"] = read["qualifications"] or det["qualifications"]
    det["confirmed"] = det["confirmed"] + ["their own website names them"]
    person["summary"] = read["summary"] or person["summary"]
    person["sources"] = list(dict.fromkeys([*person["sources"], site]))
    person["confidence"] = "medium"
    return person


def _lives_near(user: dict, me: dict) -> str | None:
    loc = str(user.get("location") or "").strip()
    if not loc or not me.get("anchors"):
        return None
    g = geo.geocode(loc, restrict=False)
    near = g and _near(g[0], g[1], me["anchors"], _float("nearby_school_miles", 40))
    return f"lives near {near[0]}" if near else None


def run(step=lambda msg: None, note=lambda msg: None, searcher=None, llm_client=None) -> int:
    """Search, read each profile once, keep those sharing something with the
    user, then look for each one's own website. Returns how many new people
    were stored."""
    me = profile_of_user()
    if not queries(me) and not me.get("areas"):
        note("Find a friend needs your master resume (schools or skills) or a job title in "
             "Edit specs to know who is like you.")
        return 0
    step("Looking up schools near your areas")
    me["anchors"] = anchors(me)
    me["nearby"] = nearby_schools(me, me["anchors"]) if _int("max_nearby_schools", 8) else _listed()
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
    sites: list[str] = []
    if searcher is not None:
        web_logins, sites = web_finds(me, searcher, step)
        found_by.append(web_logins)
    else:
        step("Web search is off (no search key), so only GitHub is searched")
    use_llm = llm_client is not None and _cfg().get("use_llm", True) is not False
    # Take one from each search in turn, so the profile limit is shared between
    # people with your title, people from schools near you and people with your skills.
    logins = [l.lower() for rank in range(max(map(len, found_by), default=0))
              for hits in found_by if rank < len(hits) for l in [hits[rank]]]
    logins = list(dict.fromkeys(logins))[:_int("max_profiles", 40)]
    if not logins and not (sites and use_llm):
        note("GitHub returned nobody for those searches. It limits how many searches a "
             "minute it answers; try again in a little while.")
        return 0
    # A personal site is still checked for the person's name without the LLM;
    # the LLM only adds their experience from it.
    budget = {"web": _int("max_web_lookups", 6) if searcher is not None else 0,
              "sites": _int("max_site_reads", 6)}
    reader = llm_client if use_llm else None
    new = read = 0
    kept: list[tuple[dict, dict]] = []
    for n, login in enumerate(logins, 1):
        step(f"Reading profile {n} of {len(logins)}")
        user = people.github_user(login)
        if user is None:
            continue
        read += 1
        found = assess(user, me)
        if found is not None:
            kept.append((user, found))
    for url in sites[:_int("max_site_reads", 6)] if use_llm else []:
        step(f"Reading a personal site: {people._host(url)}")
        user = read_person_site(url, llm_client)
        if user is None:
            continue
        found = assess(user, me)
        if found is not None:
            kept.append((user, found))
    if not read and not kept:
        note("GitHub would not show any profiles just now (it allows about 60 an hour "
             "without a token). Try again later, or add a GitHub token in Settings.")
        return 0
    for user, found in kept:
        if not user.get("login") and not people._personal_site(user.get("blog") or "", ""):
            continue
        near = _lives_near(user, me)
        if near and found["reasons"]:
            found["reasons"].append(near)
        person = to_person(user, found)
        if user.get("_details"):                      # found through their own site
            person["details"].update(user["_details"])
            gh = user.get("_github")
            ghu = people.github_user(people.github_login(gh)) if gh else None
            if ghu and people._name_ok(ghu.get("name")) and people._same_person(ghu["name"], person["name"]):
                person["contact"]["github"] = ghu.get("html_url") or gh
                person["sources"] = list(dict.fromkeys([*person["sources"], person["contact"]["github"]]))
                person["details"]["confirmed"] = person["details"]["confirmed"] + ["their GitHub profile has the same name"]
                person["confidence"] = "medium"
        else:
            person = second_page(person, searcher, reader, budget, step)
        new += int(people.save(person)[1])
    return new
