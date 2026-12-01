"""Pure scoring functions (SPEC section 7). No database, network, or model
access here: callers pass in vectors and coordinates. Every score is 0..1000."""
from __future__ import annotations

import math
import re
import unicodedata
from typing import Sequence

COMPONENTS = ("location", "company", "title", "description", "income")


def rank_points(rank: int, cfg: dict) -> int:
    """rank 0 is the most preferred item."""
    rp = cfg["rank_points"]
    return max(rp["top"] - rp["step"] * rank, rp["floor"])


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 3958.7613
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def score_location(job_latlon, is_remote: bool, areas: Sequence[dict], cfg: dict):
    """areas: [{value, rank, lat, lon}]. Returns (score, note)."""
    if not areas:
        return 0, "no preferred areas set"
    if is_remote and cfg["location"]["remote_scores_as_top_area"]:
        top = min(areas, key=lambda a: a["rank"])
        return rank_points(top["rank"], cfg), f"remote: scored as your top area ({top['value']})"
    if not job_latlon or job_latlon[0] is None:
        return 0, "could not place this location on the map"
    best, note = 0.0, "too far from every preferred area"
    for a in areas:
        if a.get("lat") is None:
            continue
        miles = haversine_miles(job_latlon[0], job_latlon[1], a["lat"], a["lon"])
        s = rank_points(a["rank"], cfg) - miles * cfg["location"]["points_per_mile"]
        if s > best:
            best, note = s, f"{miles:.0f} mi from {a['value']} (rank {a['rank'] + 1})"
    return int(round(max(best, 0))), note


_SUFFIXES = r"\b(inc|incorporated|llc|ltd|limited|corp|corporation|co|company|plc|gmbh|holdings|group)\b"


def _fold(s: str | None) -> str:
    """Lower-case, strip accents, keep letters and digits of any script."""
    s = unicodedata.normalize("NFKD", (s or "").lower())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"[^\w]+|_", " ", s)


def normalize_name(s: str | None) -> str:
    """A company name reduced to its comparable words: 'Acme, Inc.' -> 'acme'."""
    s = _fold((s or "").replace("&", " and "))
    s = re.sub(_SUFFIXES, " ", s)
    return re.sub(r"\s+", " ", s).strip()


# Symbols that tell job titles apart and would otherwise be stripped.
_TITLE_SYMBOLS = [(r"c\+\+", " cpp "), (r"c#", " csharp "), (r"f#", " fsharp "),
                  (r"(?<![a-z0-9])\.net\b", " dotnet "), (r"\bnode\.js\b", " nodejs ")]


def normalize_title(s: str | None) -> str:
    """A job title reduced to comparable words. Unlike normalize_name it keeps
    every word ('Group Product Manager' is not 'Product Manager') and keeps
    C, C++ and C# apart."""
    s = (s or "").lower()
    for pat, rep in _TITLE_SYMBOLS:
        s = re.sub(pat, rep, s)
    return re.sub(r"\s+", " ", _fold(s)).strip()


def _contains(hay: list[str], needle: list[str]) -> bool:
    n = len(needle)
    return bool(n) and any(hay[i:i + n] == needle for i in range(len(hay) - n + 1))


def company_matches(posting: str | None, target: str, aliases: Sequence[str] = ()) -> str | None:
    """Is the company on a posting the target company? Names are compared as
    word tokens: the target's words (or an alias's) must appear together in the
    posting's name, so 'Samsung' matches 'Samsung Electronics America' and
    'Apple' does not match 'Applebee's'. Returns the name that matched."""
    p = normalize_name(posting).split()
    if not p:
        return None
    for name in (target, *aliases):
        t = normalize_name(name).split()
        if t and (_contains(p, t) or "".join(p) == "".join(t)):
            return name
    return None


def score_company(company: str | None, targets: Sequence[dict], cfg: dict):
    """targets: [{value, rank, aliases?}]."""
    if not normalize_name(company):
        return 0, "company unknown"
    for t in sorted(targets, key=lambda t: t["rank"]):
        hit = company_matches(company, t["value"], t.get("aliases") or ())
        if hit:
            note = f"target company, rank {t['rank'] + 1}"
            if normalize_name(t["value"]) != normalize_name(company):
                note += f" (posted as \"{company}\", matched to {t['value']})"
            return rank_points(t["rank"], cfg), note
    return 0, "not on your target list"


def cosine(a, b) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return float(dot / (na * nb)) if na and nb else 0.0


def score_title(title_vec, pref_titles: Sequence[dict], cfg: dict):
    """pref_titles: [{value, rank, vec}]. Score = max(similarity x rank points)."""
    if title_vec is None:
        return 0, "job title missing"
    if not pref_titles:
        return 0, "no preferred titles set"
    best, note = 0.0, "no similar preferred title"
    for t in pref_titles:
        sim = min(max(cosine(title_vec, t["vec"]), 0.0), 1.0)
        s = sim * rank_points(t["rank"], cfg)
        if s > best:
            best, note = s, f"{sim:.0%} similar to \"{t['value']}\" (rank {t['rank'] + 1})"
    return int(round(best)), note


def _norm_text(s: str) -> str:
    return " " + re.sub(r"[^a-z0-9+#.]+", " ", (s or "").lower()).strip() + " "


def phrase_overlap(description: str, phrases: Sequence[dict]) -> float:
    """Weighted share (0..1) of key phrases that appear in the description."""
    total = sum(max(p["weight"], 0) for p in phrases)
    if total <= 0:
        return 0.0
    text = _norm_text(description)
    hit = sum(max(p["weight"], 0) for p in phrases
              if _norm_text(p["phrase"]).strip() and _norm_text(p["phrase"]) in text)
    return hit / total


def score_description(desc_vec, example_vecs: Sequence, description: str,
                      phrases: Sequence[dict], cfg: dict):
    if not example_vecs:
        return 0, "no example job descriptions saved"
    if desc_vec is None or not (description or "").strip():
        return 0, "no description text"
    d = cfg["description"]
    sim = max(cosine(desc_vec, v) for v in example_vecs)
    lo, hi = d["similarity_floor"], d["similarity_ceiling"]
    emb = min(max((sim - lo) / (hi - lo), 0.0), 1.0) * 1000
    if not phrases:
        return int(round(emb)), f"similarity {sim:.2f} to your closest example"
    share = d["phrase_share"]
    ov = phrase_overlap(description, phrases)
    score = (1 - share) * emb + share * ov * 1000
    return int(round(score)), (f"similarity {sim:.2f} to your closest example; "
                               f"{ov:.0%} of weighted key phrases present")


def _number(v) -> float | None:
    """A usable positive amount, or None for text, NaN, infinity, zero or less."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and f > 0 else None


def score_income(salary_min, salary_max, threshold, is_estimated: bool, cfg: dict):
    c = cfg["income"]
    vals = [v for v in map(_number, (salary_min, salary_max)) if v]
    if not vals:
        return c["missing_score"], "salary not listed"
    threshold = _number(threshold)
    if not threshold:
        return c["missing_score"], "no threshold income set"
    basis = c.get("salary_basis", "mid")
    salary = {"max": max(vals), "min": min(vals)}.get(basis, sum(vals) / len(vals))
    zero = threshold * c["zero_at_fraction"]
    if salary >= threshold:
        s = 1000.0
    elif salary <= zero:
        s = 0.0
    else:
        s = (salary - zero) / (threshold - zero) * 1000
    note = f"${salary:,.0f} vs threshold ${threshold:,.0f}"
    if is_estimated:
        note += " (salary is an estimate, not the employer's figure)"
    return int(round(s)), note


def total_score(scores: dict, cfg: dict) -> int:
    w = cfg["weights"]
    den = sum(w[c] for c in COMPONENTS)
    return int(round(sum(scores[c] * w[c] for c in COMPONENTS) / den)) if den else 0


def score_job(*, job_latlon, is_remote, company, title_vec, desc_vec, description,
              salary_min, salary_max, salary_is_estimated,
              areas, companies, titles, example_vecs, phrases, threshold, cfg) -> dict:
    parts = {
        "location": score_location(job_latlon, is_remote, areas, cfg),
        "company": score_company(company, companies, cfg),
        "title": score_title(title_vec, titles, cfg),
        "description": score_description(desc_vec, example_vecs, description, phrases, cfg),
        "income": score_income(salary_min, salary_max, threshold, salary_is_estimated, cfg),
    }
    components = {k: {"score": v[0], "note": v[1], "weight": cfg["weights"][k]}
                  for k, v in parts.items()}
    return {"components": components,
            "total": total_score({k: v[0] for k, v in parts.items()}, cfg)}
