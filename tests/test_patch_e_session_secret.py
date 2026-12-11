"""Patch E4: the session signing key is independent of the login password."""
from __future__ import annotations

import web.app as web_app


def test_session_secret_comes_from_settings(monkeypatch):
    monkeypatch.setattr(web_app.settings, "session_secret", "configured-secret")
    assert web_app._resolve_session_secret() == "configured-secret"


def test_session_secret_is_not_derived_from_password(monkeypatch):
    monkeypatch.setattr(web_app.settings, "session_secret", "")
    monkeypatch.setattr(web_app.settings, "signal_password", "hunter2")
    secret = web_app._resolve_session_secret()
    assert "hunter2" not in secret
    assert secret != "hunter2::" + web_app.settings.signal_username


def test_session_secret_random_when_unset(monkeypatch):
    monkeypatch.setattr(web_app.settings, "session_secret", "")
    first = web_app._resolve_session_secret()
    second = web_app._resolve_session_secret()
    assert first != second
    assert len(first) >= 32
