# Data source decisions, 2026-12-11

Approved by Jimmy Goff ("Do all of those please").

## Reddit: removed from Phase 2
Reddit was dropped on 2026-12-11: its API access is closing (new access closed Oct 31, 2026; unregistered apps cut Jan 12, 2027; all public access ends March 2027) and the Dec 2, 2026 Reddit v. SerpApi ruling raises legal risk for scraping it. See docs/DATA_SOURCES_2026-12-11.md.

NHTSA and CourtListener cover the same defects with official data.

## CarComplaints: stays manual
Use it by hand to corroborate a cluster. No crawler: its terms claim all content as copyrighted, its RSS is non-commercial only, and its counts mostly mirror NHTSA, which Signal already has.

## No browser-impersonation fallback
The curl_cffi "retry as Chrome on a 403" trick used in the BDD crawler is NOT added to Signal. NHTSA's API and static files don't block Signal, and mimicking a browser to pass bot checks is the conduct at issue in Reddit v. SerpApi.

## NHTSA complaints now come from the daily flat file
`NHTSA_SOURCE=flatfile` (default) downloads NHTSA's nightly complaints file once per run and covers every vehicle make/model, including model year 2026. `NHTSA_SOURCE=api` restores the old per-vehicle API loop (also the automatic fallback if the download fails). `NHTSA_COVERAGE=tracked` limits it to the original 41 models.

## CourtListener
Anonymous v4 search returns 401 since late Oct 2026. Set `COURTLISTENER_API_TOKEN` (free). The filings check now stops at the first 401/403 with a clear error and leaves clusters unchecked. `scripts/courtlistener_rss_lookup.py` is a token-free, read-only lookup that never writes `class_action_filed`.
