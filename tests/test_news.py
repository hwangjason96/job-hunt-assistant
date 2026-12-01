"""News on the Today page (target companies, then OPT, CPT and immigration),
against saved replies in the shape of Brave's news search. No live network."""
import json
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import config, db, news, specs

from .conftest import FIXTURES

ANY = json.loads((FIXTURES / "brave_news.json").read_text())            # assorted sites
NAMED = json.loads((FIXTURES / "brave_news_outlets.json").read_text())  # AP, WSJ, MS NOW, a blog
URL = "https://api.search.brave.com/res/v1/news/search"
EMPTY = {"type": "news", "results": []}


def about(name):
    return lambda text: news.about_company(text, name)


def story(title, host, desc="", when="2026-11-30T10:00:00"):
    return {"title": title, "url": f"https://{host}/a/{abs(hash(title))}", "description": desc,
            "age": "1 day ago", "page_age": when}


@pytest.fixture
def setup(web, monkeypatch):
    monkeypatch.setenv("BRAVE_API_KEY", "b-secret")
    specs.save_preferences({"titles": ["Data Analyst"], "companies": ["Initech", "Globex"], "areas": [], "income": 1})
    web.add(URL + "?q=%22Initech%22+%28site", NAMED)        # the named outlets, tried first
    web.add(URL + "?q=%22Initech%22", ANY)                  # any source
    web.add(URL + "?q=%22Globex%22", EMPTY)                 # nothing anywhere about Globex
    news._state["running"] = False
    return web


# ---- reading one reply -----------------------------------------------------------------

def test_only_stories_that_name_the_company_with_safe_links_are_kept():
    got = news.parse(ANY, "Initech", about("Initech"))
    assert [n["title"] for n in got] == ["Initech opens a second Austin office", "Initech earnings beat estimates"]
    first = got[0]                                             # newest first, markup stripped
    assert first["source"] == "news.example.test" and first["age"] == "2 hours ago" and first["outlet"] is None
    # left out: the market story (does not name it), LinkedIn (never read), the
    # same headline on a second site, the javascript: link, and the junk row
    assert news.parse(ANY, "Tech", about("Tech")) == []        # "Initech" does not contain the word "Tech"
    assert len(news.parse(ANY, "Bluth", lambda t: news.about_company(t, "Bluth", ["Initech"]))) == 2
    for junk in (None, [], "x", 5, {"results": None}, {"results": "x"}, {"results": [None, 5, {"title": 5, "url": 7}]}):
        assert news.parse(junk, "Initech", about("Initech")) == []


def test_outlets_are_recognised_and_the_wall_street_journal_is_headline_only():
    got = {n["source"]: n for n in news.parse(NAMED, "Initech", about("Initech"))}
    assert got["apnews.com"]["outlet"] == "Associated Press" and got["apnews.com"]["snippet"]
    assert got["wsj.com"]["outlet"] == "The Wall Street Journal" and got["wsj.com"]["snippet"] == ""
    assert got["wsj.com"]["title"] == "Initech Bets Big on Reporting Software"
    assert got["ms.now"]["outlet"] == "MSNBC (MS NOW)" and got["blog.example.test"]["outlet"] is None
    names = [o["name"] for o in news.outlets()]
    assert names == ["The Wall Street Journal", "NPR", "Associated Press", "CNN", "Fox", "MSNBC (MS NOW)"]
    assert news.outlet_of("edition.cnn.com", news.outlets())["name"] == "CNN"
    assert news.outlet_of("www.foxbusiness.com", news.outlets())["name"] == "Fox"
    assert news.outlet_of("notcnn.com", news.outlets()) is None and news.outlet_of("cnn.com.evil.test", news.outlets()) is None


def test_one_outlet_cannot_fill_a_section():
    found = news.parse(NAMED, "Initech", about("Initech"))
    assert [n["outlet"] for n in news.pick(found, 3)] == ["Associated Press", "The Wall Street Journal", "MSNBC (MS NOW)"]
    assert [n["outlet"] for n in news.pick(found, 5)][-1] is None           # other sources come last
    assert news.pick([], 3) == []


# ---- topics: OPT, CPT, immigration ---------------------------------------------------------

def test_the_three_topics_ship_in_the_settings():
    assert [t["name"] for t in news.topics()] == [
        "OPT (Optional Practical Training)", "CPT (Curricular Practical Training)", "Immigration"]


@pytest.mark.parametrize("topic, text, keep", [
    (0, "DHS proposes changes to Optional Practical Training", True),
    (0, "What the STEM OPT extension rule means for graduates", True),
    (0, "International students on OPT face new visa checks", True),
    (0, "Families adopt new pets over the holidays", False),               # "opt" inside another word
    (0, "Many shoppers opt for store pickup", False),                      # the everyday word
    (0, "Google will let schools opt out; students may lose Search", False),  # "opt out", though students are named
    (0, "First Lady welcomes children to the White House", False),
    (1, "Court blocks rule on Curricular Practical Training", True),
    (1, "Day 1 CPT universities under review", True),
    (1, "F-1 students ask whether CPT counts against them", True),
    (1, "New CPT codes for medical billing take effect", False),           # another meaning of CPT
    (2, "Senate takes up immigration bill", True),
    (2, "H-1B visa lottery opens in March", True),
    (2, "Markets wrap: stocks rise", False)])
def test_topic_headlines_must_really_be_about_the_topic(topic, text, keep):
    assert news.about_topic(text, news.topics()[topic]) is keep


# ---- the daily refresh -----------------------------------------------------------------------

def test_named_outlets_first_then_other_sources_only_when_short(setup, monkeypatch):
    real = config.sources()
    monkeypatch.setattr(config, "sources", lambda: {**real, "news": {**real["news"], "topics": []}})
    out = news.refresh(today=date(2026, 11, 30))
    initech, globex = out["groups"]
    assert [n["outlet"] for n in initech["items"]] == ["Associated Press", "The Wall Street Journal", "MSNBC (MS NOW)"]
    assert globex == {"company": "Globex", "items": []} and out["topics"] == []
    asked = [u for u in setup.calls if "Initech" in u]
    assert len(asked) == 1 and "site%3Aapnews.com" in asked[0] and "site%3Ams.now" in asked[0]  # enough from the outlets: no wider search
    assert "site%3Awsj.com" not in asked[0]                    # the Journal is read from its own feed, not searched
    assert len([u for u in setup.calls if "Globex" in u]) == 2                                # short: one wider search
    assert out["outlets"][0] == "The Wall Street Journal"


def test_other_sources_fill_in_and_can_be_switched_off(setup, monkeypatch):
    real = config.sources()
    setup.routes[URL + "?q=%22Initech%22+%28site"] = (200, EMPTY)           # the outlets have nothing
    monkeypatch.setattr(config, "sources", lambda: {**real, "news": {**real["news"], "topics": []}})
    out = news.refresh(today=date(2026, 11, 30))
    assert [n["source"] for n in out["groups"][0]["items"]] == ["news.example.test", "biz.example.test"]
    monkeypatch.setattr(config, "sources", lambda: {**real, "news": {**real["news"], "topics": [], "other_sources_when_short": False}})
    with db.connect() as con:
        con.execute("DELETE FROM page_cache")
    assert news.refresh(today=date(2026, 12, 1))["groups"][0]["items"] == []


def test_topics_get_their_own_section(setup):
    setup.add(URL + "?q=immigration+visa+%28site", {"results": [
        story("Senate takes up immigration bill", "apnews.com", "Lawmakers debate visas."),
        story("Markets wrap: stocks rise", "apnews.com", "No single company in focus."),
        story("H-1B visa fee change draws lawsuits", "www.npr.org", "Employers sue.")]})
    setup.add(URL + "?q=%22Optional+Practical+Training%22", {"results": [
        story("DHS proposes changes to Optional Practical Training", "insidehighered.example.test", "A rule for F-1 students."),
        story("Shoppers opt for pickup", "cnn.com", "Retail trend.")]})
    out = news.refresh(today=date(2026, 11, 30))
    topics = {g["company"]: g["items"] for g in out["topics"]}
    assert [(n["title"], n["outlet"]) for n in topics["Immigration"]] == [
        ("Senate takes up immigration bill", "Associated Press"), ("H-1B visa fee change draws lawsuits", "NPR")]
    assert [n["title"] for n in topics["OPT (Optional Practical Training)"]] == ["DHS proposes changes to Optional Practical Training"]
    assert topics["CPT (Curricular Practical Training)"] == []
    assert all(n["kind"] == "topic" for g in out["topics"] for n in g["items"])
    assert all(n["kind"] == "company" for g in out["groups"] for n in g["items"])
    opt_calls = [u for u in setup.calls if "Optional+Practical" in u]
    assert all("freshness=pm" in u for u in opt_calls)                      # OPT looks back a month


def test_the_key_is_never_stored(setup):
    news.refresh(today=date(2026, 11, 30))
    with db.connect() as con:
        kept = [r["url"] for r in con.execute("SELECT url FROM page_cache")] + \
               [r["value"] or "" for r in con.execute("SELECT value FROM app_state")]
    assert kept and not any("b-secret" in x for x in kept)


def test_it_refreshes_once_a_day_and_not_again(setup):
    assert news.due(date(2026, 11, 30))
    news.refresh(today=date(2026, 11, 30))
    assert not news.due(date(2026, 11, 30)) and news.due(date(2026, 12, 1))
    c = TestClient(__import__("app.main", fromlist=["app"]).app)
    db.set_state("news_date", date.today().isoformat())
    before = len(setup.calls)
    for _ in range(5):
        assert c.get("/api/news").json()["count"] == 3
    assert len(setup.calls) == before                          # opened five times today: no new request


def test_opening_today_on_a_new_day_starts_one_refresh(setup, monkeypatch):
    started = []
    monkeypatch.setattr(news, "_guarded", lambda: started.append(1))
    monkeypatch.setattr(news.threading, "Thread", lambda target, daemon: type("T", (), {"start": lambda self: target()})())
    assert news.refresh_if_due() and started == [1]
    assert not news.refresh_if_due()                           # one is already running
    news._state["running"] = False


def test_limits_and_broken_settings(setup, monkeypatch):
    real = config.sources()
    monkeypatch.setattr(config, "sources", lambda: {**real, "news": {**real["news"], "topics": [], "max_companies": 1, "per_company": 1, "freshness": "nonsense"}})
    out = news.refresh(today=date(2026, 11, 30))
    assert [g["company"] for g in out["groups"]] == ["Initech"] and out["count"] == 1
    assert "freshness=pw" in setup.calls[-1]                   # an unknown value falls back to a week
    for broken in (None, "x", [], {"max_companies": "x", "per_company": None, "outlets": "x", "topics": 5},
                   {"outlets": [None, 5, {"name": 5}, {"name": "X", "domains": "x"}, {"name": "X", "domains": ["not a domain", 7]}],
                    "topics": [None, {"name": "T"}, {"name": "T", "query": ""}, {"name": "T", "query": "q", "strong": "x"}]}):
        monkeypatch.setattr(config, "sources", lambda b=broken: {**real, "news": b})
        with db.connect() as con:
            con.execute("DELETE FROM page_cache")
        assert news.outlets() == [] and news.topics() == []
        assert news.refresh(today=date(2026, 11, 30))["count"] == 2      # no outlets set: any source


def test_without_a_key_it_says_so_and_tries_again(web):
    specs.save_preferences({"titles": ["Data Analyst"], "companies": ["Initech"], "areas": [], "income": 1})
    out = news.refresh(today=date(2026, 11, 30))
    assert "Brave Search key" in out["error"] and web.calls == [] and news.due(date(2026, 11, 30))


def test_no_target_companies_still_shows_the_topics(setup):
    specs.save_preferences({"titles": ["Data Analyst"], "companies": [], "areas": [], "income": 1})
    setup.add(URL + "?q=immigration+visa+%28site", {"results": [story("Senate takes up immigration bill", "apnews.com")]})
    out = news.refresh(today=date(2026, 11, 30))
    assert out["groups"] == [] and out["error"] is None
    assert [len(g["items"]) for g in out["topics"]] == [0, 0, 1]


def test_a_failed_refresh_keeps_yesterdays_headlines_and_tries_again(setup):
    news.refresh(today=date(2026, 11, 29))
    setup.routes.clear()                                       # every request now fails
    with db.connect() as con:
        con.execute("DELETE FROM page_cache")
    out = news.refresh(today=date(2026, 11, 30))
    assert out["count"] == 3 and "could not be reached" in out["error"]
    assert out["date"] == "2026-11-29" and news.due(date(2026, 11, 30))


def test_saved_state_in_the_wrong_shape_does_not_break_the_panel():
    for raw in ("x", "null", "5", '{"a": 1}', "[1, null]"):
        db.set_state("news_companies", raw)
        db.set_state("news_topics", raw)
        s = news.status()
        assert s["groups"] == [] and s["topics"] == []


# ---- outlets read from their own headline feed (the Wall Street Journal) -------------------

FEED = """<?xml version="1.0"?><rss version="2.0"><channel><title>WSJ.com: Technology</title>
<item><title>Initech&#x2019;s Chief Bets on &lt;AI&gt; Reports</title><link>https://www.wsj.com/tech/initech-ai-reports?mod=rss_Technology</link>
 <description>Subscriber summary that must not be kept.</description><pubDate>Mon, 30 Nov 2026 14:10:00 GMT</pubDate></item>
<item><title><![CDATA[New Immigration Rules Squeeze Tech Hiring]]></title><link>https://www.wsj.com/us-news/immigration-rules</link><pubDate>Mon, 30 Nov 2026 09:00:00 GMT</pubDate></item>
<item><title>Initech lookalike</title><link>https://evil.example.test/initech</link><pubDate>Mon, 30 Nov 2026 09:00:00 GMT</pubDate></item>
<item><title>Initech old link</title><link>javascript:alert(1)</link></item>
<item><title></title><link>https://www.wsj.com/x</link></item>
<item><title>No date story about Initech</title><link>https://www.wsj.com/tech/no-date</link><pubDate>not a date</pubDate></item>
</channel></rss>"""


def test_a_feed_gives_headlines_and_links_only():
    wsj = news.outlets()[0]
    assert wsj["name"] == "The Wall Street Journal" and len(wsj["feeds"]) == 5
    got = news.parse_feed(FEED, wsj)
    assert [x["title"] for x in got] == ["Initech’s Chief Bets on Reports", "New Immigration Rules Squeeze Tech Hiring",   # anything tag-like is stripped
                                         "No date story about Initech"]
    assert got[0]["url"] == "https://www.wsj.com/tech/initech-ai-reports"     # tracking tail dropped
    assert got[0]["published"] == "2026-11-30T14:10:00" and got[2]["published"] == ""
    assert all(x["snippet"] == "" and x["outlet"] == "The Wall Street Journal" for x in got)
    for junk in (None, "", "<rss>", "<item><title>x</title></item>", "<item>" * 5000, 5):
        assert news.parse_feed(junk, wsj) == []


def test_journal_headlines_join_the_company_and_topic_sections(setup):
    setup.add("https://feeds.content.dowjones.io/robots.txt", "")
    setup.add("https://feeds.content.dowjones.io/public/rss/RSSWSJD", FEED)
    setup.add(URL + "?q=immigration+visa+%28site", {"results": [story("Senate takes up immigration bill", "apnews.com")]})
    out = news.refresh(today=date(2026, 11, 30))
    initech = out["groups"][0]["items"]
    assert "The Wall Street Journal" in [n["outlet"] for n in initech]
    wsj = next(n for n in initech if n["outlet"] == "The Wall Street Journal")
    assert wsj["snippet"] == "" and wsj["url"].startswith("https://www.wsj.com/")
    immigration = {g["company"]: g["items"] for g in out["topics"]}["Immigration"]
    assert sorted(n["outlet"] for n in immigration) == ["Associated Press", "The Wall Street Journal"]
    # The other four feeds were unreachable in this test; that stops nothing.
    assert out["error"] is None
