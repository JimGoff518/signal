"""Patch B: deterministic tie-breaks in digest and memo-candidate ranking."""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

from tests._fakes import FakeConn, fake_connection
from signalwarn import alerts, viability


def _cluster_row(**overrides) -> dict:
    row = {
        "model_year": 2021,
        "make": "Honda",
        "model": "civic",
        "component": "ENGINE",
        "complaint_count": 10,
        "tx_complaint_count": 1,
        "score": 50,
        "classification": "HOT",
        "last_complaint_date": "2026-01-01",
        "cluster_key": "honda|civic|2021|engine",
    }
    row.update(overrides)
    return row


def _run_digest(monkeypatch, rows, cap):
    conn = FakeConn(rows=[rows])
    sent = []
    monkeypatch.setattr(alerts, "connection", fake_connection(conn))
    monkeypatch.setattr(alerts, "_send", lambda subject, html: sent.append(html))
    monkeypatch.setattr(alerts, "settings", SimpleNamespace(digest_max_items=cap))
    alerts.send_daily_digest()
    return conn, sent[0]


def test_digest_sql_has_deterministic_tiebreaks(monkeypatch):
    conn = FakeConn(rows=[[]])
    monkeypatch.setattr(alerts, "connection", fake_connection(conn))
    monkeypatch.setattr(alerts, "_send", lambda subject, html: None)

    alerts.send_daily_digest()

    sql, _params = conn.cur.calls[0]
    assert (
        "ORDER BY c.score DESC, c.complaint_count DESC, c.tx_complaint_count DESC, "
        "c.last_complaint_date DESC NULLS LAST, c.cluster_key ASC"
    ) in sql


def test_memo_candidate_sql_has_deterministic_tiebreaks(monkeypatch):
    conn = FakeConn(rows=[[{"id": 7}, {"id": 3}]])
    monkeypatch.setattr(viability, "connection", fake_connection(conn))

    assert viability.memo_candidate_ids() == [7, 3]

    sql, params = conn.cur.calls[0]
    assert (
        "ORDER BY c.score DESC, c.complaint_count DESC, c.tx_complaint_count DESC, "
        "c.last_complaint_date DESC NULLS LAST, c.cluster_key ASC"
    ) in sql
    assert params == (viability.WATCH_THRESHOLD,)


def test_digest_cap_orders_by_score_then_volume(monkeypatch):
    rows = [
        _cluster_row(model="lowscore", score=40, complaint_count=99, cluster_key="a"),
        _cluster_row(model="highscore", score=90, complaint_count=1, cluster_key="b"),
        _cluster_row(model="morecount", score=90, complaint_count=2, cluster_key="c"),
    ]
    _conn, html = _run_digest(monkeypatch, rows, cap=2)

    assert html.index("Morecount") < html.index("Highscore")
    assert "Lowscore" not in html


def test_digest_cap_orders_by_tx_count_before_recency(monkeypatch):
    rows = [
        _cluster_row(
            model="lowtx",
            tx_complaint_count=0,
            last_complaint_date="2026-06-01",
            cluster_key="a",
        ),
        _cluster_row(
            model="hightx",
            tx_complaint_count=5,
            last_complaint_date="2025-01-01",
            cluster_key="b",
        ),
    ]
    _conn, html = _run_digest(monkeypatch, rows, cap=1)

    assert "Hightx" in html
    assert "Lowtx" not in html


def test_digest_cap_breaks_ties_by_cluster_key_and_none_date_last(monkeypatch):
    rows = [
        _cluster_row(model="nonedate", cluster_key="a", last_complaint_date=None),
        _cluster_row(model="keyb", cluster_key="b"),
        _cluster_row(model="keya", cluster_key="a"),
        _cluster_row(
            model="morecount",
            cluster_key="z",
            complaint_count=11,
            last_complaint_date=None,
        ),
    ]
    _conn, html = _run_digest(monkeypatch, rows, cap=3)

    assert html.index("Morecount") < html.index("Keya") < html.index("Keyb")
    assert "Nonedate" not in html


def test_digest_cap_treats_none_scores_and_counts_as_zero(monkeypatch):
    rows = [
        _cluster_row(
            model="nonescore",
            score=None,
            complaint_count=None,
            tx_complaint_count=None,
            cluster_key="a",
        ),
        _cluster_row(
            model="zero",
            score=0,
            complaint_count=0,
            tx_complaint_count=0,
            cluster_key="b",
        ),
        _cluster_row(
            model="ten", score=10, complaint_count=1, tx_complaint_count=0, cluster_key="c"
        ),
    ]
    _conn, html = _run_digest(monkeypatch, rows, cap=2)

    assert html.index("Ten") < html.index("Nonescore")
    assert "Zero" not in html


def test_digest_cap_handles_date_objects_and_none(monkeypatch):
    rows = [
        _cluster_row(model="older", last_complaint_date=date(2025, 1, 1), cluster_key="a"),
        _cluster_row(model="newer", last_complaint_date=date(2026, 1, 1), cluster_key="b"),
        _cluster_row(model="none", last_complaint_date=None, cluster_key="c"),
    ]
    _conn, html = _run_digest(monkeypatch, rows, cap=2)

    assert html.index("Newer") < html.index("Older")
    assert "None" not in html
