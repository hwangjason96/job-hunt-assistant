"""HTML to plain text, using only the standard library."""
from __future__ import annotations

import html as _html
import json
import re
from html.parser import HTMLParser
from urllib.parse import urljoin

_SKIP = {"script", "style", "noscript", "svg", "head", "template"}
_BLOCK = {"p", "div", "br", "li", "ul", "ol", "tr", "h1", "h2", "h3", "h4", "h5", "h6",
          "section", "article", "header", "footer", "table"}


class _Parser(HTMLParser):
    def __init__(self, links: bool, base: str | None):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.hrefs: list[str] = []
        self.links, self.base = links, base
        self._skip = 0
        self._href: str | None = None

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP:
            self._skip += 1
        elif tag in _BLOCK:
            self.out.append("\n- " if tag == "li" else "\n")
        elif tag == "a":
            href = dict(attrs).get("href")
            if href and not href.startswith(("#", "javascript:", "mailto:")):
                self._href = urljoin(self.base or "", href)
                self.hrefs.append(self._href)

    def handle_endtag(self, tag):
        if tag in _SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCK:
            self.out.append("\n")
        elif tag == "a":
            if self.links and self._href:
                self.out.append(f" <{self._href}> ")
            self._href = None

    def handle_data(self, data):
        if not self._skip:
            self.out.append(data)


def _run(html: str, links: bool, base: str | None) -> _Parser:
    p = _Parser(links, base)
    try:
        p.feed(html or "")
        p.close()
    except Exception:  # noqa: BLE001 - malformed markup: keep what was parsed
        pass
    return p


def html_to_text(html: str, links: bool = False, base: str | None = None) -> str:
    """links=True appends each link's address after its text, for the LLM."""
    text = "".join(_run(html, links, base).out).replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def page_links(html: str, base: str | None = None) -> list[str]:
    return _run(html, False, base).hrefs


def _job_postings(node):
    """Every schema.org JobPosting object inside a JSON-LD value."""
    if isinstance(node, list):
        for x in node:
            yield from _job_postings(x)
    elif isinstance(node, dict):
        kind = node.get("@type")
        if kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind):
            yield node
        yield from _job_postings(node.get("@graph"))


def posting_text(html: str) -> str | None:
    """The job description on a posting page, without the site's menus, side
    panels and "similar jobs" lists. Most job sites, Adzuna included, embed the
    posting as schema.org JobPosting data; Adzuna also marks the body with the
    'adp-body' section. Returns None when the page has neither."""
    best = ""
    for raw in re.findall(r"<script[^>]*type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
                          html or "", flags=re.S | re.I):
        try:
            data = json.loads(raw.strip())
        except ValueError:
            continue
        for p in _job_postings(data):
            d = p.get("description")
            if isinstance(d, str):
                text = html_to_text(_html.unescape(d))
                best = max(best, text, key=len)
    if not best:
        m = re.search(r"<section[^>]*class=[\"'][^\"']*\badp-body\b[^\"']*[\"'][^>]*>(.*?)</section>",
                      html or "", flags=re.S | re.I)
        if m:
            best = html_to_text(m.group(1))
    return best or None


def unescape(s: str) -> str:
    return _html.unescape(s or "")
