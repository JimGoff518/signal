"""Daily ingestion CLI.

Pull new NHTSA complaints, store them, recluster, rescore every cluster (so
complaints that aged past the statute-of-limitations window drop out even in
clusters that got nothing new), re-check CourtListener for filed class actions,
generate viability memos for any cluster newly at WATCH+ with no class action on
file, and send the daily digest + death alerts.

Schedule via Railway cron (02:00 CT) for production.

    python scripts/run_ingestion.py
"""
from __future__ import annotations

import logging
import sys

import click

# Ensure the project's `src/` is importable when this script runs directly.
sys.path.insert(0, str((__import__("pathlib").Path(__file__).resolve().parent.parent / "src")))

from signalwarn.alerts import send_daily_digest, send_death_alerts  # noqa: E402
from signalwarn.config import settings  # noqa: E402
from signalwarn.filings_check import run_check_filings  # noqa: E402
from signalwarn.historical import rescore_all_clusters  # noqa: E402
from signalwarn.ingestion import run_daily_ingestion  # noqa: E402
from signalwarn.viability import run_memo_pass  # noqa: E402


@click.command()
@click.option("--lookback-days", type=int, default=None, help="Override NHTSA_LOOKBACK_DAYS.")
@click.option("--skip-memos", is_flag=True, help="Don't call Claude for viability memos.")
@click.option("--skip-emails", is_flag=True, help="Don't send digest or death alerts.")
@click.option("--skip-filings", is_flag=True, help="Don't run the CourtListener filed-case check.")
def main(lookback_days: int | None, skip_memos: bool, skip_emails: bool,
         skip_filings: bool) -> None:
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    log = logging.getLogger("signal.ingest")

    result = run_daily_ingestion(lookback_days=lookback_days)
    log.info("Ingested %s, skipped %s, %s clusters touched", result.ingested, result.skipped, result.clusters_touched)

    # The SOL window is relative to today, so a cluster that received no new
    # complaints can still change (its oldest ones age out). Rescore everything.
    n = rescore_all_clusters()
    log.info("Rescored %s clusters (SOL window %s years)", n, settings.sol_years)

    # Filed-case check runs here — after the rescore, before the memo pass — so
    # a cluster that just picked up a class action is excluded from memos rather
    # than written one. Never fatal: a CourtListener outage should not cost us
    # the memos or the digest.
    if settings.filings_check_in_cron and not skip_filings:
        if not settings.courtlistener_api_token:
            log.warning(
                "COURTLISTENER_API_TOKEN is not set — filed-case check skipped."
            )
        else:
            try:
                summary = run_check_filings(
                    min_score=settings.filings_min_score,
                    recheck_days=settings.filings_recheck_days,
                )
                log.info("Filed-case check: %s", summary)
            except Exception as e:  # noqa: BLE001
                log.warning("filed-case check failed: %s", e)

    if not skip_memos and settings.anthropic_api_key:
        written, remaining = run_memo_pass(settings.memo_max_per_run)
        log.info(
            "Memos written: %s (cap %s); %s candidates remaining unprocessed",
            written, settings.memo_max_per_run or "unlimited", remaining,
        )

    if not skip_emails:
        try:
            send_death_alerts()
            send_daily_digest()
        except Exception as e:  # noqa: BLE001
            log.warning("alert send failed: %s", e)


if __name__ == "__main__":
    main()
