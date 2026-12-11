"""Patch A — the filed-case check runs on the cron schedule, and the filings
code stops calling an unsearchable cluster "checked, no filing"."""
from __future__ import annotations

import importlib.util
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from click.testing import CliRunner
from pydantic import ValidationError

from signalwarn import filings_check
from signalwarn.config import Settings
from signalwarn.filings_check import filing_status_label
from tests._fakes import FakeConn, fake_connection

ROOT = Path(__file__).resolve().parents[1]


# ─── A1: settings ───────────────────────────────────────────────────────

def test_filings_settings_defaults():
    s = Settings(database_url="postgresql://x/y")
    assert s.filings_check_in_cron is True
    assert s.filings_min_score == 50
    assert s.filings_recheck_days == 30


def test_filings_settings_override_and_floor():
    s = Settings(database_url="postgresql://x/y",
                 filings_check_in_cron=False, filings_min_score=70,
                 filings_recheck_days=7)
    assert s.filings_check_in_cron is False
    assert s.filings_min_score == 70 and s.filings_recheck_days == 7
    with pytest.raises(ValidationError):
        Settings(database_url="postgresql://x/y", filings_recheck_days=0)


# ─── A3: filing_status_label ────────────────────────────────────────────

def test_filing_status_label_covers_every_state():
    assert filing_status_label(
        {"class_action_filed": True, "class_action_same_defect": True}
    ) == "filed - same defect"
    assert filing_status_label(
        {"class_action_filed": True, "class_action_same_defect": False}
    ) == "filed - vehicle only"
    assert filing_status_label(
        {"class_action_filed": False, "class_action_status": "unsearchable"}
    ) == "cannot be searched"
    assert filing_status_label(
        {"class_action_filed": False, "class_action_status": None,
         "class_action_checked_at": None}
    ) == "unknown - never checked"
    assert filing_status_label(
        {"class_action_filed": False, "class_action_status": None,
         "class_action_checked_at": datetime(2026, 11, 1, tzinfo=UTC)}
    ) == "no filing found"


def test_filing_status_label_a_filed_match_outranks_a_stale_marker():
    assert filing_status_label(
        {"class_action_filed": True, "class_action_same_defect": True,
         "class_action_status": "unsearchable"}
    ) == "filed - same defect"


def test_filing_status_label_empty_row_is_never_checked():
    assert filing_status_label({}) == "unknown - never checked"


# ─── A3: _mark_unsearchable ─────────────────────────────────────────────

def test_mark_unsearchable_writes_the_gap_state(monkeypatch):
    conn = FakeConn([])
    monkeypatch.setattr(filings_check, "connection", fake_connection(conn))

    filings_check._mark_unsearchable(42, dry_run=True)
    assert conn.cur.calls == []

    filings_check._mark_unsearchable(42, dry_run=False)
    sql, params = conn.cur.calls[-1]
    assert "'unsearchable'" in sql
    assert "class_action_filed = FALSE" in sql
    assert "class_action_checked_at" in sql
    assert params[-1] == 42


# ─── A3: run_check_filings routes unsearchable clusters ─────────────────

class _FakeClient:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_unsearchable_component_is_not_recorded_as_checked(monkeypatch):
    cluster = {"id": 11, "make": "FORD", "model": "F-150", "model_year": 2024,
               "is_multi_year": False, "component": None,
               "classification": "HOT", "score": 80}
    monkeypatch.setattr(filings_check, "connection",
                        fake_connection(FakeConn([[cluster]])))
    monkeypatch.setattr(filings_check, "build_query",
                        lambda make, model, component: None)
    monkeypatch.setattr(filings_check, "CourtListenerClient", _FakeClient)
    monkeypatch.setattr(filings_check, "recalculate_cluster", lambda conn, cid: None)

    unsearchable: list = []
    checked: list = []
    monkeypatch.setattr(
        filings_check, "_mark_unsearchable",
        lambda cid, *, dry_run: unsearchable.append((cid, dry_run)),
    )
    monkeypatch.setattr(
        filings_check, "_mark_checked",
        lambda cid, **kw: checked.append((cid, kw)),
    )

    summary = filings_check.run_check_filings(min_score=50, recheck_days=30)

    assert unsearchable == [(11, False)]
    assert checked == []
    assert summary["checked"] == 1 and summary["skipped"] == 1
    assert summary["matched"] == 0 and summary["errors"] == 0


# ─── A2: scripts/run_ingestion.py ───────────────────────────────────────

class _IngestResult:
    ingested = 7
    skipped = 2
    clusters_touched = 3
    errors: list = []


def _load_ingestion():
    """Load scripts/run_ingestion.py as its own module so each test can
    monkeypatch the names it looks up."""
    name = "run_ingestion_under_test"
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "scripts" / "run_ingestion.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _wire(monkeypatch, mod, *, token="tok", cron=True, min_score=50,
          recheck_days=30, boom=None):
    """Patch every collaborator main() looks up; record the call order."""
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(mod.settings, "filings_check_in_cron", cron)
    monkeypatch.setattr(mod.settings, "courtlistener_api_token", token)
    monkeypatch.setattr(mod.settings, "filings_min_score", min_score)
    monkeypatch.setattr(mod.settings, "filings_recheck_days", recheck_days)
    monkeypatch.setattr(mod.settings, "anthropic_api_key", "sk-test")
    monkeypatch.setattr(mod.settings, "memo_max_per_run", 5)

    monkeypatch.setattr(mod, "run_daily_ingestion", lambda **kw: _IngestResult())
    monkeypatch.setattr(mod, "rescore_all_clusters", lambda: 4)

    def _filings(**kw):
        calls.append(("filings", kw))
        if boom is not None:
            raise boom
        return {"checked": 3, "matched": 1, "skipped": 0, "errors": 0}

    monkeypatch.setattr(mod, "run_check_filings", _filings)
    monkeypatch.setattr(mod, "run_memo_pass",
                        lambda cap: calls.append(("memos", cap)) or (2, 1))
    monkeypatch.setattr(mod, "send_death_alerts", lambda: calls.append(("death", None)))
    monkeypatch.setattr(mod, "send_daily_digest", lambda: calls.append(("digest", None)))
    return calls


def _run(mod, argv):
    result = CliRunner().invoke(mod.main, argv)
    assert result.exit_code == 0, result.output
    return result


def test_empty_token_skips_check_with_warning(monkeypatch, caplog):
    mod = _load_ingestion()
    calls = _wire(monkeypatch, mod, token="")
    with caplog.at_level(logging.WARNING, logger="signal.ingest"):
        _run(mod, [])
    assert [c[0] for c in calls] == ["memos", "death", "digest"]
    assert "not set" in caplog.text
    assert "filed-case check skipped" in caplog.text


def test_check_runs_before_memos_with_configured_args(monkeypatch):
    mod = _load_ingestion()
    calls = _wire(monkeypatch, mod, min_score=62, recheck_days=14)
    _run(mod, [])
    assert [c[0] for c in calls][:2] == ["filings", "memos"]
    assert calls[0][1] == {"min_score": 62, "recheck_days": 14}


def test_check_failure_is_not_fatal(monkeypatch, caplog):
    mod = _load_ingestion()
    calls = _wire(monkeypatch, mod, boom=RuntimeError("courtlistener 503"))
    with caplog.at_level(logging.WARNING, logger="signal.ingest"):
        _run(mod, [])
    assert [c[0] for c in calls][:3] == ["filings", "memos", "death"]
    assert "courtlistener 503" in caplog.text


def test_skip_filings_flag(monkeypatch):
    mod = _load_ingestion()
    calls = _wire(monkeypatch, mod)
    _run(mod, ["--skip-filings"])
    assert [c[0] for c in calls] == ["memos", "death", "digest"]


def test_cron_disabled_skips_check(monkeypatch):
    mod = _load_ingestion()
    calls = _wire(monkeypatch, mod, cron=False)
    _run(mod, [])
    assert [c[0] for c in calls] == ["memos", "death", "digest"]


# ─── A4: /admin/check-filings ───────────────────────────────────────────

def _admin_call(monkeypatch, recheck_days):
    from web import app as webapp

    started: dict = {}

    class _Thread:
        def __init__(self, target, args, kwargs, daemon=True, name=None):
            started["target"] = target
            started["args"] = args
            started["kwargs"] = kwargs

        def start(self):
            started["started"] = True

    monkeypatch.setattr(webapp.threading, "Thread", _Thread)
    monkeypatch.setattr(webapp.settings, "filings_recheck_days", 21)
    with webapp._admin_lock:
        webapp._admin_status["check_filings"]["state"] = "idle"

    webapp.admin_check_filings(
        request=None, user="jim", min_score=70, matched_only=False,
        recheck_days=recheck_days,
    )
    return started


def test_admin_check_filings_defaults_to_settings_recheck_days(monkeypatch):
    started = _admin_call(monkeypatch, None)
    assert started["started"] is True
    assert started["kwargs"]["recheck_days"] == 21
    assert started["args"][1]["recheck_days"] == 21


def test_admin_check_filings_honours_explicit_recheck_days(monkeypatch):
    started = _admin_call(monkeypatch, 5)
    assert started["kwargs"]["recheck_days"] == 5
    assert started["args"][1]["recheck_days"] == 5
