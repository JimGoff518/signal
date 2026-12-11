"""Recurring NHTSA refresh from the daily flat files (added 2026-12-11).

Why: the old refresh made one complaintsByVehicle API call per tracked
make/model/year (~500 calls) and only saw 41 models. NHTSA rebuilds its
complaints flat file every night, so one ~46 MB download covers every make,
model and model year, including model year 2026, which the API was answering
with HTTP 400 for. On 2026-12-09 about 63% of complaints filed in 2026 were
outside the old tracked list.

This module only downloads and filters. `signalwarn.ingestion` does the
inserts, clustering and scoring exactly as before, so the scoring formula
and the Lane A filed-date gate are unchanged.

Official public files on static.nhtsa.gov. No scraping, no auth.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import httpx

from signalwarn.flatfile import FlatComplaint, iter_complaints
from signalwarn.nhtsa import Complaint

log = logging.getLogger(__name__)

RCL_URL = "https://static.nhtsa.gov/odi/ffdd/rcl/FLAT_RCL_POST_2010.zip"
INV_URL = "https://static.nhtsa.gov/odi/ffdd/inv/FLAT_INV.zip"
DOWNLOAD_TIMEOUT = httpx.Timeout(connect=20.0, read=120.0, write=20.0, pool=20.0)
USER_AGENT = "SIGNAL/0.1 (+https://github.com/JimGoff518/signal) NHTSA flat-file refresh"

# PROD_TYPE codes in the complaints file. Only vehicles become clusters;
# tires (T), equipment (E) and child seats (C) are not make/model vehicles.
VEHICLE_PRODUCT_TYPES = frozenset({"V"})


class FlatFileError(RuntimeError):
    """A flat file could not be downloaded or read. The caller falls back to the API."""


def download_fresh(url: str, dest_dir: Path) -> Path:
    """Stream `url` into `dest_dir` and return the file path.

    Always downloads (never reuses an old copy) so a run can't silently work
    off a stale file. Writes to `.part` first, then renames, so a cut-off
    download never looks complete.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    name = url.rstrip("/").rsplit("/", 1)[-1] or "download.zip"
    dest = dest_dir / name
    part = dest.with_suffix(dest.suffix + ".part")
    try:
        with httpx.stream(
            "GET", url, timeout=DOWNLOAD_TIMEOUT, follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
        ) as resp:
            if resp.status_code != 200:
                raise FlatFileError(f"HTTP {resp.status_code} downloading {url}")
            with part.open("wb") as fh:
                for chunk in resp.iter_bytes(1 << 20):
                    fh.write(chunk)
    except httpx.HTTPError as e:
        part.unlink(missing_ok=True)
        raise FlatFileError(f"download failed for {url}: {e}") from e
    except FlatFileError:
        part.unlink(missing_ok=True)
        raise
    part.replace(dest)
    log.info("Downloaded %s (%s bytes)", dest.name, dest.stat().st_size)
    return dest


@dataclass
class FilterStats:
    rows_read: int = 0
    not_vehicle: int = 0
    outside_window: int = 0
    outside_model_years: int = 0
    untracked: int = 0
    complaints: int = 0  # unique ODI numbers kept
    by_make: dict[str, int] = field(default_factory=dict)


def _is_tracked(tracked: dict[str, set[str]], make: str, model: str) -> bool:
    models = tracked.get(make.upper())
    if not models:
        return False
    m_upper = model.upper()
    return any(m_upper == m or m_upper.startswith(m + " ") for m in models)


def select_complaints(
    rows: Iterable[FlatComplaint],
    *,
    since: date,
    model_years: Iterable[int],
    tracked: dict[str, set[str]] | None = None,
) -> tuple[list[Complaint], FilterStats]:
    """Filter flat-file rows to recent vehicle complaints and merge by ODI number.

    The flat file has one row per complaint *component*: one ODI number with
    three components is three rows. They are merged back into one complaint
    (components joined with ",", the same shape the API returns), injuries and
    deaths take the max, and crash / fire are OR'd. That keeps
    `ON CONFLICT (odi_number)` from silently keeping only the first row.

    `tracked=None` keeps every make/model ("all" coverage).
    """
    years = set(model_years)
    stats = FilterStats()
    merged: dict[str, dict] = {}
    order: list[str] = []
    for r in rows:
        stats.rows_read += 1
        if r.product_type is not None and r.product_type not in VEHICLE_PRODUCT_TYPES:
            stats.not_vehicle += 1
            continue
        if r.date_complaint_filed is None or r.date_complaint_filed < since:
            stats.outside_window += 1
            continue
        if r.model_year not in years:
            stats.outside_model_years += 1
            continue
        if tracked is not None and not _is_tracked(tracked, r.make, r.model):
            stats.untracked += 1
            continue
        if not r.odi_number or not r.make or not r.model:
            continue
        m = merged.get(r.odi_number)
        if m is None:
            merged[r.odi_number] = {
                "row": r,
                "components": [r.component_raw] if r.component_raw else [],
                "injuries": r.injuries,
                "deaths": r.deaths,
                "crash": r.crash,
                "fire": r.fire,
            }
            order.append(r.odi_number)
            continue
        if r.component_raw and r.component_raw not in m["components"]:
            m["components"].append(r.component_raw)
        m["injuries"] = max(m["injuries"], r.injuries)
        m["deaths"] = max(m["deaths"], r.deaths)
        m["crash"] = m["crash"] or r.crash
        m["fire"] = m["fire"] or r.fire

    out: list[Complaint] = []
    for odi in order:
        m = merged[odi]
        r: FlatComplaint = m["row"]
        out.append(
            Complaint(
                odi_number=r.odi_number,
                manufacturer=r.manufacturer,
                make=r.make,
                model=r.model,
                model_year=r.model_year,
                component_raw=",".join(m["components"]) or None,
                date_of_incident=r.date_of_incident,
                date_complaint_filed=r.date_complaint_filed,
                vin=r.vin,
                crash=m["crash"],
                fire=m["fire"],
                injuries=m["injuries"],
                deaths=m["deaths"],
                description=r.description,
                state=r.state,
            )
        )
        stats.by_make[r.make] = stats.by_make.get(r.make, 0) + 1
    stats.complaints = len(out)
    return out, stats


def load_flatfile_complaints(
    urls: list[str],
    workdir: Path,
    *,
    since: date,
    model_years: Iterable[int],
    tracked: dict[str, set[str]] | None,
) -> tuple[list[Complaint], FilterStats]:
    """Download each complaints zip fresh and return the merged, filtered list."""
    if not urls:
        raise FlatFileError("no complaint flat-file URLs configured")
    years = list(model_years)
    paths = [download_fresh(u, workdir) for u in urls]

    def _rows():
        for p in paths:
            try:
                yield from iter_complaints(p)
            except Exception as e:  # bad zip, truncated file
                raise FlatFileError(f"could not read {p.name}: {e}") from e

    complaints, stats = select_complaints(
        _rows(), since=since, model_years=years, tracked=tracked
    )
    if stats.rows_read == 0:
        raise FlatFileError("complaint flat file had no rows")
    log.info(
        "Flat file: %s rows read, %s complaints kept (since %s); skipped "
        "%s non-vehicle, %s outside window, %s outside model years, %s untracked",
        stats.rows_read, stats.complaints, since, stats.not_vehicle,
        stats.outside_window, stats.outside_model_years, stats.untracked,
    )
    return complaints, stats


def refresh_flags(workdir: Path, *, all_makes: bool, clear_closed: bool,
                  recalculate: bool = True) -> dict[str, int]:
    """Re-apply recall and open-investigation flags from fresh NHTSA files.

    Before this, both flags only changed on a manual historical import.
    """
    # Local import: historical imports ingestion, which imports this module.
    from signalwarn.historical import apply_investigation_flags, apply_recall_flags

    rcl = download_fresh(RCL_URL, workdir)
    inv = download_fresh(INV_URL, workdir)
    recalls = apply_recall_flags(rcl, all_makes=all_makes, recalculate=recalculate)
    probes = apply_investigation_flags(
        inv, all_makes=all_makes, recalculate=recalculate, clear_closed=clear_closed
    )
    return {"recall_clusters_changed": recalls, "investigation_clusters_changed": probes}
