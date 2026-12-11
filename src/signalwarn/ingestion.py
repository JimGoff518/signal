"""Daily ingestion pipeline.

Pulls NHTSA complaints filed in the last N days, inserts new complaints into
Postgres, attaches them to clusters, and recalculates affected cluster scores.

Source (settings.nhtsa_source, 2026-12-11):
  - "flatfile" (default): one download of NHTSA's nightly complaints flat
    file, filtered locally. Covers every vehicle make/model when
    settings.nhtsa_coverage == "all". Also refreshes recall and open
    investigation flags from NHTSA's recall / investigation files.
  - "api": the old per-vehicle complaintsByVehicle loop over
    TRACKED_VEHICLES x MODEL_YEARS. Used automatically if the flat-file
    download fails, and recorded as an error in ingestion_log.
"""
from __future__ import annotations

import logging
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from signalwarn.clustering import recalculate_cluster, upsert_clusters_for_complaint
from signalwarn.config import settings
from signalwarn.db import connection
from signalwarn.lane_a_window import is_eligible_lane_a_filed_date
from signalwarn.flatfile_refresh import FlatFileError, load_flatfile_complaints, refresh_flags
from signalwarn.nhtsa import Complaint, NHTSAClient
from signalwarn.normalize import normalize_component

log = logging.getLogger(__name__)


# Vehicles tracked in Phase 1. See docs/SIGNAL_TECHNICAL_SPEC.md §4.4.
TRACKED_VEHICLES: list[tuple[str, list[str]]] = [
    ("FORD", ["F-150", "F-250", "RANGER", "EXPLORER", "BRONCO", "MUSTANG"]),
    ("CHEVROLET", ["SILVERADO", "COLORADO", "TAHOE", "SUBURBAN", "EQUINOX"]),
    ("GMC", ["SIERRA", "CANYON", "YUKON"]),
    ("RAM", ["1500", "2500", "3500"]),
    ("TOYOTA", ["TACOMA", "TUNDRA", "RAV4", "CAMRY"]),
    ("HONDA", ["CR-V", "ACCORD", "CIVIC", "PILOT"]),
    ("NISSAN", ["ROGUE", "ALTIMA", "FRONTIER"]),
    ("JEEP", ["GRAND CHEROKEE", "WRANGLER", "GLADIATOR"]),
    ("TESLA", ["MODEL 3", "MODEL Y", "MODEL S", "CYBERTRUCK"]),
    ("HYUNDAI", ["TUCSON", "SANTA FE", "ELANTRA"]),
    ("KIA", ["TELLURIDE", "SORENTO", "SPORTAGE"]),
]

# Spec §4.4 started at 2015. The top used to be hard-coded at 2025, so
# model-year 2026 vehicles were never pulled. Now it runs through next year
# (automakers sell next model year from mid-year), so it can't go stale again.
MODEL_YEAR_FLOOR = 2015


def model_years(today: date | None = None) -> list[int]:
    """Model years to monitor: 2015 through next calendar year."""
    today = today or date.today()
    return list(range(MODEL_YEAR_FLOOR, today.year + 2))


MODEL_YEARS = model_years()


def tracked_vehicle_combos() -> list[tuple[str, str, int]]:
    """Yield every (make, model, year) tuple to monitor."""
    out: list[tuple[str, str, int]] = []
    for make, models in TRACKED_VEHICLES:
        for model in models:
            for year in model_years():
                out.append((make, model, year))
    return out


def tracked_makes_and_models() -> dict[str, set[str]]:
    return {make: set(models) for make, models in TRACKED_VEHICLES}


@dataclass
class IngestionResult:
    ingested: int = 0
    skipped: int = 0
    clusters_touched: int = 0
    errors: list[str] = None  # type: ignore[assignment]
    source: str = ""  # "flatfile" or "api" (what actually supplied the rows)
    flags: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.errors is None:
            self.errors = []


def _api_complaints(since: date, result: IngestionResult) -> Iterator[Complaint]:
    """Old path: one API call per tracked make/model/year.

    A failed call (including HTTP 400) is logged and counted as an error,
    never treated as "no complaints for this vehicle".
    """
    with NHTSAClient() as client:
        for make, model, year in tracked_vehicle_combos():
            try:
                complaints = client.complaints_filed_since(make, model, year, since)
            except Exception as e:  # noqa: BLE001
                msg = f"{make} {model} {year}: {e}"
                log.warning(msg)
                result.errors.append(msg)
                continue
            yield from complaints


def _existing_odi_numbers(conn, since: date) -> set[str]:
    """ODI numbers already stored for the window, so re-runs skip them cheaply."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT odi_number FROM complaints WHERE date_complaint_filed >= %s",
            (since,),
        )
        rows = cur.fetchall() or []
    return {r["odi_number"] for r in rows}


def _insert_complaint(conn, complaint: Complaint) -> int | None:
    """Insert a complaint. Returns the new id, or None if it already existed."""
    component = normalize_component(complaint.component_raw)
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO complaints (
              odi_number, manufacturer, make, model, model_year,
              component_raw, component, date_of_incident, date_complaint_filed,
              vin, crash, fire, injuries, deaths, description, state
            ) VALUES (
              %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
            )
            ON CONFLICT (odi_number) DO NOTHING
            RETURNING id
            """,
            (
                complaint.odi_number,
                complaint.manufacturer,
                complaint.make,
                complaint.model,
                complaint.model_year,
                complaint.component_raw,
                component,
                complaint.date_of_incident,
                complaint.date_complaint_filed,
                complaint.vin,
                complaint.crash,
                complaint.fire,
                complaint.injuries,
                complaint.deaths,
                complaint.description,
                complaint.state,
            ),
        )
        row = cur.fetchone()
        return row["id"] if row else None


def run_daily_ingestion(
    lookback_days: int | None = None, source: str | None = None
) -> IngestionResult:
    """Pull recent complaints, store, cluster, score. Returns a summary.

    `source` overrides settings.nhtsa_source ("flatfile" or "api").
    """
    days = lookback_days if lookback_days is not None else settings.nhtsa_lookback_days
    since = date.today() - timedelta(days=days)
    src = source or settings.nhtsa_source
    log.info("Daily ingestion starting (since=%s, source=%s, coverage=%s)",
             since, src, settings.nhtsa_coverage)

    result = IngestionResult()
    touched_clusters: set[int] = set()

    with tempfile.TemporaryDirectory(prefix="signal-nhtsa-") as tmp, connection() as conn:
        workdir = Path(tmp)
        # Open the run in the ingestion log.
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO ingestion_log (status) VALUES ('RUNNING') RETURNING id"
            )
            run_id = cur.fetchone()["id"]  # type: ignore[index]
        conn.commit()

        try:
            complaints: Iterator[Complaint] | list[Complaint] | None = None
            if src == "flatfile":
                tracked = (
                    None if settings.nhtsa_coverage == "all" else tracked_makes_and_models()
                )
                try:
                    complaints, _stats = load_flatfile_complaints(
                        settings.complaints_flatfile_urls(), workdir,
                        since=since, model_years=model_years(), tracked=tracked,
                    )
                    result.source = "flatfile"
                except FlatFileError as e:
                    msg = f"flat-file refresh failed, fell back to NHTSA API: {e}"
                    log.error(msg)
                    result.errors.append(msg)
                    complaints = None
            if complaints is None:
                result.source = "api"
                complaints = _api_complaints(since, result)

            existing = _existing_odi_numbers(conn, since)
            pending = 0
            for complaint in complaints:
                # Lane A filed-date gate (2026-10-01 lock): reject any
                # complaint filed before calendar year 2026 (or undated).
                if not is_eligible_lane_a_filed_date(complaint.date_complaint_filed):
                    result.skipped += 1
                    continue
                if complaint.odi_number in existing:
                    result.skipped += 1
                    continue
                component = normalize_component(complaint.component_raw)
                new_id = _insert_complaint(conn, complaint)
                if new_id is None:
                    result.skipped += 1
                    continue
                existing.add(complaint.odi_number)
                result.ingested += 1
                cluster_ids = upsert_clusters_for_complaint(
                    conn,
                    new_id,
                    complaint.make,
                    complaint.model,
                    complaint.model_year,
                    component,
                )
                touched_clusters.update(cluster_ids)
                pending += 1
                if pending >= 500:
                    conn.commit()
                    pending = 0
            conn.commit()

            for cid in touched_clusters:
                recalculate_cluster(conn, cid)
            result.clusters_touched = len(touched_clusters)
            conn.commit()

            if result.source == "flatfile" and settings.nhtsa_refresh_flags:
                try:
                    result.flags = refresh_flags(
                        workdir,
                        all_makes=settings.nhtsa_coverage == "all",
                        clear_closed=settings.nhtsa_clear_closed_investigations,
                    )
                    log.info("Flag refresh: %s", result.flags)
                except Exception as e:  # noqa: BLE001 — flags must not sink the run
                    msg = f"recall/investigation flag refresh failed: {e}"
                    log.error(msg)
                    result.errors.append(msg)

            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE ingestion_log
                       SET complaints_ingested = %s,
                           complaints_skipped  = %s,
                           clusters_touched    = %s,
                           errors              = %s,
                           status              = 'OK'
                     WHERE id = %s
                    """,
                    (
                        result.ingested,
                        result.skipped,
                        result.clusters_touched,
                        "\n".join(result.errors) or None,
                        run_id,
                    ),
                )
            conn.commit()
        except Exception as exc:
            # Roll back the half-done batch first, or the FAILED marker below
            # would be rolled back with it when the connection closes.
            rollback = getattr(conn, "rollback", None)
            if rollback is not None:
                rollback()
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE ingestion_log SET status = 'FAILED', errors = %s WHERE id = %s",
                    (str(exc), run_id),
                )
            conn.commit()
            raise

    log.info(
        "Daily ingestion complete: source=%s ingested=%s skipped=%s clusters_touched=%s errors=%s",
        result.source,
        result.ingested,
        result.skipped,
        result.clusters_touched,
        len(result.errors),
    )
    return result
