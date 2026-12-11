"""R2-A — the filings summary separates "could not be searched" from the rest
of the skipped set, and the cluster page shows the filing status label."""
from __future__ import annotations

import logging
from pathlib import Path

from signalwarn import filings_check
from tests._fakes import FakeConn, fake_connection

ROOT = Path(__file__).resolve().parents[1]


# ─── fakes ──────────────────────────────────────────────────────────────

class _FakeClient:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Filing:
    url = "https://example.test/case"
    case_name = "Doe v. FORD"
    court = "W.D. Mich."
    date_filed = "2026-01-05"
    date_terminated = None
    status = "pending"


def _cluster(cid: int, component: str | None) -> dict:
    return {"id": cid, "make": "FORD", "model": "F-150", "model_year": 2024,
            "is_multi_year": False, "component": component,
            "classification": "HOT", "score": 80}


def _wire(monkeypatch, clusters: list, *, filings: dict):
    """Patch every collaborator `run_check_filings` looks up.

    `FakeConn` answers the cluster SELECT with `clusters` and the rescore
    SELECT with an empty list, so no database is needed.
    """
    monkeypatch.setattr(filings_check, "connection",
                        fake_connection(FakeConn([clusters, []])))
    monkeypatch.setattr(
        filings_check, "build_query",
        lambda make, model, component: None if component is None
        else f"{make} {model} {component}",
    )
    monkeypatch.setattr(filings_check, "CourtListenerClient", _FakeClient)
    monkeypatch.setattr(
        filings_check, "find_class_action",
        lambda client, make, model, component, model_year=None:
        filings.get(component),
    )
    monkeypatch.setattr(filings_check, "same_defect_override",
                        lambda filing, *, all_years: False)
    monkeypatch.setattr(filings_check, "names_defect",
                        lambda filing, component: True)
    monkeypatch.setattr(filings_check, "status_override", lambda filing: None)
    monkeypatch.setattr(filings_check, "correction_notes", lambda filing: [])
    monkeypatch.setattr(filings_check, "recalculate_cluster",
                        lambda conn, cid: None)

    unsearchable: list = []
    checked: list = []
    monkeypatch.setattr(
        filings_check, "_mark_unsearchable",
        lambda cid, *, dry_run: unsearchable.append(cid),
    )
    monkeypatch.setattr(
        filings_check, "_mark_checked",
        lambda cid, **kw: checked.append((cid, kw)),
    )
    return unsearchable, checked


# ─── R2-A.7: summary counts the gap separately ──────────────────────────

def test_skipped_unsearchable_counts_one_unsearchable_cluster(monkeypatch, caplog):
    clusters = [_cluster(11, None), _cluster(12, "TAKE-OFF ROOF")]
    filings = {"TAKE-OFF ROOF": _Filing()}
    unsearchable, checked = _wire(monkeypatch, clusters, filings=filings)

    with caplog.at_level(logging.INFO, logger="signalwarn.filings_check"):
        summary = filings_check.run_check_filings(min_score=50, recheck_days=30)

    # The gap cluster is recorded as unsearchable; the searchable one is checked.
    assert unsearchable == [11]
    assert [cid for cid, _kw in checked] == [12]

    assert summary["checked"] == 2
    assert summary["matched"] == 1
    assert summary["errors"] == 0
    # `skipped` stays the total; the unsearchable subset is broken out.
    assert summary["skipped"] == 1
    assert summary["skipped_unsearchable"] == 1
    # …and the final log line reports it.
    assert "1 unsearchable" in caplog.text


def test_skipped_unsearchable_is_zero_when_everything_was_searched(monkeypatch):
    clusters = [_cluster(12, "TAKE-OFF ROOF")]
    filings = {"TAKE-OFF ROOF": _Filing()}
    _wire(monkeypatch, clusters, filings=filings)

    summary = filings_check.run_check_filings(min_score=50, recheck_days=30)

    assert summary["skipped"] == 0
    assert summary["skipped_unsearchable"] == 0
    assert summary["matched"] == 1


def test_empty_run_summary_still_has_the_key(monkeypatch):
    monkeypatch.setattr(filings_check, "connection",
                        fake_connection(FakeConn([[]])))

    summary = filings_check.run_check_filings(min_score=50)

    assert summary["skipped"] == 0
    assert summary["skipped_unsearchable"] == 0


# ─── R2-A.8: the template helper ────────────────────────────────────────

def _helper():
    from web import app as webapp

    return webapp.templates.env.globals["filing_status_label"]


def test_template_helper_labels_a_filed_same_defect_row():
    helper = _helper()
    assert helper({"class_action_filed": True, "class_action_same_defect": True}) \
        == "filed - same defect"


def test_template_helper_labels_a_never_checked_row():
    helper = _helper()
    assert helper({}) == "unknown - never checked"
    assert helper({"class_action_filed": False, "class_action_status": None,
                   "class_action_checked_at": None}) == "unknown - never checked"


def test_cluster_page_renders_the_filing_status_pill():
    src = (ROOT / "web" / "templates" / "cluster.html").read_text(encoding="utf-8")
    assert "Filing status: {{ filing_status_label(cluster) }}" in src
    # Grey, small pill — same shape as the filed pills beside it.
    assert 'class="pill text-zinc-400 ring-zinc-500/30"' in src
