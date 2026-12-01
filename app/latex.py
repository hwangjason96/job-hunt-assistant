"""Resume JSON -> LaTeX -> PDF.

The LLM never writes LaTeX. It chooses and rewords lines, each tied to a
master-resume item and checked in code (tailor.py); this module typesets the
result. Keeping the two apart is what lets every printed line be traced to its
source, and it means a stray brace from a small local model can never break a
resume. The look lives in templates/resume_preamble.tex, which can be edited.

Text is escaped here, the compiler runs with shell escape off, and nothing
touches the network."""
from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import config

PREAMBLE = Path(__file__).resolve().parent / "templates" / "resume_preamble.tex"
ENGINES = ("pdflatex", "xelatex")      # xelatex is the fallback for unusual characters
_DIRS = ("/Library/TeX/texbin", "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin")
PAPER = {"letter": "letterpaper", "a4": "a4paper"}

_SPECIAL = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#",
            "_": r"\_", "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}",
            "^": r"\textasciicircum{}", "<": r"\textless{}", ">": r"\textgreater{}",
            "|": r"\textbar{}",
            # characters pdflatex has no glyph for under its standard setup
            " ": "~", "•": r"\textbullet{}", "·": r"\textperiodcentered{}",
            "→": r"$\rightarrow$", "←": r"$\leftarrow$", "≥": r"$\geq$",
            "≤": r"$\leq$", "×": r"$\times$", "≈": r"$\approx$",
            "−": "-", "‑": "-", "‐": "-", "​": "", "﻿": "",
            "●": r"\textbullet{}", "○": r"\textbullet{}", "■": r"\textbullet{}",
            "▪": r"\textbullet{}", "◦": r"\textbullet{}"}
_SPECIAL_RX = re.compile("|".join(re.escape(k) for k in _SPECIAL))


class LatexError(Exception):
    """LaTeX is missing or could not typeset this resume."""


def escape(text) -> str:
    """Plain text made safe to typeset: nothing in it can act as a command."""
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    s = _SPECIAL_RX.sub(lambda m: _SPECIAL[m.group()], s)
    return re.sub(r"(?<![A-Za-z])LaTeX(?![A-Za-z])", r"\\LaTeX{}", s)


def find(engine: str) -> str | None:
    exe = shutil.which(engine)
    if exe:
        return exe
    for d in _DIRS:
        if os.access(os.path.join(d, engine), os.X_OK):
            return os.path.join(d, engine)
    return None


def available() -> bool:
    return any(find(e) for e in ENGINES)


# The typeface of the LaTeX page, so the editor's on-screen page can use it too.
FONTS = ("lmsans10-regular.otf", "lmsans10-bold.otf", "lmsans10-oblique.otf",
         "lmsans10-boldoblique.otf")
_font_paths: dict[str, str | None] = {}


def find_font(name: str) -> str | None:
    """Where the TeX installation keeps one of FONTS, or None."""
    if name not in FONTS:
        return None
    if name not in _font_paths:
        path, exe = None, find("kpsewhich")
        if exe:
            try:
                got = subprocess.run([exe, name], capture_output=True, timeout=20, text=True)
                path = got.stdout.strip().splitlines()[0] if got.stdout.strip() else None
            except (OSError, subprocess.TimeoutExpired):
                path = None
        _font_paths[name] = path if path and os.path.isfile(path) else None
    return _font_paths[name]


# ---- the document -----------------------------------------------------------------

def _row(cmd: str, left: str, right: str) -> str:
    return f"\\{cmd}{{{left}}}{{{right}}}"


def _bullets(items: list[str]) -> list[str]:
    if not items:
        return []
    return ["\\begin{bullets}"] + [f"  \\item {x}" for x in items] + ["\\end{bullets}"]


def _preamble(page: dict) -> str:
    size = str(page.get("latex_font_size") or "10pt")
    if size not in ("10pt", "11pt", "12pt"):
        size = "10pt"
    margin = str(page.get("margin") or "0.55in")
    if not re.fullmatch(r"\d+(\.\d+)?(in|cm|mm|pt)", margin):
        margin = "0.55in"
    paper = PAPER.get(str(page.get("size") or "Letter").lower(), "letterpaper")
    text = PREAMBLE.read_text(encoding="utf-8")
    return text.replace("FONTSIZE", size).replace("PAPER", paper).replace("MARGIN", margin)


def document(v: dict, page: dict) -> str:
    """The .tex source for a resume. v is render.view(content): the resume
    with hidden lines already left out."""
    e = escape
    out = [_preamble(page), "\\begin{document}"]
    if v["contact"].get("name"):
        out.append(f"\\resname{{{e(v['contact']['name'])}}}")
    if v["contact_line"]:
        out.append("\\rescontact{" + "\\sep ".join(e(x) for x in v["contact_line"]) + "}")
    for sec in v["section_order"]:
        if sec == "experience" and v["experience"]:
            out.append("\\ressection{Experience}")
            for x in v["experience"]:
                out.append(_row("entry", e(x.get("title")), e(x.get("dates"))))
                if x.get("employer") or x.get("location"):
                    out.append(_row("subentry", e(x.get("employer")), e(x.get("location"))))
                out += _bullets([e(b["text"]) for b in x["bullets"]])
        elif sec == "projects" and v["projects"]:
            out.append("\\ressection{Projects}")
            for x in v["projects"]:
                left = e(x.get("name")) + (f"\\tech{{{e(x['tech'])}}}" if x.get("tech") else "")
                out.append(_row("entry", left, f"\\aside{{{e(x.get('aside'))}}}"))
                out += _bullets([e(b["text"]) for b in x["bullets"]])
        elif sec == "education" and v["education"]:
            out.append("\\ressection{Education}")
            for x in v["education"]:
                out.append(_row("entry", e(x.get("headline")), e(x.get("location"))))
                sub = "\\sep ".join(e(s) for s in (x.get("study"), x.get("gpa_line")) if s)
                if sub or x.get("dates"):
                    out.append(_row("subentry", sub, e(x.get("dates"))))
                lines = []
                if x["coursework"]:
                    lines.append("\\lead{Coursework:} " + ", ".join(e(c["text"]) for c in x["coursework"]))
                if x.get("details"):
                    lines.append(e(x["details"]))
                out += _bullets(lines)
        elif sec == "skills" and v["skills"]:
            out.append("\\ressection{Skills}")
            for label, items in v["skills"]:
                out.append(f"\\lead{{{e(label)}:}} " + ", ".join(e(s["text"]) for s in items) + "\\par")
        elif sec == "activities" and v["activities"]:
            out.append("\\ressection{Leadership \\& Activities}")
            out += _bullets([e(a["text"]) for a in v["activities"]])
        elif sec == "certifications" and v["certifications"]:
            out.append("\\ressection{Certifications}")
            for x in v["certifications"]:
                line = f"\\lead{{{e(x.get('name'))}}}"
                if x.get("issuer"):
                    line += ", " + e(x["issuer"])
                out.append(_row("entry", "\\mdseries " + line, e(x.get("date"))))
    out.append("\\end{document}")
    return "\n".join(out) + "\n"


# ---- compiling ----------------------------------------------------------------------

_cache: dict[str, tuple[bytes, int]] = {}      # the last few compiled documents


def _why(log: str) -> str:
    lines = [ln[2:].strip() for ln in log.splitlines() if ln.startswith("! ")]
    return lines[0][:160] if lines else "no reason given"


def compile_pdf(tex: str) -> tuple[bytes, int]:
    """(the PDF, how many pages). Raises LatexError when no engine can do it."""
    key = hashlib.sha1(tex.encode()).hexdigest()
    if key in _cache:
        return _cache[key]
    engines = [(n, find(n)) for n in ENGINES]
    if not any(exe for _, exe in engines):
        raise LatexError("LaTeX is not installed.")
    why = ""
    for name, exe in engines:
        if not exe:
            continue
        with tempfile.TemporaryDirectory(prefix="jha-tex-") as d:
            Path(d, "resume.tex").write_text(tex, encoding="utf-8")
            try:
                run = subprocess.run(
                    [exe, "-interaction=nonstopmode", "-halt-on-error", "-no-shell-escape",
                     "resume.tex"], cwd=d, capture_output=True, timeout=120,
                    env={**os.environ, "openout_any": "p", "openin_any": "p"})
            except (OSError, subprocess.TimeoutExpired) as err:
                why = why or f"{name} did not finish ({type(err).__name__})"
                continue
            pdf = Path(d, "resume.pdf")
            if run.returncode == 0 and pdf.exists():
                data = pdf.read_bytes()
                from pypdf import PdfReader
                result = (data, len(PdfReader(io.BytesIO(data)).pages))
                if len(_cache) >= 12:
                    _cache.pop(next(iter(_cache)))
                _cache[key] = result
                return result
            why = why or _why(run.stdout.decode("utf-8", "replace"))
    raise LatexError(f"LaTeX could not typeset this resume ({why}).")


def build(view: dict) -> tuple[bytes, int]:
    return compile_pdf(document(view, config.tailoring()["page"]))
