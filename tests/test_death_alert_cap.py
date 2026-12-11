"""Death-alert cap: on by default, rolls extras into one email, easy to turn off."""
from __future__ import annotations

from signalwarn import alerts
from signalwarn.config import Settings
from tests._fakes import FakeConn, fake_connection


def _rows(n):
    return [{"id": i, "model_year": 2024, "make": "FORD", "model": f"M{i}", "component": "AIR BAGS",
             "complaint_count": 3, "death_count": 1, "score": 40} for i in range(n)]


def _run(monkeypatch, n, cap=5, enabled=True):
    conn = FakeConn([_rows(n)])
    monkeypatch.setattr(alerts, "connection", fake_connection(conn))
    monkeypatch.setattr(alerts.settings, "death_alert_max_per_run", cap)
    monkeypatch.setattr(alerts.settings, "death_alert_cap_enabled", enabled)
    sent = []
    monkeypatch.setattr(alerts, "_send", lambda subj, html: sent.append((subj, html)))
    alerts.send_death_alerts()
    recorded = [p for sql, p in conn.cur.calls if "INSERT INTO alerts_sent" in sql]
    return sent, recorded


def test_defaults_cap_on_five():
    s = Settings(database_url="postgresql://x/y")
    assert s.death_alert_cap_enabled is True and s.death_alert_max_per_run == 5


def test_cap_bundles_extras_into_one_flagged_email(monkeypatch):
    sent, recorded = _run(monkeypatch, 8)
    assert len(sent) == 6 and len(recorded) == 8
    subj, html = sent[-1]
    assert "3 more" in subj and "Death-alert cap is ON" in html and "DEATH_ALERT_CAP_ENABLED=false" in html


def test_cap_disabled_sends_one_per_cluster(monkeypatch):
    sent, recorded = _run(monkeypatch, 8, enabled=False)
    assert len(sent) == 8 and len(recorded) == 8


def test_empty_max_means_unlimited():
    s = Settings(database_url="postgresql://x/y", death_alert_max_per_run="")
    assert s.death_alert_max_per_run is None


def test_under_cap_sends_singles_only(monkeypatch):
    sent, _ = _run(monkeypatch, 3)
    assert len(sent) == 3 and all("DEATH ALERT —" in s for s, _ in sent)
