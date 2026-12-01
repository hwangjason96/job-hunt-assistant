"""Do you qualify for a posting?

Three things are read, in code, from your master resume and from each posting:
education level, years of experience, and skills. Your side is worked out once
and saved (app_state "qualifications"); it is refreshed when the resume or the
preferred titles change, and you can override the education level and the years
in Edit specs. Each posting gets a match from 0 to 1 per category; the weighted
sum (education weighs most, see config/qualifications.yaml) decides which of
the two lists on the Today page it appears in.

Only what a posting requires counts. Lines under "Preferred", "Nice to have",
"Bonus" and sentences saying "is a plus" are left out."""
from __future__ import annotations

import json
import re
from datetime import date

from . import config, db, embeddings, resume, specs

LEVELS = ["Not stated", "High school", "Associate degree", "Bachelor's degree",
          "Master's degree", "Doctorate"]

_NOT_SOFTWARE = r"(?!\s+(?:Office|Word|Excel|Windows|Teams|SQL|Access|Project|Azure|Dynamics|Outlook))"
_DEGREES = [
    (5, re.compile(r"\bPh\.?\s?D\b|\bdoctorate\b|\bdoctoral\b", re.I)),
    (4, re.compile(r"\bmaster['’]?s\b|\bmaster\s+of\s+(?:science|engineering|arts|business)\b"
                   r"|(?<!under)\bgraduate\s+degree\b|\badvanced\s+degree\b", re.I)),
    (4, re.compile(r"(?<![A-Za-z])(?:M\.S\.|MS|M\.Sc\.?|MSc|MBA|M\.Eng\.?|MEng)(?![A-Za-z])" + _NOT_SOFTWARE)),
    (3, re.compile(r"\bbachelor['’]?s?\b|\bundergraduate\s+degree\b|\bcollege\s+degree\b"
                   r"|\buniversity\s+degree\b|\b(?:4|four)[- ]year\s+degree\b", re.I)),
    (3, re.compile(r"(?<![A-Za-z])(?:B\.S\.|BS|B\.Sc\.?|BSc|B\.A\.|BA|B\.Eng\.?|BEng|BSEE|BSCS|BSCE|BSME)(?![A-Za-z])")),
    (2, re.compile(r"\bassociate['’]?s?\s+degree\b|\bassociate\s+of\s+(?:science|arts)\b", re.I)),
    (1, re.compile(r"\bhigh\s+school\b|\bGED\b", re.I)),
]

_PREFERRED = re.compile(
    r"\b(?:preferred|preferably|nice[- ]to[- ]haves?|bonus(?:es)?|(?:is|are|be|as)\s+a\s+(?:big\s+|strong\s+|huge\s+)?plus"
    r"|a\s+plus\b|pluses|desired|desirable|ideally|good[- ]to[- ]have|not\s+required|optional"
    r"|extra\s+credit|would\s+be\s+(?:great|nice|helpful))\b", re.I)
_HEADING_WORDS = re.compile(
    r"qualif|require|responsib|skills|experience|about|what\s+you|who\s+you|benefit|education"
    r"|preferred|bonus|nice|plus|desired|must|duties|overview|summary|we\s+offer|compensation", re.I)

_WORD_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
             "eight": 8, "nine": 9, "ten": 10}
_N = r"(\d{1,2}|" + "|".join(_WORD_NUM) + r")"
_YEARS = re.compile(r"(?<![\d.$,])" + _N + r"\s*\+?\s*(?:(?:-|–|—|to)\s*" + _N +
                    r"\s*\+?\s*)?(?:years?|yrs?)\b", re.I)
_ABOUT_EXPERIENCE = re.compile(r"experience|\bexp\b|background|track record|professional|industry"
                               r"|years?\s+(?:of|in|with|as)\b|years?['’]", re.I)

_MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}


# ---- reading text -----------------------------------------------------------------

def split_requirements(text: str) -> tuple[str, str]:
    """(required, preferred) parts of a posting, as text."""
    required, preferred, mode = [], [], "required"
    for line in (text or "").splitlines():
        s = line.strip()
        if not s:
            continue
        bare = s.lstrip("-•*·●○■ ").strip()
        words = bare.rstrip(":").split()
        is_heading = len(bare) <= 70 and not re.search(r"\d", bare) and (
            bare.endswith(":") or (len(words) <= 6 and _HEADING_WORDS.search(bare)
                                   and (bare.isupper() or bare.istitle() or s == bare)
                                   and not re.search(r"[.,;]", bare)))
        if is_heading:
            mode = "preferred" if _PREFERRED.search(bare) else "required"
            continue
        for sentence in re.split(r"(?<=[.!?;])\s+", s):
            (preferred if mode == "preferred" or _PREFERRED.search(sentence)
             else required).append(sentence)
    return "\n".join(required), "\n".join(preferred)


def degree_levels(text: str) -> set[int]:
    return {level for level, rx in _DEGREES if rx.search(text or "")}


def _num(s: str) -> int:
    return _WORD_NUM.get(s.lower()) or int(s)


def years_asked(required_text: str) -> int | None:
    """The most years any requirement asks for ("3-5 years" counts as 3)."""
    found = []
    for sentence in re.split(r"(?<=[.!?;])\s+|\n", required_text or ""):
        if not _ABOUT_EXPERIENCE.search(sentence):
            continue
        for m in _YEARS.finditer(sentence):
            n = _num(m.group(1))
            if n <= 25:
                found.append(n)
    return max(found) if found else None


def title_years(title: str, cfg: dict) -> int | None:
    """Years implied by the job title alone: 0 for a new-graduate title,
    5 for "Senior", and so on (config). None when the title says nothing."""
    t = " " + re.sub(r"[^a-z0-9]+", " ", (title or "").lower()) + " "
    e = cfg["experience"]
    if any(" " + re.sub(r"[^a-z0-9]+", " ", w.lower()).strip() + " " in t
           for w in e.get("new_grad_titles") or []):
        return 0
    hits = [y for w, y in (e.get("title_years") or {}).items() if f" {w} " in t]
    return max(hits) if hits else None


class Skills:
    """Finds named skills in text. Built from the list in the config file plus
    the skills on the resume."""

    def __init__(self, table: dict, extra: list[str] = ()):
        self.entries: list[tuple[str, list[re.Pattern]]] = []
        for name, aliases in (table or {}).items():
            self.entries.append((str(name), [self._rx(str(a)) for a in [name, *(aliases or [])]]))
        for text in extra:      # a resume skill the list does not know becomes its own entry
            text = text.strip().rstrip(".")
            if text and not self.find(text):
                self.entries.append((text, [self._rx(text)]))

    @staticmethod
    def _rx(alias: str) -> re.Pattern:
        exact = " " not in alias and alias != alias.lower()
        one = len(alias) == 1       # "C" and "R": not the letters in "R&D" or "C-suite"
        return re.compile(r"(?<![A-Za-z0-9+#" + ("&-" if one else "") + "])" + re.escape(alias)
                          + r"(?![A-Za-z0-9+#])" + (r"(?![-&][A-Za-z])" if one else ""),
                          0 if exact else re.I)

    def find(self, text: str) -> list[str]:
        text = text or ""
        return [name for name, rxs in self.entries if any(rx.search(text) for rx in rxs)]


# ---- your side ----------------------------------------------------------------------

def _month(text: str, default_month: int) -> tuple[int, int] | None:
    t = (text or "").lower()
    if re.search(r"present|current|now|ongoing", t):
        today = date.today()
        return today.year, today.month
    y = re.search(r"(19|20)\d{2}", t)
    if not y:
        return None
    m = next((n for name, n in _MONTHS.items() if name in t), default_month)
    return int(y.group()), m


def _months(start: str, end: str) -> set[tuple[int, int]]:
    a, b = _month(start, 1), _month(end, 12)
    if not a:
        return set()
    b = b or a
    out, (y, m) = set(), a
    while (y, m) <= b and len(out) < 720:
        out.add((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _finished(end: str) -> bool:
    e = _month(end, 12)
    today = date.today()
    return bool(e) and not re.search(r"present|current|now|ongoing|expected", (end or "").lower()) \
        and e <= (today.year, today.month)


def _education_level(r: dict, cfg: dict) -> tuple[int, str]:
    """Highest level on the resume and the entry it came from. An entry that
    names a university or college but no degree is taken as a bachelor's."""
    in_progress_counts = cfg["education"].get("count_degree_in_progress", True)
    best, source = 0, ""
    for e in r["education"]:
        if not in_progress_counts and not _finished(e["end"]):
            continue
        stated = degree_levels(f"{e['degree']} {e['field']}")
        school = e["school"].lower()
        if stated:
            level = max(stated)
        elif "community college" in school:
            level = 2
        elif re.search(r"universit|college|institute|polytechnic", school):
            level = 3
        elif "high school" in school:
            level = 1
        else:
            level = 0
        if level > best:
            best, source = level, e["school"].split(",")[0]
    return best, source


def _relevant(title: str, titles: list[str], minimum: float) -> bool:
    if not titles:
        return True
    try:
        v = embeddings.embed_short(title)
        return max(sum(a * b for a, b in zip(v, embeddings.embed_short(t))) for t in titles) >= minimum
    except Exception:  # noqa: BLE001 - no embedding model yet: count nothing as relevant
        return False


def _resume_text(r: dict) -> str:
    parts = [b["text"] for e in r["experience"] for b in e["bullets"]]
    parts += [s["text"] for cat in ("technical", "professional") for s in r["skills"][cat]]
    parts += [f"{e['degree']} {e['field']} {e['details']}" for e in r["education"]]
    parts += [c["text"] for e in r["education"] for c in e["coursework"]]
    parts += [x for p in r["projects"] for x in [p["name"], *(b["text"] for b in p["bullets"])]]
    parts += [a["text"] for a in r["activities"]]
    parts += [e["name"] for e in r["certifications"]]
    return "\n".join(parts)


def skills_finder(r: dict | None = None, cfg: dict | None = None) -> Skills:
    r = r or resume.load()
    cfg = cfg or config.qualifications()
    listed = [s["text"] for cat in ("technical", "professional") for s in r["skills"][cat]]
    return Skills(cfg.get("skills") or {}, listed)


def compute() -> dict:
    """Your education level, relevant years and skills, read from the resume."""
    cfg, r = config.qualifications(), resume.load()
    level, school = _education_level(r, cfg)
    titles = [t["value"] for t in specs.get_preferences()["titles"]]
    minimum = cfg["experience"]["relevant_title_similarity"]
    relevant, every, roles = set(), set(), []
    for e in r["experience"]:
        months = _months(e["start"], e["end"])
        counts = _relevant(e["title"], titles, minimum)
        every |= months
        if counts:
            relevant |= months
        roles.append({"title": e["title"], "months": len(months), "counts": counts})
    return {"education_level": level, "education_source": school,
            "years": round(len(relevant) / 12, 1), "years_all_roles": round(len(every) / 12, 1),
            "roles": roles, "skills": skills_finder(r, cfg).find(_resume_text(r))}


def _saved() -> dict:
    try:
        return json.loads(db.get_state("qualifications") or "{}")
    except ValueError:
        return {}


def refresh() -> dict:
    """Recompute from the resume, keeping what you set by hand."""
    saved = _saved()
    out = {"computed": compute(), "overrides": saved.get("overrides") or {}}
    db.set_state("qualifications", json.dumps(out))
    return profile()


def profile() -> dict:
    """The saved values in use: yours by hand where set, otherwise computed."""
    saved = _saved()
    if "computed" not in saved:
        saved = {"computed": compute(), "overrides": {}}
        db.set_state("qualifications", json.dumps(saved))
    c, o = saved["computed"], saved.get("overrides") or {}
    level = o["education_level"] if o.get("education_level") is not None else c["education_level"]
    years = o["years"] if o.get("years") is not None else c["years"]
    return {"education_level": level, "education_label": LEVELS[level], "years": years,
            "skills": c["skills"], "computed": c, "overrides": o}


def set_overrides(education_level=None, years=None) -> dict:
    """None clears an override and goes back to what the resume says."""
    o = {}
    if education_level is not None:
        if isinstance(education_level, bool) or education_level not in range(len(LEVELS)):
            raise ValueError("Choose an education level from the list.")
        o["education_level"] = int(education_level)
    if years is not None:
        if isinstance(years, bool) or not isinstance(years, (int, float)) or not 0 <= years <= 60:
            raise ValueError("Years of experience must be a number from 0 to 60.")
        o["years"] = round(float(years), 1)
    saved = _saved()
    db.set_state("qualifications", json.dumps({"computed": saved.get("computed") or compute(),
                                               "overrides": o}))
    return profile()


# ---- a posting against you ------------------------------------------------------------

def evaluate(title: str, description: str, mine: dict, finder: Skills, cfg: dict) -> dict:
    required, _ = split_requirements(description or "")
    w, e = cfg["weights"], cfg["experience"]
    gaps = []

    levels = degree_levels(required)
    edu_asked = min(levels) if levels else None      # "BS or MS" is met by a BS
    edu_ok = edu_asked is None or mine["education_level"] >= edu_asked
    if not edu_ok:
        gaps.append(f"asks for a {LEVELS[edu_asked].lower()}")

    from_text, from_title = years_asked(required), title_years(title, cfg)
    if from_title == 0:
        yrs_asked = 0                                 # a new-graduate posting
    else:
        yrs_asked = max((x for x in (from_text, from_title) if x is not None), default=None)
    have = max(mine["years"], e["new_grad_grace_years"])
    if yrs_asked is None or yrs_asked <= have:
        exp_match = 1.0
    else:
        exp_match = max(0.0, 1 - (yrs_asked - have) / e["gap_zero_at_years"])
        gaps.append(f"asks for {yrs_asked}+ years" +
                    (" (from the job title)" if from_text is None or from_text < yrs_asked else ""))

    asked = finder.find(required)
    mine_set = set(mine["skills"])
    missing = [s for s in asked if s not in mine_set]
    judged = len(asked) >= cfg.get("min_skills_to_judge", 1)
    skill_match = (len(asked) - len(missing)) / len(asked) if judged else 1.0
    if missing and judged:
        shown = ", ".join(missing[:4]) + ("…" if len(missing) > 4 else "")
        gaps.append(f"missing {len(missing)} of {len(asked)} skills: {shown}")

    total = w["education"] + w["skills"] + w["experience"]
    score = (w["education"] * (1.0 if edu_ok else 0.0) + w["skills"] * skill_match
             + w["experience"] * exp_match) / total
    return {
        "qualifies": score + 1e-9 >= cfg["qualify_at"], "score": round(score, 2),
        "line": cfg["qualify_at"], "gaps": gaps,
        "found_requirements": bool(levels or from_text is not None or asked),
        "education": {"asked": edu_asked, "asked_label": LEVELS[edu_asked] if edu_asked else None,
                      "yours": mine["education_level"], "yours_label": LEVELS[mine["education_level"]],
                      "match": 1.0 if edu_ok else 0.0},
        "experience": {"asked": yrs_asked, "yours": mine["years"], "match": round(exp_match, 2),
                       "from_title": from_title is not None and yrs_asked == from_title
                       and (from_text is None or from_text < from_title or from_title == 0)},
        "skills": {"asked": asked, "missing": missing, "match": round(skill_match, 2)},
    }


def context() -> dict:
    """Everything evaluate() needs, gathered once for many postings."""
    return {"mine": profile(), "finder": skills_finder(), "cfg": config.qualifications()}


def for_job(title: str, description: str, ctx: dict | None = None) -> dict:
    ctx = ctx or context()
    return evaluate(title, description, ctx["mine"], ctx["finder"], ctx["cfg"])
