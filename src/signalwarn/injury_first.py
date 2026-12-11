"""Injury-first view (added 2026-12-11). READ-ONLY.

Signal's score (signalwarn.scoring) is built for the class-action lens:
volume first, severity as a small bonus (+10 injury, +20 death, +5 crash).
That ranking buries injury defects that are worth a look before any PI suit
is filed. This module ranks the same clusters a second way, by harm:

    harm index = 10 x death complaints + 3 x injury complaints
                 + 1 x crash complaints + 1 x fire complaints

Ties go to clusters with an open NHTSA investigation, then complaint count.

Nothing here writes to the database or touches `score`, `classification`,
`class_action_filed`, or any other column. It's a second list, not a new
score. A filed *economic* class action doesn't block a PI angle, so filed
clusters stay in this list and just show their status.

Two entry points:
  - harm-ranked cluster rows for the dashboard's "Injury first" tab
    (web.queries.list_injury_first uses HARM_SQL / injury_where()).
  - rank_flatfile(): a no-database ranking straight from NHTSA's flat files,
    with open investigation numbers and subjects attached
    (scripts/injury_first_report.py).
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date

from signalwarn.flatfile import FlatInvestigation, is_investigation_open
from signalwarn.nhtsa import Complaint
from signalwarn.normalize import normalize_component

DEATH_WEIGHT = 10
INJURY_WEIGHT = 3
CRASH_WEIGHT = 1
FIRE_WEIGHT = 1


def harm_index(deaths: int, injuries: int, crashes: int, fires: int) -> int:
    """Harm-first ranking number. Inputs are complaint counts, not people."""
    return (
        DEATH_WEIGHT * (deaths or 0)
        + INJURY_WEIGHT * (injuries or 0)
        + CRASH_WEIGHT * (crashes or 0)
        + FIRE_WEIGHT * (fires or 0)
    )


# Same formula in SQL over the clusters table (alias c).
HARM_SQL = (
    f"({DEATH_WEIGHT} * COALESCE(c.death_count, 0)"
    f" + {INJURY_WEIGHT} * COALESCE(c.injury_count, 0)"
    f" + {CRASH_WEIGHT} * COALESCE(c.crash_count, 0)"
    f" + {FIRE_WEIGHT} * COALESCE(c.fire_count, 0))"
)

INJURY_ORDER_SQL = (
    f"{HARM_SQL} DESC, c.nhtsa_investigation_open DESC, "
    "c.death_count DESC, c.injury_count DESC, c.complaint_count DESC, c.id"
)


def injury_where(
    *, view: str = "rollup", make: str | None = None, probe_only: bool = False
) -> tuple[str, dict]:
    """WHERE clause for the injury-first list. Pure function, no DB.

    view="rollup" shows the ALL_YEARS aggregates only (no double counting a
    complaint in its per-year and all-years cluster); "per-year" the rest.
    NOISE and filed clusters are deliberately NOT excluded.
    """
    where = [
        "c.complaint_count > 0",
        "(c.death_count > 0 OR c.injury_count > 0 OR c.crash_count > 0 "
        "OR c.fire_count > 0 OR c.nhtsa_investigation_open)",
    ]
    params: dict = {}
    where.append("c.model_year IS NULL" if view != "per-year" else "c.model_year IS NOT NULL")
    if make:
        where.append("c.make = %(make)s")
        params["make"] = make.upper()
    if probe_only:
        where.append("c.nhtsa_investigation_open = TRUE")
    return " AND ".join(where), params


# ─── Flat-file ranking (no database) ────────────────────────────────────

@dataclass
class HarmGroup:
    make: str
    model: str
    component: str
    complaints: int = 0
    deaths: int = 0  # complaints reporting >= 1 death
    injuries: int = 0  # complaints reporting >= 1 injury
    crashes: int = 0
    fires: int = 0
    people_injured: int = 0  # sum of NUMBER INJURED
    people_killed: int = 0
    model_years: set[int] = field(default_factory=set)
    tx_complaints: int = 0
    last_filed: date | None = None
    investigations: list[dict] = field(default_factory=list)

    @property
    def harm(self) -> int:
        return harm_index(self.deaths, self.injuries, self.crashes, self.fires)

    @property
    def year_span(self) -> str:
        if not self.model_years:
            return ""
        lo, hi = min(self.model_years), max(self.model_years)
        return str(lo) if lo == hi else f"{lo}-{hi}"


def _model_match(group_model: str, inv_model: str) -> bool:
    return group_model == inv_model or group_model.startswith(inv_model + " ") \
        or inv_model.startswith(group_model + " ")


def rank_flatfile(
    complaints: Iterable[Complaint],
    investigations: Iterable[FlatInvestigation] = (),
    *,
    min_harm: int = 1,
) -> list[HarmGroup]:
    """Group complaints by make/model/component and rank by harm index.

    Open investigations are attached when make and model match and the
    investigation's model year (if any) is one of the group's years. Each
    investigation notes whether its component bucket matches the group's.
    """
    groups: dict[tuple[str, str, str], HarmGroup] = {}
    for c in complaints:
        comp = normalize_component(c.component_raw)
        key = (c.make, c.model, comp)
        g = groups.get(key)
        if g is None:
            g = groups[key] = HarmGroup(make=c.make, model=c.model, component=comp)
        g.complaints += 1
        g.deaths += 1 if c.deaths > 0 else 0
        g.injuries += 1 if c.injuries > 0 else 0
        g.crashes += 1 if c.crash else 0
        g.fires += 1 if c.fire else 0
        g.people_injured += c.injuries
        g.people_killed += c.deaths
        g.model_years.add(c.model_year)
        if (c.state or "").upper() == "TX":
            g.tx_complaints += 1
        if c.date_complaint_filed and (g.last_filed is None or c.date_complaint_filed > g.last_filed):
            g.last_filed = c.date_complaint_filed

    by_make: dict[str, list[HarmGroup]] = {}
    for g in groups.values():
        by_make.setdefault(g.make, []).append(g)

    for inv in investigations:
        if not is_investigation_open(inv):
            continue
        candidates = by_make.get(inv.make)
        if not candidates:
            continue
        inv_comp = normalize_component(inv.component_raw)
        for g in candidates:
            if not any(_model_match(g.model, m) for m in inv.models):
                continue
            if inv.model_year is not None and inv.model_year not in g.model_years:
                continue
            existing = next(
                (x for x in g.investigations if x["action_number"] == inv.action_number), None
            )
            if existing is None:
                g.investigations.append({
                    "action_number": inv.action_number,
                    "open_date": inv.open_date,
                    "subject": inv.subject or "",
                    "same_component": inv_comp == g.component,
                })
            elif inv_comp == g.component:
                # FLAT_INV has one row per model/year/component of a probe.
                existing["same_component"] = True

    ranked = [g for g in groups.values() if g.harm >= min_harm or g.investigations]
    ranked.sort(
        key=lambda g: (
            -g.harm,
            0 if any(x["same_component"] for x in g.investigations) else 1,
            -g.deaths, -g.injuries, -g.complaints, g.make, g.model, g.component,
        )
    )
    return ranked
