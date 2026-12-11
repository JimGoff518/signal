"""Integration coverage for the NHTSA investigation flag against real Postgres.

`apply_investigation_flags` differs from `apply_recall_flags` in two ways that
need real SQL to prove:

  * with ``clear_closed`` (``clear_stale`` in _apply_flag) a probe NHTSA has
    *closed* clears the flag instead of leaving it set;
  * it stamps ``investigation_opened_date`` from ``open_date`` (not
    ``report_date``), via LEAST(COALESCE(col, date), date).

Skipped unless SIGNAL_TEST_DATABASE_URL is set.
"""
from __future__ import annotations

import os
import uuid
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import psycopg
import pytest
from psycopg.rows import dict_row

from signalwarn import historical, migrations
from signalwarn.flatfile import FlatInvestigation, is_investigation_open

TEST_DATABASE_URL = os.environ.get("SIGNAL_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="SIGNAL_TEST_DATABASE_URL is not set",
)


def _psycopg_url(raw: str) -> str:
    prefix = "postgresql+psycopg://"
    if raw.startswith(prefix):
        return "postgresql://" + raw[len(prefix):]
    return raw


def _connection_factory(raw_url: str):
    @contextmanager
    def _connection():
        conn = psycopg.connect(_psycopg_url(raw_url), row_factory=dict_row)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    return _connection


def _apply_investigation_flag(iterator) -> int:
    """Call _apply_flag exactly the way apply_investigation_flags does."""
    return historical._apply_flag(
        Path("FLAT_INV.txt"),
        lambda _path: iter(iterator),
        column="nhtsa_investigation_open",
        is_open=is_investigation_open,
        date_attr="open_date",
        date_column="investigation_opened_date",
        all_makes=True,
        clear_stale=True,
    )


def test_investigation_flag_sets_and_resets_on_real_postgres(monkeypatch):
    url = TEST_DATABASE_URL
    assert url is not None  # guarded by pytestmark

    connection = _connection_factory(url)
    monkeypatch.setattr(historical, "connection", connection)
    monkeypatch.setattr(migrations, "connection", connection)
    monkeypatch.setattr(historical, "recalculate_cluster", lambda conn, cid: None)
    monkeypatch.setattr(
        historical, "_tracked_makes_and_models", lambda: {"FORD": {"F-150"}}
    )
    monkeypatch.setattr(historical, "normalize_component", lambda raw: raw)

    migrations.apply_pending()

    cluster_key = f"test-r3-investigation-postgres-{uuid.uuid4()}"
    cluster_id: int | None = None
    try:
        with psycopg.connect(_psycopg_url(url), row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO clusters (cluster_key, make, model, model_year, component)
                    VALUES (%s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    (cluster_key, "FORD", "F-150", 2019, "POWER TRAIN"),
                )
                row = cur.fetchone()
                assert row is not None
                cluster_id = row["id"]
            conn.commit()

        # ── 1. An OPEN investigation (close_date is None) sets the flag and
        #       stamps the open date.
        open_inv = FlatInvestigation(
            action_number="R3TEST-OPEN",
            make="FORD",
            models=["F-150"],
            model_year=2019,
            component_raw="POWER TRAIN",
            open_date=date(2021, 3, 1),
            close_date=None,
        )
        assert is_investigation_open(open_inv) is True

        _apply_investigation_flag([open_inv])

        with psycopg.connect(_psycopg_url(url), row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT nhtsa_investigation_open, investigation_opened_date
                      FROM clusters WHERE id = %s
                    """,
                    (cluster_id,),
                )
                row = cur.fetchone()
        assert row is not None
        assert row["nhtsa_investigation_open"] is True
        assert row["investigation_opened_date"] == date(2021, 3, 1)

        # ── 2. The SAME probe now closed (CDATE present) must clear the flag:
        #       the closed record is skipped by is_investigation_open and
        #       clear_stale clears clusters no open record matched.
        closed_inv = FlatInvestigation(
            action_number="R3TEST-OPEN",
            make="FORD",
            models=["F-150"],
            model_year=2019,
            component_raw="POWER TRAIN",
            open_date=date(2021, 3, 1),
            close_date=date(2022, 1, 1),
        )
        assert is_investigation_open(closed_inv) is False

        _apply_investigation_flag([closed_inv])

        with psycopg.connect(_psycopg_url(url), row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT nhtsa_investigation_open, investigation_opened_date
                      FROM clusters WHERE id = %s
                    """,
                    (cluster_id,),
                )
                row = cur.fetchone()
        assert row is not None
        assert row["nhtsa_investigation_open"] is False
    finally:
        if cluster_id is not None:
            with psycopg.connect(_psycopg_url(url)) as conn:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM clusters WHERE id = %s", (cluster_id,))
                conn.commit()
