"""Patch E2: classification_counts honors the dashboard slice (no DB needed)."""
from __future__ import annotations

from tests._fakes import FakeConn, fake_connection

from web import queries


def _patch_connection(monkeypatch, rows):
    """Point web.queries.connection at a recording fake holding `rows`."""
    conn = FakeConn([rows])
    monkeypatch.setattr(queries, "connection", fake_connection(conn))
    return conn


def test_classification_counts_applies_make_filter(monkeypatch):
    conn = _patch_connection(monkeypatch, [{"classification": "HOT", "n": 4}])
    counts = queries.classification_counts(make="ford")
    assert counts == {"HOT": 4}
    sql, params = conn.cur.calls[0]
    assert "c.make = %(make)s" in sql
    assert params["make"] == "FORD"
    # Base predicates survive the rewrite.
    assert "c.classification != 'NOISE'" in sql
    assert queries.EXCLUDE_FILED_SQL in sql


def test_classification_counts_ignores_classification_filter(monkeypatch):
    conn = _patch_connection(monkeypatch, [{"classification": "WATCH", "n": 2}])
    queries.classification_counts(classification="HOT")
    sql, params = conn.cur.calls[0]
    assert "c.classification = %(classification)s" not in sql
    assert "classification" not in params


def test_classification_counts_old_call_form_still_works(monkeypatch):
    conn = _patch_connection(monkeypatch, [{"classification": "MONITOR", "n": 1}])
    assert queries.classification_counts(activity_window_days=90) == {"MONITOR": 1}
    sql, params = conn.cur.calls[0]
    assert "c.last_complaint_date >= %(floor)s" in sql
    assert "floor" in params
