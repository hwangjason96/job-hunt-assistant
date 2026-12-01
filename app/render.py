"""Resume JSON -> PDF, and -> HTML for the editor's on-screen page.

PDFs are typeset with LaTeX (latex.py) when it is installed. Without it they
are drawn from the HTML template by WeasyPrint, which needs the Pango library.
The HTML template is styled to look like the LaTeX page, so the editor shows
close to what gets printed. Nothing here touches the network."""
from __future__ import annotations

import os
import re
import sys
from functools import lru_cache
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import config, latex

TEMPLATES = Path(__file__).resolve().parent / "templates"
SECTIONS = ("experience", "projects", "skills", "education", "activities", "certifications")
SKILL_LABELS = (("technical", "Technical"), ("languages", "Spoken languages"),
                ("professional", "Professional"))


class RenderError(Exception):
    """A problem worth showing to the user in plain language."""


@lru_cache(maxsize=1)
def _env() -> Environment:
    return Environment(loader=FileSystemLoader(TEMPLATES),
                       autoescape=select_autoescape(["html"]),
                       trim_blocks=True, lstrip_blocks=True)


def _dates(e: dict) -> str:
    return " – ".join(x for x in (e.get("start"), e.get("end")) if x)


def view(content: dict) -> dict:
    """What the template prints: the same resume with hidden lines left out."""
    c = content.get("contact") or {}
    shown = lambda items: [x for x in items or [] if not x.get("hidden")]  # noqa: E731
    experience = []
    for e in shown(content.get("experience")):
        # A role saved with the same text as title and employer prints it once.
        employer = "" if e.get("employer") == e.get("title") else e.get("employer")
        experience.append({**e, "employer": employer, "dates": _dates(e),
                           "bullets": shown(e.get("bullets"))})
    education = []
    for e in shown(content.get("education")):
        # The school leads; the degree and major sit under it.
        degree, field = e.get("degree") or "", e.get("field") or ""
        # "B.S. Computer Science", but "Bachelor of Science, Computer Science"
        study = (" " if 0 < len(degree) <= 6 else ", ").join(x for x in (degree, field) if x)
        headline = e.get("school") or study
        gpa = re.sub(r"(?i)gpa|:", "", e.get("gpa") or "").strip()
        education.append({**e, "dates": _dates(e), "headline": headline,
                          "gpa_line": f"GPA: {gpa}" if gpa else "",
                          "study": study if e.get("school") else "",
                          "coursework": shown(e.get("coursework"))})
    projects = [{**p, "dates": _dates(p), "bullets": shown(p.get("bullets")),
                 # beside the name on the right: the course it was for, then its dates
                 "aside": ", ".join(x for x in (p.get("context"), _dates(p)) if x)}
                for p in shown(content.get("projects"))]
    skills = []
    for cat, label in SKILL_LABELS:
        items = shown((content.get("skills") or {}).get(cat))
        if items:
            skills.append((label, items))
    order = [s for s in content.get("section_order") or [] if s in SECTIONS]
    order += [s for s in SECTIONS if s not in order]
    return {
        "contact": c,
        "contact_line": [x for x in (c.get("location"), c.get("phone"), c.get("email"),
                                     *(c.get("links") or [])) if x],
        "section_order": order, "experience": experience, "skills": skills,
        "education": education, "projects": projects,
        "activities": shown(content.get("activities")),
        "certifications": shown(content.get("certifications")),
    }


def render_html(content: dict, fonts_url: str | None = None) -> str:
    """fonts_url: where the page can load the LaTeX typeface from (the editor
    passes it so the on-screen page matches the PDF)."""
    page = config.tailoring()["page"]
    return _env().get_template("resume.html").render(r=view(content), page=page,
                                                     fonts_url=fonts_url)


def engine() -> str:
    """'latex' or 'html': what PDFs are made with. config page.engine may force
    one; 'auto' uses LaTeX when it is installed."""
    want = os.environ.get("JHA_PDF_ENGINE") or str(config.tailoring()["page"].get("engine") or "auto")
    if want in ("latex", "html"):
        return want
    return "latex" if latex.available() else "html"


def _latex(content: dict):
    """(pdf bytes, pages) from LaTeX, or None when the HTML writer should be
    used instead: LaTeX is not the engine, or it failed and may be stood in for."""
    if engine() != "latex":
        return None
    try:
        return latex.build(view(content))
    except latex.LatexError as e:
        forced = (os.environ.get("JHA_PDF_ENGINE") or
                  config.tailoring()["page"].get("engine")) == "latex"
        if forced:
            raise RenderError(f"{e} Install it with: brew install --cask basictex "
                              "(or set page.engine to html in config/tailoring.yaml).")
        return None


def _weasyprint():
    if sys.platform == "darwin":
        # Homebrew's libraries are not on the default search path.
        have = os.environ.get("DYLD_FALLBACK_LIBRARY_PATH", "")
        extra = [p for p in ("/opt/homebrew/lib", "/usr/local/lib")
                 if os.path.isdir(p) and p not in have.split(":")]
        if extra:
            os.environ["DYLD_FALLBACK_LIBRARY_PATH"] = ":".join(extra + ([have] if have else []))
    try:
        import weasyprint
        return weasyprint
    except Exception:  # noqa: BLE001 - ImportError or a missing system library
        raise RenderError(
            "The PDF writer could not start because the Pango text library is missing. "
            "Run ./install.sh again (it offers to install it), or run: brew install pango")


def _document(content: dict):
    return _weasyprint().HTML(string=render_html(content)).render()


def page_count(content: dict) -> int:
    made = _latex(content)
    return made[1] if made else len(_document(content).pages)


def write_pdf(content: dict, path: Path) -> int:
    """Write the PDF and return how many pages it has."""
    made = _latex(content)
    if made:
        Path(path).write_bytes(made[0])
        return made[1]
    doc = _document(content)
    doc.write_pdf(str(path))
    return len(doc.pages)
