"""Patch C — recall/investigation dates, and the investigation flag reset."""
from __future__ import annotations

from datetime import date
from pathlib import Path

from signalwarn import historical
from signalwarn.flatfile import FlatInvestigation, FlatRecall, iter_recalls

try:  # tests/ may or may not be a package
    from tests._fakes import FakeConn, fake_connection
except ImportError:  # pragma: no cover
    from _fakes import FakeConn, fake_connection

REPO_ROOT = Path(__file__).resolve().parents[1]


# ─── C1: iter_recalls report_date parsing ───────────────────────────────

def _write(tmp_path: Path, name: str, lines: list[str]) -> Path:
    p = tmp_path / name
    p.write_bytes(("\n".join(lines)).encode("latin-1"))
    return p


def _rcl_row(overrides: dict[int, str] | None = None, n_fields: int = 29) -> str:
    row = [""] * n_fields
    defaults: dict[int, str] = {
        0: "1",
        1: "23V123000",        # CAMPNO
        2: "FORD",             # MAKETXT
        3: "F-150,F-250",      # MODELTXT
        4: "2023",             # YEARTXT
        6: "POWER TRAIN",      # COMPNAME
    }
    if overrides:
        defaults.update(overrides)
    for i, v in defaults.items():
        row[i] = str(v)
    return "\t".join(row)


def test_report_date_comes_from_field_index_15(tmp_path):
    f = _write(tmp_path, "FLAT_RCL.txt", [_rcl_row({15: "20230515", 16: "20230601"})])
    [r] = list(iter_recalls(f))
    assert r.report_date == date(2023, 5, 15)


def test_report_date_falls_back_to_field_index_16(tmp_path):
    f = _write(tmp_path, "FLAT_RCL.txt", [_rcl_row({15: "", 16: "20230601"})])
    [r] = list(iter_recalls(f))
    assert r.report_date == date(2023, 6, 1)


def test_report_date_falls_back_when_field_15_is_zero(tmp_path):
    f = _write(tmp_path, "FLAT_RCL.txt", [_rcl_row({15: "00000000", 16: "20230601"})])
    [r] = list(iter_recalls(f))
    assert r.report_date == date(2023, 6, 1)


def test_report_date_is_none_when_both_date_fields_empty(tmp_path):
    f = _write(tmp_path, "FLAT_RCL.txt", [_rcl_row()])
    [r] = list(iter_recalls(f))
    assert r.report_date is None
    assert r.campaign_no == "23V123000"


def test_short_line_has_no_report_date(tmp_path):
    # 7 fields: past the `len(f) < 7` guard but no index 15/16 at all.
    short = "\t".join(["1", "23V123000", "FORD", "F-150", "2023", "", "POWER TRAIN"])
    f = _write(tmp_path, "FLAT_RCL.txt", [short])
    [r] = list(iter_recalls(f))
    assert r.report_date is None
    assert r.models == ["F-150"]


def test_sixteen_field_line_with_empty_date_is_none(tmp_path):
    f = _write(tmp_path, "FLAT_RCL.txt", [_rcl_row({15: ""}, n_fields=16)])
    [r] = list(iter_recalls(f))
    assert r.report_date is None


def test_report_date_defaults_to_none():
    r = FlatRecall("1", "23V123000", "FORD", ["F-150"], 2023, "POWER TRAIN")
    assert r.report_date is None


# ─── C3: historical flag SQL ────────────────────────────────────────────

def _patched(monkeypatch, records, iterator_name: str) -> FakeConn:
    """Wire `historical` to fakes; return the recording connection."""
    conn = FakeConn(rows=[[{"id": 7, "changed": True}]])
    monkeypatch.setattr(historical, "connection", fake_connection(conn))
    monkeypatch.setattr(historical, "recalculate_cluster", lambda conn_, cid: None)
    monkeypatch.setattr(
        historical, "_tracked_makes_and_models", lambda: {"FORD": {"F-150"}}
    )
    monkeypatch.setattr(historical, "normalize_component", lambda raw: raw)
    monkeypatch.setattr(historical, iterator_name, lambda path: iter(records))
    return conn


def test_recall_update_uses_least_coalesce_for_first_date(monkeypatch):
    recalls = [
        FlatRecall(
            "1", "23V123000", "FORD", ["F-150"], 2023, "POWER TRAIN",
            date(2023, 5, 15),
        )
    ]
    conn = _patched(monkeypatch, recalls, "iter_recalls")

    assert historical.apply_recall_flags(Path("FLAT_RCL.txt")) == 1

    sql, params = conn.cur.calls[0]
    assert "recall_issued = TRUE" in sql
    assert "LEAST(COALESCE(recall_first_date, %s), %s)" in sql
    assert "recall_first_date = m.new_date" in sql
    assert params == (
        date(2023, 5, 15), date(2023, 5, 15),
        "FORD", "F-150", "POWER TRAIN",
        2023, 2023,
    )


def test_recall_update_parameter_types_follow_placeholder_order(monkeypatch):
    recalls = [
        FlatRecall(
            "1", "23V123000", "FORD", ["F-150"], 2023, "POWER TRAIN",
            date(2023, 5, 15),
        )
    ]
    conn = _patched(monkeypatch, recalls, "iter_recalls")

    historical.apply_recall_flags(Path("FLAT_RCL.txt"))

    sql, params = conn.cur.calls[0]
    assert sql.count("%s") == len(params) == 7
    assert isinstance(params[0], date)
    assert isinstance(params[1], date)
    assert all(isinstance(params[i], str) for i in (2, 3, 4))
    assert all(isinstance(params[i], int) for i in (5, 6))


def test_recall_without_a_date_omits_the_date_clause(monkeypatch):
    recalls = [
        FlatRecall("1", "23V123000", "FORD", ["F-150"], 2023, "POWER TRAIN", None)
    ]
    conn = _patched(monkeypatch, recalls, "iter_recalls")

    historical.apply_recall_flags(Path("FLAT_RCL.txt"))

    assert len(conn.cur.calls) == 1  # recalls never reset
    sql, params = conn.cur.calls[0]
    assert "LEAST" not in sql
    assert params == ("FORD", "F-150", "POWER TRAIN", 2023, 2023)


def test_investigation_stamps_opened_date(monkeypatch):
    invs = [
        FlatInvestigation(
            "PE23001", "FORD", ["F-150"], 2023, "POWER TRAIN",
            date(2023, 12, 15), None,
        )
    ]
    conn = _patched(monkeypatch, invs, "iter_investigations")

    assert historical.apply_investigation_flags(Path("FLAT_INV.txt")) == 1

    sql, params = conn.cur.calls[0]
    assert "nhtsa_investigation_open = TRUE" in sql
    assert "LEAST(COALESCE(investigation_opened_date, %s), %s)" in sql
    assert "investigation_opened_date = m.new_date" in sql
    assert params == (
        date(2023, 12, 15), date(2023, 12, 15),
        "FORD", "F-150", "POWER TRAIN",
        2023, 2023,
    )


def test_closed_investigation_clears_the_flag_with_clear_closed(monkeypatch):
    invs = [
        FlatInvestigation(
            "PE23001", "FORD", ["F-150"], 2023, "POWER TRAIN",
            date(2023, 12, 15), date(2024, 6, 1),
        )
    ]
    conn = _patched(monkeypatch, invs, "iter_investigations")
    conn.cur.rows[:] = [
        [{"make": "FORD", "model": "F-150", "component": "POWER TRAIN"}],
        [{"id": 7}],
    ]

    n = historical.apply_investigation_flags(
        Path("FLAT_INV.txt"), all_makes=True, clear_closed=True
    )

    assert n == 1
    assert len(conn.cur.calls) == 2  # known-keys read, then the clear
    clear_sql, _ = conn.cur.calls[1]
    assert "nhtsa_investigation_open = FALSE" in clear_sql


# ─── C2: schema ─────────────────────────────────────────────────────────

def test_pending_migration_adds_the_two_date_columns():
    from signalwarn.migrations import PENDING

    matches = [entry for entry in PENDING if "recall_first_date" in entry[1]]
    assert len(matches) == 1
    desc, sql = matches[0]
    assert "2026-12-10" in desc
    for col in (
        "recall_first_date DATE",
        "investigation_opened_date DATE",
    ):
        assert col in sql
    assert sql.count("ADD COLUMN IF NOT EXISTS") == 2


def test_initial_schema_clusters_table_has_the_date_columns():
    text = (REPO_ROOT / "migrations" / "001_initial_schema.sql").read_text()
    for col in (
        "recall_first_date     DATE",
        "investigation_opened_date DATE",
    ):
        assert col in text
