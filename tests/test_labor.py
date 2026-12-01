"""Labor statistics (SPEC section 10, step 2) against a recorded reply from the
Bureau of Labor Statistics. Nothing here touches the network."""
import copy
import json
from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient

from app import db, labor

from .conftest import FIXTURES, FakeResponse

CODE = "540099"
HIRES = labor.series_id(CODE, "hires")


@pytest.fixture
def bls(monkeypatch):
    """httpx.post answers with the recorded reply; bls.payload can be edited."""
    class Bls:
        payload = json.loads((FIXTURES / "bls_jolts_professional.json").read_text())
        calls: list = []
        fail = False
    b = Bls()
    b.calls = []

    def post(url, json=None, timeout=None, headers=None):
        b.calls.append((url, json))
        if b.fail:
            raise httpx.ConnectError("down")
        return FakeResponse(200, payload=copy.deepcopy(b.payload))
    monkeypatch.setattr(httpx, "post", post)
    db.set_state("first_boot_date", "2026-11-01")
    labor.set_industry(CODE)
    return b


def rows(b):
    return b.payload["Results"]["series"][0]["data"]


def test_series_id_and_parse():
    assert HIRES == "JTS540099000000000HIL"
    assert labor.series_id("000000", "separations") == "JTS000000000000000TSL"
    payload = json.loads((FIXTURES / "bls_jolts_professional.json").read_text())
    got = labor.parse(payload)[HIRES]
    assert got["2026-09"] == 927 and got["2026-08"] == 957
    with pytest.raises(labor.LaborError):
        labor.parse({"status": "REQUEST_NOT_PROCESSED", "message": ["daily limit reached"]})


def test_amounts_are_in_thousands():
    assert labor.amount(5402) == "5.4M" and labor.amount(927) == "927K"


def test_first_boot_stores_latest_month_and_twelve_before(bls):
    out = labor.check(today=date(2026, 11, 1))
    assert out["first"] and len(bls.calls) == 1
    assert bls.calls[0][1]["seriesid"] == [HIRES, labor.series_id(CODE, "separations")]
    p = labor.panel(today=date(2026, 11, 1))
    assert p["latest"]["label"] == "September 2026" and p["latest"]["hires_text"] == "927K"
    assert p["latest"]["change_text"] == "down 3% from August"
    assert len(p["trend"]) == 13 and p["trend"][0]["period"] == "2025-09"
    assert p["first"] and p["changes"] == []
    assert p["next_check"] == "2026-11-08"


def test_checks_only_on_seven_day_marks(bls):
    labor.check(today=date(2026, 11, 1))
    assert not labor.due(date(2026, 11, 5))                  # day 4: use stored data
    assert labor.check(today=date(2026, 11, 5)) is None and len(bls.calls) == 1
    assert labor.due(date(2026, 11, 8))                      # day 7
    labor.check(today=date(2026, 11, 8))
    assert not labor.due(date(2026, 11, 9)) and len(bls.calls) == 2
    assert labor.due(date(2026, 11, 30))                     # marks 14, 21, 28 missed: one check
    labor.check(today=date(2026, 11, 30))
    assert len(bls.calls) == 3 and not labor.due(date(2026, 11, 30))
    assert labor.panel(today=date(2026, 11, 30))["next_check"] == "2026-12-06"


def test_no_change_reports_nothing(bls):
    labor.check(today=date(2026, 11, 1))
    out = labor.check(today=date(2026, 11, 8))
    assert out == {"changes": [], "first": False}
    p = labor.panel(today=date(2026, 11, 8))
    assert p["changes"] == [] and not p["first"] and p["last_check"] == "2026-11-08"


def test_new_month_and_revision_are_reported_and_history_kept(bls):
    labor.check(today=date(2026, 11, 1))
    data = rows(bls)
    data.insert(0, {"year": "2026", "period": "M10", "periodName": "October", "value": "950",
                    "footnotes": [{}]})
    next(r for r in data if r["year"] == "2026" and r["period"] == "M09")["value"] = "915"
    out = labor.check(today=date(2026, 11, 8))
    assert "Hires: September 2026 revised from 927K to 915K" in out["changes"]
    assert "Hires: new month, October 2026, 950K, up 4% from September" in out["changes"]
    p = labor.panel(today=date(2026, 11, 8))
    assert p["latest"]["label"] == "October 2026" and len(p["trend"]) == 13
    with db.connect() as con:
        old = con.execute("SELECT value, superseded FROM labor_stats WHERE series_id=? "
                          "AND period='2026-09' ORDER BY id", (HIRES,)).fetchall()
    assert [(r["value"], r["superseded"]) for r in old] == [(927.0, 1), (915.0, 0)]


def test_failed_check_keeps_stored_figures_and_retries_next_boot(bls):
    labor.check(today=date(2026, 11, 1))
    bls.fail = True
    out = labor.check(today=date(2026, 11, 8))
    assert "could not be reached" in out["error"]
    p = labor.panel(today=date(2026, 11, 8))
    assert p["latest"]["hires_text"] == "927K" and p["error"]
    bls.fail = False
    assert labor.due(date(2026, 11, 9))                      # the mark was not used up
    labor.check(today=date(2026, 11, 9))
    assert labor.panel(today=date(2026, 11, 9))["error"] is None


def test_no_industry_means_no_request(monkeypatch):
    assert labor.chosen() is None and not labor.due() and labor.check() is None
    assert labor.panel()["latest"] is None


def test_llm_suggestion_is_limited_to_the_list():
    class Fake:
        def complete(self, system, prompt, schema):
            assert "540099" in schema["properties"]["code"]["enum"]
            return {"code": "999999", "reason": "made up"}
    assert labor.suggest(Fake())["code"] == "000000"         # an unknown code is not accepted

    class Good:
        def complete(self, system, prompt, schema):
            return {"code": "510000", "reason": "Software employers."}
    s = labor.suggest(Good())
    assert s["name"].startswith("Information") and labor.suggestion()["code"] == "510000"
    assert labor.chosen() is None                            # a suggestion is not a choice


def test_industry_endpoint_fetches_at_once(bls):
    from app import main
    c = TestClient(main.app)
    db.set_state("labor_industry", None)
    assert c.get("/api/labor").json()["industry"] is None
    assert c.put("/api/labor/industry", json={"code": "nope"}).status_code == 400
    r = c.put("/api/labor/industry", json={"code": CODE}).json()
    assert r["industry"] == CODE and r["latest"]["label"] == "September 2026"
