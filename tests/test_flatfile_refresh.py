"""Flat-file refresh: selection, merging, download safety, ingestion wiring."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date

import pytest

from signalwarn import flatfile_refresh as fr
from signalwarn import ingestion as ing
from signalwarn.flatfile import FlatComplaint
from signalwarn.nhtsa import Complaint


def _row(odi="1", make="FORD", model="EXPLORER", year=2026, comp="AIR BAGS", filed=date(2026, 12, 1),
         injuries=0, deaths=0, crash=False, fire=False, ptype="V"):
    return FlatComplaint(odi, "Ford", make, model, year, comp, None, filed, None,
                         crash, fire, injuries, deaths, "d", "TX", ptype)


SINCE = date(2026, 6, 1)


def test_all_coverage_keeps_untracked_models_and_year_2026():
    rows = [_row("1"), _row("2", make="HONDA", model="ODYSSEY", year=2026)]
    out, stats = fr.select_complaints(rows, since=SINCE, model_years=ing.model_years(date(2026, 12, 11)))
    assert {c.odi_number for c in out} == {"1", "2"}
    assert stats.untracked == 0


def test_tracked_coverage_drops_untracked():
    rows = [_row("1"), _row("2", make="HONDA", model="ODYSSEY")]
    out, stats = fr.select_complaints(rows, since=SINCE, model_years=[2026],
                                      tracked=ing.tracked_makes_and_models())
    assert [c.odi_number for c in out] == ["1"] and stats.untracked == 1


def test_filters_non_vehicle_old_and_out_of_range_years():
    rows = [_row("t", ptype="T"), _row("old", filed=date(2026, 1, 1)),
            _row("yr", year=2010), _row("nodate", filed=None), _row("ok")]
    out, stats = fr.select_complaints(rows, since=SINCE, model_years=range(2015, 2028))
    assert [c.odi_number for c in out] == ["ok"]
    assert (stats.not_vehicle, stats.outside_model_years) == (1, 1) and stats.outside_window == 2


def test_multi_component_rows_merge_into_one_complaint():
    rows = [_row("9", comp="AIR BAGS", injuries=1), _row("9", comp="STRUCTURE", deaths=1, fire=True),
            _row("9", comp="AIR BAGS", crash=True)]
    out, _ = fr.select_complaints(rows, since=SINCE, model_years=[2026])
    assert len(out) == 1
    c = out[0]
    assert c.component_raw == "AIR BAGS,STRUCTURE"
    assert (c.injuries, c.deaths, c.crash, c.fire) == (1, 1, True, True)


def test_model_years_run_through_next_year():
    assert ing.model_years(date(2026, 12, 11))[-1] == 2027
    assert ing.model_years(date(2026, 12, 11))[0] == 2015
    assert 2026 in {y for _, _, y in ing.tracked_vehicle_combos()}


def test_download_non_200_raises_and_leaves_no_file(tmp_path, monkeypatch):
    class R:
        status_code = 404
        def __enter__(self): return self
        def __exit__(self, *a): return False
    monkeypatch.setattr(fr.httpx, "stream", lambda *a, **k: R())
    with pytest.raises(fr.FlatFileError, match="HTTP 404"):
        fr.download_fresh("https://x.test/a.zip", tmp_path)
    assert list(tmp_path.iterdir()) == []


# ─── ingestion wiring ───────────────────────────────────────────────────

class _Cur:
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def execute(self, *a, **k): pass
    def fetchone(self): return {"id": 1}
    def fetchall(self): return []


class _Conn:
    def cursor(self): return _Cur()
    def commit(self): pass
    def rollback(self): pass


@contextmanager
def _fake_conn():
    yield _Conn()


def _comp(odi, filed=date(2026, 12, 1)):
    return Complaint(odi, "Ford", "FORD", "EXPLORER", 2026, "AIR BAGS", None, filed, None,
                     False, False, 0, 0, "d", "TX")


def _patch(monkeypatch, inserted):
    monkeypatch.setattr(ing, "connection", _fake_conn)
    monkeypatch.setattr(ing, "_insert_complaint",
                        lambda conn, c: inserted.append(c.odi_number) or len(inserted))
    monkeypatch.setattr(ing, "upsert_clusters_for_complaint", lambda *a, **k: [1])
    monkeypatch.setattr(ing, "recalculate_cluster", lambda *a, **k: None)


def test_flatfile_source_ingests_and_refreshes_flags(monkeypatch):
    inserted: list[str] = []
    _patch(monkeypatch, inserted)
    monkeypatch.setattr(ing, "load_flatfile_complaints",
                        lambda *a, **k: ([_comp("A"), _comp("B"), _comp("OLD", date(2025, 5, 1))], None))
    monkeypatch.setattr(ing, "refresh_flags", lambda *a, **k: {"recall_clusters_changed": 2})
    r = ing.run_daily_ingestion(lookback_days=30, source="flatfile")
    assert inserted == ["A", "B"] and r.source == "flatfile" and r.skipped == 1
    assert r.flags == {"recall_clusters_changed": 2} and r.errors == []


def test_flatfile_failure_falls_back_to_api_and_records_error(monkeypatch):
    inserted: list[str] = []
    _patch(monkeypatch, inserted)

    def boom(*a, **k):
        raise fr.FlatFileError("down")
    monkeypatch.setattr(ing, "load_flatfile_complaints", boom)
    monkeypatch.setattr(ing, "tracked_vehicle_combos", lambda: [("FORD", "EXPLORER", 2026)])

    class Client:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def complaints_filed_since(self, *a): return [_comp("API1")]
    monkeypatch.setattr(ing, "NHTSAClient", Client)
    r = ing.run_daily_ingestion(lookback_days=30, source="flatfile")
    assert r.source == "api" and inserted == ["API1"]
    assert any("fell back to NHTSA API" in e for e in r.errors)


def test_api_errors_are_counted_not_treated_as_empty(monkeypatch):
    inserted: list[str] = []
    _patch(monkeypatch, inserted)
    monkeypatch.setattr(ing, "tracked_vehicle_combos", lambda: [("FORD", "EXPLORER", 2026)])

    class Client:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def complaints_filed_since(self, *a): raise RuntimeError("HTTP 400")
    monkeypatch.setattr(ing, "NHTSAClient", Client)
    r = ing.run_daily_ingestion(lookback_days=30, source="api")
    assert inserted == [] and len(r.errors) == 1 and "EXPLORER 2026" in r.errors[0]
