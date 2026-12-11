"""Historical bulk import.

Loads NHTSA's complete complaint, recall, and investigation flat files into
Postgres so the dashboard launches with years of pre-clustered, pre-scored
data instead of an empty page.

Run once on initial deployment, then `run_ingestion.py` keeps it fresh.
"""
from __future__ import annotations

import logging
import urllib.request
from pathlib import Path

from signalwarn.clustering import recalculate_cluster, upsert_clusters_for_complaint
from signalwarn.db import connection
from signalwarn.flatfile import (
    iter_complaints,
    iter_investigations,
    iter_recalls,
)
from signalwarn.ingestion import TRACKED_VEHICLES
from signalwarn.lane_a_window import LANE_A_MIN_FILED_DATE, is_eligible_lane_a_filed_date
from signalwarn.normalize import normalize_component

log = logging.getLogger(__name__)

CMPL_URL = "https://static.nhtsa.gov/odi/ffdd/cmpl/FLAT_CMPL.zip"
RCL_URL = "https://static.nhtsa.gov/odi/ffdd/rcl/FLAT_RCL_POST_2010.zip"
INV_URL = "https://static.nhtsa.gov/odi/ffdd/inv/FLAT_INV.zip"
# Lane A filed-date floor (2026-10-01 lock). Model-year range is unchanged
# in TRACKED_VEHICLES / MODEL_YEARS; this only gates complaint *filed* date.
EARLIEST_FILED_DATE = LANE_A_MIN_FILED_DATE
INSERT_BATCH = 5000


def _tracked_makes_and_models() -> dict[str, set[str]]:
    """Return {make: set(models)} for the Phase 1 watch list."""
    return {make: set(models) for make, models in TRACKED_VEHICLES}


def _is_tracked(tracked: dict[str, set[str]], make: str, model: str) -> bool:
    models = tracked.get(make.upper())
    if not models:
        return False
    # Match on prefix so "F-150 SUPERCREW" still maps to "F-150".
    m_upper = model.upper()
    return any(m_upper == m or m_upper.startswith(m + " ") for m in models)


def _download_if_missing(url: str, dest: Path, label: str, *, force: bool = False) -> Path:
    """Fetch `url` to `dest` unless `dest` already exists (or `force`)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and not force:
        log.info("%s already present at %s — skipping download", dest.name, dest)
        return dest
    log.info("Downloading %s → %s (%s)…", url, dest, label)
    urllib.request.urlretrieve(url, dest)  # noqa: S310 — known NHTSA URL
    log.info("Downloaded %s bytes", dest.stat().st_size)
    return dest


def download_complaints_flat_file(dest: Path, *, force: bool = False) -> Path:
    """Download FLAT_CMPL.zip from NHTSA if it's not already present (or `force`)."""
    return _download_if_missing(CMPL_URL, dest, "a few hundred MB", force=force)


def download_recalls_flat_file(dest: Path, *, force: bool = False) -> Path:
    """Download FLAT_RCL_POST_2010.zip from NHTSA if it's not already present (or `force`)."""
    return _download_if_missing(RCL_URL, dest, "~15 MB", force=force)


def download_investigations_flat_file(dest: Path, *, force: bool = False) -> Path:
    """Download FLAT_INV.zip from NHTSA if it's not already present (or `force`)."""
    return _download_if_missing(INV_URL, dest, "~4 MB", force=force)


# ─── Complaints ─────────────────────────────────────────────────────────

def import_complaints(complaints_path: Path) -> tuple[int, int]:
    """Bulk-load filtered complaints. Returns (inserted, skipped)."""
    tracked = _tracked_makes_and_models()

    inserted = skipped = 0
    batch: list[tuple] = []
    cluster_jobs: list[tuple[str, str, str, int, str]] = []

    log.info("Streaming complaints from %s", complaints_path)
    with connection() as conn:
        for c in iter_complaints(complaints_path):
            if not _is_tracked(tracked, c.make, c.model):
                skipped += 1
                continue
            if not is_eligible_lane_a_filed_date(c.date_complaint_filed):
                skipped += 1
                continue
            component = normalize_component(c.component_raw)
            batch.append(
                (
                    c.odi_number, c.manufacturer, c.make, c.model, c.model_year,
                    c.component_raw, component, c.date_of_incident,
                    c.date_complaint_filed, c.vin, c.crash, c.fire,
                    c.injuries, c.deaths, c.description, c.state,
                )
            )
            cluster_jobs.append((c.odi_number, c.make, c.model, c.model_year, component))
            if len(batch) >= INSERT_BATCH:
                inserted += _flush_complaint_batch(conn, batch, cluster_jobs)
                batch.clear()
                cluster_jobs.clear()
                if inserted % 5000 == 0:
                    log.info("  …%s complaints inserted so far", inserted)

        if batch:
            inserted += _flush_complaint_batch(conn, batch, cluster_jobs)

    log.info("Complaints import complete: inserted=%s skipped=%s", inserted, skipped)
    return inserted, skipped


def _flush_complaint_batch(
    conn,
    batch: list[tuple],
    cluster_jobs: list[tuple[str, str, str, int, str]],
) -> int:
    """Insert a batch of complaints and attach each to its clusters."""
    inserted_ids: dict[str, int] = {}
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO complaints (
              odi_number, manufacturer, make, model, model_year,
              component_raw, component, date_of_incident, date_complaint_filed,
              vin, crash, fire, injuries, deaths, description, state
            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (odi_number) DO NOTHING
            """,
            batch,
        )
        odi_numbers = [row[0] for row in batch]
        cur.execute(
            "SELECT id, odi_number FROM complaints WHERE odi_number = ANY(%s)",
            (odi_numbers,),
        )
        for row in cur.fetchall():
            inserted_ids[row["odi_number"]] = row["id"]

    for odi, make, model, year, component in cluster_jobs:
        cid = inserted_ids.get(odi)
        if cid is None:
            continue
        upsert_clusters_for_complaint(conn, cid, make, model, year, component)

    conn.commit()
    return len(inserted_ids)


# ─── Recall / investigation flag matching ───────────────────────────────

def apply_recall_flags(
    recalls_path: Path, *, all_makes: bool = False, recalculate: bool = True
) -> int:
    """Mark cluster.recall_issued = TRUE for every cluster matching a recall.

    `all_makes=True` matches every cluster in the table, not only the Phase 1
    tracked list (used by the flat-file refresh, which covers all makes).
    Also back-fills `recall_first_date` with the earliest recall date seen.
    """
    return _apply_flag(
        recalls_path,
        iter_recalls,
        column="recall_issued",
        is_open=lambda _r: True,  # all recalls count
        all_makes=all_makes,
        recalculate=recalculate,
        date_attr="report_date",
        date_column="recall_first_date",
    )


def apply_investigation_flags(
    inv_path: Path,
    *,
    all_makes: bool = False,
    recalculate: bool = True,
    clear_closed: bool = False,
) -> int:
    """Mark cluster.nhtsa_investigation_open = TRUE for clusters under open NHTSA probe.

    `clear_closed=True` also sets the flag back to FALSE on clusters that no
    open investigation matches any more (the probe closed). Off by default
    because it lowers those clusters' scores. Clusters under an open probe also
    get `investigation_opened_date` (the earliest ODATE seen).
    """
    from signalwarn.flatfile import is_investigation_open

    return _apply_flag(
        inv_path,
        iter_investigations,
        column="nhtsa_investigation_open",
        is_open=is_investigation_open,
        all_makes=all_makes,
        recalculate=recalculate,
        clear_stale=clear_closed,
        date_attr="open_date",
        date_column="investigation_opened_date",
    )


_FLAG_COLUMNS = frozenset({"recall_issued", "nhtsa_investigation_open"})
_DATE_COLUMNS = frozenset({"recall_first_date", "investigation_opened_date"})


def _apply_flag(
    path: Path,
    iterator,
    column: str,
    is_open,
    *,
    all_makes: bool = False,
    recalculate: bool = True,
    clear_stale: bool = False,
    date_attr: str | None = None,
    date_column: str | None = None,
) -> int:
    """Generic flag applier for recalls + investigations.

    `date_attr` / `date_column` (optional) keep the earliest record date seen on
    the cluster (LEAST/COALESCE, so re-imports keep it).

    With `all_makes`, the (make, model, component) keys that exist in the
    clusters table are loaded first so only records that can match anything
    issue an UPDATE (the recall file has ~300 MB of rows; most never match).
    """
    if column not in _FLAG_COLUMNS:  # column is interpolated into SQL
        raise ValueError(f"unknown flag column {column!r}")
    if date_column is not None and date_column not in _DATE_COLUMNS:
        raise ValueError(f"unknown date column {date_column!r}")
    tracked = None if all_makes else _tracked_makes_and_models()
    updated_clusters: set[int] = set()
    flagged_now: set[int] = set()

    with connection() as conn, conn.cursor() as cur:
        known_keys: set[tuple[str, str, str]] | None = None
        if all_makes:
            cur.execute("SELECT DISTINCT make, model, component FROM clusters")
            known_keys = {(r["make"], r["model"], r["component"]) for r in cur.fetchall()}
        for record in iterator(path):
            if not is_open(record):
                continue
            if tracked is not None and record.make not in tracked:
                continue
            component = normalize_component(record.component_raw)
            record_date = getattr(record, date_attr, None) if date_attr else None
            date_select = date_set = date_changed = ""
            date_params: tuple = ()
            if date_column and record_date is not None:
                date_select = f", LEAST(COALESCE({date_column}, %s), %s) AS new_date"
                date_set = f", {date_column} = m.new_date"
                date_changed = f" OR c.{date_column} IS DISTINCT FROM m.new_date"
                date_params = (record_date, record_date)
            for model in record.models:
                if tracked is not None and not _is_tracked(tracked, record.make, model):
                    continue
                if known_keys is not None and (record.make, model, component) not in known_keys:
                    continue
                # Match per-year, all-year (NULL), AND multi-year aggregate clusters
                # for this make/model/component. Rows are written when the flag
                # flips or the earliest date moves; only a flip needs rescoring.
                cur.execute(
                    f"""
                    WITH m AS (
                      SELECT id, {column} AS was{date_select}
                        FROM clusters
                       WHERE make = %s
                         AND model = %s
                         AND component = %s
                         AND (
                           %s::int IS NULL
                           OR model_year = %s
                           OR model_year IS NULL
                         )
                    ), u AS (
                      UPDATE clusters c
                         SET {column} = TRUE{date_set}, updated_at = NOW()
                        FROM m
                       WHERE c.id = m.id AND (NOT COALESCE(m.was, FALSE){date_changed})
                    )
                    SELECT m.id, NOT COALESCE(m.was, FALSE) AS changed FROM m
                    """,
                    (
                        *date_params,
                        record.make,
                        model,
                        component,
                        record.model_year,
                        record.model_year,
                    ),
                )
                for r in cur.fetchall():
                    flagged_now.add(r["id"])
                    if r["changed"]:
                        updated_clusters.add(r["id"])
        if clear_stale and not all_makes:
            # A tracked-only pass never looks at untracked clusters, so it
            # can't tell whether their probe closed. Don't guess.
            log.warning("clear_stale ignored for %s: needs all_makes=True", column)
        elif clear_stale:
            # Clusters still flagged that no open record matched this pass.
            cur.execute(
                f"UPDATE clusters SET {column} = FALSE, updated_at = NOW() "
                f"WHERE {column} = TRUE AND NOT (id = ANY(%s::int[])) RETURNING id",
                (sorted(flagged_now),),
            )
            cleared = {r["id"] for r in cur.fetchall()}
            log.info("%s cleared on %s clusters (no open match)", column, len(cleared))
            updated_clusters.update(cleared)
        conn.commit()

    log.info("%s matches %s clusters (%s changed)", column, len(flagged_now),
             len(updated_clusters))

    if recalculate:
        with connection() as conn:
            for cid in updated_clusters:
                recalculate_cluster(conn, cid)

    return len(updated_clusters)


def rescore_all_clusters() -> int:
    """Recalculate every cluster's aggregates and score from raw complaint data."""
    with connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT id FROM clusters")
        ids = [r["id"] for r in cur.fetchall()]
    log.info("Recalculating %s clusters", len(ids))
    with connection() as conn:
        for i, cid in enumerate(ids, 1):
            recalculate_cluster(conn, cid)
            if i % 500 == 0:
                log.info("  …%s/%s rescored", i, len(ids))
    return len(ids)
