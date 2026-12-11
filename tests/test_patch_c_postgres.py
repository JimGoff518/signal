"""Integration coverage for patch C recall date SQL against real Postgres."""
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
from signalwarn.flatfile import FlatRecall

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


def test_apply_flag_updates_real_postgres(monkeypatch):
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

    cluster_key = f"test-patch-c-postgres-{uuid.uuid4()}"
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

        recall = FlatRecall(
            "1",
            "20V000000",
            "FORD",
            ["F-150"],
            2019,
            "POWER TRAIN",
            date(2020, 5, 1),
        )
        historical._apply_flag(
            Path("FLAT_RCL.txt"),
            lambda _path: iter([recall]),
            column="recall_issued",
            is_open=lambda _record: True,
            date_attr="report_date",
            date_column="recall_first_date",
        )

        with psycopg.connect(_psycopg_url(url), row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT recall_issued, recall_first_date FROM clusters WHERE id = %s",
                    (cluster_id,),
                )
                row = cur.fetchone()
        assert row is not None
        assert row["recall_issued"] is True
        assert row["recall_first_date"] == date(2020, 5, 1)
    finally:
        if cluster_id is not None:
            with psycopg.connect(_psycopg_url(url)) as conn:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM clusters WHERE id = %s", (cluster_id,))
                conn.commit()
