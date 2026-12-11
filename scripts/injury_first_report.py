"""Injury-first report straight from NHTSA's flat files. READ-ONLY.

No database needed and nothing is written anywhere except the optional
--out file. Ranks make/model/component groups by harm index (see
signalwarn.injury_first) and lists open NHTSA investigations that match.
Scores, flags, seeding and class_action_filed are untouched.

    python scripts/injury_first_report.py                 # downloads fresh files
    python scripts/injury_first_report.py --complaints data/COMPLAINTS_RECEIVED_2025-2026.zip \\
        --investigations data/FLAT_INV.zip --limit 40 --out injury.md
"""
from __future__ import annotations

import csv
import io
import logging
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

import click

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from signalwarn.flatfile import iter_complaints, iter_investigations  # noqa: E402
from signalwarn.flatfile_refresh import INV_URL, download_fresh, select_complaints  # noqa: E402
from signalwarn.injury_first import rank_flatfile  # noqa: E402
from signalwarn.ingestion import model_years, tracked_makes_and_models  # noqa: E402
from signalwarn.lane_a_window import LANE_A_MIN_FILED_DATE  # noqa: E402

DEFAULT_CMPL_URL = "https://static.nhtsa.gov/odi/ffdd/cmpl/COMPLAINTS_RECEIVED_2025-2026.zip"


def _markdown(groups, since: date, limit: int) -> str:
    out = io.StringIO()
    out.write(f"# Injury-first ranking (complaints filed since {since})\n\n")
    out.write("Harm index = 10 x death complaints + 3 x injury complaints + crash + fire. "
              "Read-only; Signal's score is unchanged.\n\n")
    out.write("| # | Vehicle | Component | Harm | Deaths | Injured cmpl (people) | Crash | Fire "
              "| Complaints | TX | Open NHTSA probes |\n")
    out.write("|---|---|---|---|---|---|---|---|---|---|---|\n")
    for i, g in enumerate(groups[:limit], 1):
        probes = "; ".join(
            f"{x['action_number']} ({x['open_date'] or '?'}){'' if x['same_component'] else ' [other component]'}"
            f": {x['subject']}"
            for x in g.investigations[:3]
        ) or ""
        out.write(
            f"| {i} | {g.year_span} {g.make.title()} {g.model.title()} | {g.component} | {g.harm} "
            f"| {g.deaths} | {g.injuries} ({g.people_injured}) | {g.crashes} | {g.fires} "
            f"| {g.complaints} | {g.tx_complaints} | {probes} |\n"
        )
    return out.getvalue()


def _csv(groups, limit: int) -> str:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["rank", "make", "model", "model_years", "component", "harm_index",
                "death_complaints", "injury_complaints", "people_injured", "people_killed",
                "crash", "fire", "complaints", "tx_complaints", "last_filed",
                "open_investigations"])
    for i, g in enumerate(groups[:limit], 1):
        w.writerow([i, g.make, g.model, g.year_span, g.component, g.harm, g.deaths,
                    g.injuries, g.people_injured, g.people_killed, g.crashes, g.fires,
                    g.complaints, g.tx_complaints, g.last_filed or "",
                    " | ".join(f"{x['action_number']} {x['subject']}" for x in g.investigations)])
    return out.getvalue()


@click.command()
@click.option("--complaints", type=click.Path(path_type=Path, exists=True), default=None,
              help="Complaints flat-file zip. Downloaded fresh if omitted.")
@click.option("--investigations", type=click.Path(path_type=Path, exists=True), default=None,
              help="FLAT_INV.zip. Downloaded fresh if omitted.")
@click.option("--lookback-days", type=int, default=180, show_default=True)
@click.option("--coverage", type=click.Choice(["all", "tracked"]), default="all", show_default=True)
@click.option("--limit", type=int, default=25, show_default=True)
@click.option("--format", "fmt", type=click.Choice(["md", "csv"]), default="md", show_default=True)
@click.option("--out", type=click.Path(path_type=Path), default=None, help="Write here instead of stdout.")
def main(complaints, investigations, lookback_days, coverage, limit, fmt, out) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        stream=sys.stderr)
    # Same Lane A filed-date floor as ingestion.
    since = max(date.today() - timedelta(days=lookback_days), LANE_A_MIN_FILED_DATE)
    with tempfile.TemporaryDirectory(prefix="signal-injury-") as tmp:
        tmpdir = Path(tmp)
        cmpl_path = complaints or download_fresh(DEFAULT_CMPL_URL, tmpdir)
        inv_path = investigations or download_fresh(INV_URL, tmpdir)
        tracked = None if coverage == "all" else tracked_makes_and_models()
        rows, stats = select_complaints(
            iter_complaints(cmpl_path), since=since, model_years=model_years(), tracked=tracked
        )
        groups = rank_flatfile(rows, iter_investigations(inv_path))
    text = _markdown(groups, since, limit) if fmt == "md" else _csv(groups, limit)
    if out:
        out.write_text(text, encoding="utf-8")
        click.echo(f"Wrote {min(limit, len(groups))} rows to {out}", err=True)
    else:
        click.echo(text)
    click.echo(f"{stats.complaints} complaints in window, {len(groups)} groups with harm or probes",
               err=True)


if __name__ == "__main__":
    main()
