"""Injury-first ranking is read-only and leaves scoring alone."""
from __future__ import annotations

import inspect
from datetime import date

from signalwarn import injury_first as inj
from signalwarn import scoring
from signalwarn.flatfile import FlatInvestigation
from signalwarn.nhtsa import Complaint
from web import queries
from tests._fakes import FakeConn, fake_connection


def _c(odi, make="FORD", model="EXPLORER", year=2026, comp="AIR BAGS", injuries=0, deaths=0,
       crash=False, fire=False, state="TX"):
    return Complaint(odi, "m", make, model, year, comp, None, date(2026, 11, 1), None,
                     crash, fire, injuries, deaths, "d", state)


def test_harm_index_weights():
    assert inj.harm_index(deaths=1, injuries=2, crashes=3, fires=1) == 10 + 6 + 3 + 1
    assert inj.harm_index(0, 0, 0, 0) == 0


def test_scoring_formula_is_unchanged():
    f = scoring.ClusterFacts(complaint_count=10, injury_count=1, death_count=1, crash_count=1)
    assert scoring.compute_score(f) == 10 + 10 + 20 + 5
    assert "injury_first" not in inspect.getsource(scoring)


def test_rank_orders_by_harm_and_attaches_open_probe_only():
    rows = [_c("1", injuries=1, crash=True), _c("2", injuries=1), _c("3", deaths=1),
            _c("4", model="F-150", comp="ENGINE", crash=True)]
    invs = [
        FlatInvestigation("PE26008", "FORD", ["EXPLORER"], 2026, "AIR BAGS", date(2026, 11, 6), None, "Burn Injuries"),
        FlatInvestigation("PE20001", "FORD", ["EXPLORER"], 2026, "AIR BAGS", date(2020, 1, 1), date(2021, 1, 1), "closed"),
    ]
    ranked = inj.rank_flatfile(rows, invs)
    top = ranked[0]
    assert (top.model, top.harm, top.deaths, top.injuries) == ("EXPLORER", 10 + 6 + 1, 1, 2)
    assert [x["action_number"] for x in top.investigations] == ["PE26008"]
    assert top.investigations[0]["same_component"] is True
    assert ranked[-1].model == "F-150"
    assert top.tx_complaints == 3


def test_probe_with_wrong_year_is_not_attached():
    inv = FlatInvestigation("PE1", "FORD", ["EXPLORER"], 2021, "AIR BAGS", date(2026, 1, 1), None, "x")
    g = inj.rank_flatfile([_c("1", injuries=1)], [inv])[0]
    assert g.investigations == []


def test_injury_where_is_pure_and_keeps_filed_and_noise():
    where, params = inj.injury_where(make="ford", probe_only=True)
    assert "c.model_year IS NULL" in where and params == {"make": "FORD"}
    assert "nhtsa_investigation_open = TRUE" in where
    assert "NOISE" not in where and "class_action_filed" not in where
    assert "model_year IS NOT NULL" in inj.injury_where(view="per-year")[0]


def test_list_injury_first_only_selects(monkeypatch):
    conn = FakeConn([{"n": 1}, [{"id": 1, "make": "FORD", "model": "EXPLORER", "model_year": None,
                                 "year_min": 2021, "year_max": 2026}]])
    monkeypatch.setattr(queries, "connection", fake_connection(conn))
    rows, total = queries.list_injury_first(make="ford")
    assert total == 1 and rows[0]["year_label"] == "2021–2026"
    for sql, _ in conn.cur.calls:
        assert sql.lstrip().upper().startswith("SELECT")
        assert "UPDATE" not in sql.upper() and "INSERT" not in sql.upper()
