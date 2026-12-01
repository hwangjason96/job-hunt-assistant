"""Resumes typeset with LaTeX. The compiling tests are skipped where LaTeX is
not installed; the text-handling ones always run."""
import pytest

from app import latex, render, resume, tailor
from tests.test_tailor import GRAD, MASTER

needs_latex = pytest.mark.skipif(not latex.available(), reason="LaTeX is not installed")


def test_resume_text_cannot_act_as_latex():
    assert latex.escape(r"50% of C# & C_x {a} $5 ~x^2 \input{/etc/passwd}") == (
        r"50\% of C\# \& C\_x \{a\} \$5 \textasciitilde{}x\textasciicircum{}2 "
        r"\textbackslash{}input\{/etc/passwd\}")
    assert latex.escape("  two\n lines ") == "two lines"
    assert latex.escape("Wrote it up in LaTeX") == r"Wrote it up in \LaTeX{}"
    assert latex.escape(None) == ""


def _doc(master, **page):
    c = tailor.master_content(resume.save(master))
    return latex.document(render.view(c), {"size": "Letter", "margin": "0.55in", **page}), c


def test_the_document_carries_every_shown_line_and_no_hidden_one():
    grad = {**GRAD, "projects": [{**GRAD["projects"][0], "tech": "C, Raspberry Pi", "context": "Personal"}]}
    tex, c = _doc(grad)
    assert r"\resname{Sam Lee}" in tex and r"\ressection{Education}" in tex
    assert r"\entry{Raspberry Pi Speaker\tech{C, Raspberry Pi}}{\aside{Personal, 2025 – Present}}" in tex
    assert r"\lead{Coursework:} Fundamental Computer Systems, Data Structures with Java, Art History" in tex
    assert "GPA: 3.658" in tex and r"\item Tutored calculus to 2 students per week" in tex
    c["experience"][0]["bullets"][0]["hidden"] = True
    c["experience"][0]["bullets"][1]["text"] = r"Graded 100% of exams \write18{rm -rf}"
    tex = latex.document(render.view(c), {})
    assert "Tutored calculus" not in tex
    assert r"Graded 100\% of exams \textbackslash{}write18\{rm -rf\}" in tex
    # page settings that are not plain sizes are not passed through
    tex, _ = _doc(GRAD, margin="1in}\\input{x", latex_font_size="99pt", size="A4")
    assert r"\documentclass[10pt,a4paper]{article}" in tex and "[margin=0.55in]" in tex


@needs_latex
def test_latex_writes_the_pdf(tmp_path, monkeypatch):
    monkeypatch.setenv("JHA_PDF_ENGINE", "latex")
    c = tailor.master_content(resume.save(MASTER))
    assert render.engine() == "latex" and render.page_count(c) == 1
    out = tmp_path / "r.pdf"
    assert render.write_pdf(c, out) == 1 and out.read_bytes()[:5] == b"%PDF-"
    from pypdf import PdfReader
    text = PdfReader(str(out)).pages[0].extract_text()
    for want in ("Dana Reyes", "Built 12 dashboards in Tableau for the sales team", "Acme Corp",
                 "UT Austin", "Tableau Desktop Specialist", "Experience", "Skills"):
        assert want in text


@needs_latex
def test_characters_pdflatex_cannot_set_do_not_stop_the_resume(monkeypatch):
    monkeypatch.setenv("JHA_PDF_ENGINE", "latex")
    c = tailor.master_content(resume.save({**MASTER, "activities": [
        "Volunteer at 서울 community center ✓ → taught C++ & C#, raised $5,000 (100%)"]}))
    assert render.page_count(c) >= 1


def test_without_latex_the_html_writer_is_used(monkeypatch):
    monkeypatch.delenv("JHA_PDF_ENGINE")
    monkeypatch.setattr(latex, "find", lambda name: None)
    latex._cache.clear()
    assert render.engine() == "html" and render._latex({}) is None
    monkeypatch.setenv("JHA_PDF_ENGINE", "latex")       # asked for by name: say what is wrong
    with pytest.raises(render.RenderError, match="LaTeX is not installed"):
        render._latex(tailor.master_content(resume.save(MASTER)))


def test_the_editor_page_follows_the_latex_look():
    c = tailor.master_content(resume.save(GRAD))
    html = render.render_html(c, fonts_url="/api/fonts")
    assert 'url("/api/fonts/lmsans10-bold.otf")' in html and "list-style: square" in html
    assert "@font-face" not in render.render_html(c)
    assert latex.find_font("../../etc/passwd") is None
