"""HTTP-level coverage for POST /admin/check-filings.

The existing patch-A tests call `admin_check_filings()` as a plain function;
these go through the router with a real TestClient so the form parsing, the
`require_auth` dependency and the 303 redirect are all exercised. No database
connection is attempted: `_admin_busy` is an in-memory lock read, the filings
import is lazy, and the lifespan (which runs migrations) is never entered.

The redirect is *not* followed — `/admin` renders `admin_page`, whose
`_ticker_ctx` opens a database connection — so both POSTs pass
`follow_redirects=False` and assert the 303 plus its `Location` header.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from signalwarn.config import settings
from web import app as webapp
from web.app import app, require_auth


class _RecordingThread:
    """Stand-in for threading.Thread: records the launch, never starts."""

    instances: list["_RecordingThread"] = []

    def __init__(self, target=None, args=(), kwargs=None, daemon=True, name=None):
        self.target = target
        self.args = args
        self.kwargs = kwargs
        self.daemon = daemon
        self.name = name
        self.started = False
        _RecordingThread.instances.append(self)

    def start(self):
        self.started = True


@pytest.fixture
def client(monkeypatch):
    _RecordingThread.instances.clear()

    monkeypatch.setattr(webapp.threading, "Thread", _RecordingThread)
    # Belt and braces: nothing in this path may reach Postgres.
    monkeypatch.setattr(webapp, "_admin_busy", lambda _task_key: False)
    monkeypatch.setattr(webapp, "apply_pending", lambda: None)

    app.dependency_overrides[require_auth] = lambda: "jim"
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(require_auth, None)


def _last_launch():
    assert _RecordingThread.instances, "no background thread was launched"
    return _RecordingThread.instances[-1]


def test_check_filings_empty_form_uses_settings_recheck_days(client):
    resp = client.post("/admin/check-filings", data={}, follow_redirects=False)

    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin?msg=started"

    launch = _last_launch()
    assert launch.started is True
    assert launch.name == "check_filings"
    assert launch.kwargs["recheck_days"] == settings.filings_recheck_days
    assert launch.kwargs["min_score"] == 70
    assert launch.kwargs["matched_only"] is False
    # The status payload handed to _admin_run carries the same resolved values.
    assert launch.args[0] == "check_filings"
    assert launch.args[1]["recheck_days"] == settings.filings_recheck_days
    assert launch.args[1]["min_score"] == 70


def test_check_filings_explicit_recheck_days_wins(client):
    resp = client.post(
        "/admin/check-filings", data={"recheck_days": "7"}, follow_redirects=False
    )

    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin?msg=started"

    launch = _last_launch()
    assert launch.kwargs["recheck_days"] == 7
    assert launch.args[1]["recheck_days"] == 7
    assert launch.kwargs["min_score"] == 70
