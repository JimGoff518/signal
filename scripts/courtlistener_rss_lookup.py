"""Read-only CourtListener lookup via the public RSS search feed (no token).

Prints recent RECAP filings matching a free-text query. Touches NO database
and sets NO flags (never class_action_filed). Use it to eyeball new suits
while the API token is missing; it is not a substitute for the filings check.

    python scripts/courtlistener_rss_lookup.py '"Ford" "Explorer" "class action"'
"""
from __future__ import annotations

import sys
from pathlib import Path

import click

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from signalwarn.courtlistener import CourtListenerClient, CourtListenerError  # noqa: E402


@click.command()
@click.argument("query")
@click.option("--limit", type=int, default=15, show_default=True)
def main(query: str, limit: int) -> None:
    try:
        with CourtListenerClient(api_token="") as client:
            filings = client.rss_search(query, limit=limit)
    except CourtListenerError as e:
        raise SystemExit(f"RSS lookup failed: {e}") from e
    for f in filings:
        click.echo(f"{f.date_filed or '?'} | {f.court} | {f.case_name} | {f.url}")
    click.echo(f"{len(filings)} result(s). Read-only: nothing was written.", err=True)


if __name__ == "__main__":
    main()
