"""Environment-driven configuration.

Loaded once at import time. All other modules read from `settings`.
"""
from __future__ import annotations

import json
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    database_url: str = Field(..., description="Postgres connection string")

    anthropic_api_key: str = Field("", description="Claude API key for viability memos")
    anthropic_model: str = Field("claude-sonnet-4-6")

    resend_api_key: str = Field("", description="Resend API key for email alerts")
    alert_from_email: str = Field("signal@gofflawdfw.com")
    alert_to_email: str = Field("jim@gofflawdfw.com")

    # NHTSA publishes complaints weeks after they are filed, and the API has no
    # "published since" filter — the refresh job pulls each vehicle's full list
    # and keeps rows whose *filing* date is inside this window. A short window
    # silently drops every late-published complaint (that is what happened
    # between May and September 2026 with the old 7-day default). Duplicates
    # are impossible (ON CONFLICT on odi_number), so wide is safe.
    nhtsa_lookback_days: int = Field(180, ge=1, le=365)

    # Where the recurring refresh gets complaints (2026-12-11 upgrade).
    #   "flatfile" (default): download NHTSA's daily-rebuilt complaints flat
    #     file once and filter locally. One request instead of ~500 API calls,
    #     and it has model-year 2026 rows the API was returning HTTP 400 for.
    #   "api": the old per-vehicle complaintsByVehicle loop. Also used
    #     automatically if the flat-file download fails.
    nhtsa_source: Literal["flatfile", "api"] = Field("flatfile")
    # "all" = every vehicle make/model in the flat file (vehicles only, no
    # tires/equipment/child seats). "tracked" = the old TRACKED_VEHICLES list.
    # The API source always uses the tracked list (it needs make/model/year).
    nhtsa_coverage: Literal["all", "tracked"] = Field("all")
    # Comma-separated complaint flat-file zips. NHTSA names them by year range
    # and may add a new one at the 2027 rollover; add it here without a deploy.
    nhtsa_complaints_flatfile_urls: str = Field(
        "https://static.nhtsa.gov/odi/ffdd/cmpl/COMPLAINTS_RECEIVED_2025-2026.zip"
    )
    # Refresh recall_issued / nhtsa_investigation_open from FLAT_RCL_POST_2010
    # and FLAT_INV on every flat-file run (before this they only changed on a
    # manual historical import).
    nhtsa_refresh_flags: bool = Field(True)
    # Also clear nhtsa_investigation_open on clusters whose only matching
    # investigations have closed. Off by default: it lowers scores (-25), so
    # turn it on deliberately.
    nhtsa_clear_closed_investigations: bool = Field(False)

    def complaints_flatfile_urls(self) -> list[str]:
        return [u.strip() for u in self.nhtsa_complaints_flatfile_urls.split(",") if u.strip()]

    # Statute of limitations window, in years. A complaint whose incident date
    # (falling back to the NHTSA filing date) is older than this no longer
    # counts toward any cluster aggregate. Default 4 = UCC 2-725 warranty
    # limitations (borrowed by Magnuson-Moss) and Texas contract claims.
    # See docs/plans/2026-09-18-sol-and-filed-exclusion-design.md.
    sol_years: int = Field(4, ge=1, le=15)

    # CourtListener / Free Law Project — Phase 3a class action filing detection.
    # REQUIRED for the filings check as of late Oct 2026: anonymous v4 search
    # now answers 401 "Authentication credentials were not provided."
    # Free accounts get 5 req/min, 50/hour, 125/day (since 2026-05-07); paid
    # tiers raise that. Get a token at
    # https://www.courtlistener.com/help/api/rest/#authentication
    # Without one, only the read-only RSS lookup (scripts/courtlistener_rss_lookup.py)
    # works; it never writes class_action_filed.
    courtlistener_api_token: str = Field("", description="CourtListener API token")

    # Filed-case check on the daily cron. The check is non-fatal (an outage
    # costs us the filings answer, not the run), so the only reason to turn it
    # off is to stop spending the API's rate budget. See scripts/run_ingestion.py.
    filings_check_in_cron: bool = Field(
        True, description="Run the CourtListener filed-case check in the daily cron"
    )
    filings_min_score: int = Field(
        50, description="Minimum cluster score the filed-case check considers"
    )
    filings_recheck_days: int = Field(
        30, ge=1, description="Days before an already-checked cluster is queried again"
    )

    # TypeSafe Jev — shadow judgments on each new viability memo, logged only
    # (no DB writes yet). Off by default; see signalwarn/jev_shadow.py.
    typesafe_api_key: str = Field("", description="TypeSafe API key for Jev shadow judgments")
    jev_model: str = Field("jev-1.13.0")
    jev_shadow_enabled: bool = Field(False, description="Send new memos to Jev and log answers")

    # Pinecone — Phase 2: semantic similarity across complaint narratives.
    # Phase 1 doesn't read these but they're recognized so .env loads cleanly.
    pinecone_api_key: str = Field("", description="Pinecone API key")
    pinecone_host: str = Field("", description="Pinecone index host URL")
    pinecone_index_name: str = Field("signal", description="Pinecone index name")

    # LangSmith — observability for Claude calls. Read directly by the SDK
    # via env vars; we declare them so pydantic doesn't warn.
    langsmith_api_key: str = Field("", description="LangSmith API key")
    langsmith_project: str = Field("signal", description="LangSmith project name")
    langsmith_tracing: bool = Field(False, description="Enable LangSmith tracing")
    langsmith_endpoint: str = Field("https://api.smith.langchain.com")

    signal_username: str = Field("jim")
    signal_password: str = Field("change-me")
    session_secret: str = Field(
        "",
        description="Key used to sign session cookies. Set a long random value in "
                    "production; when empty, a random key is generated at startup and "
                    "sessions reset on restart. Never derived from the login password.",
    )
    signal_users: str = Field(
        "",
        description='JSON dict of {"username": "password"} pairs. Takes precedence over '
                    'SIGNAL_USERNAME/SIGNAL_PASSWORD when set.',
    )

    def users(self) -> dict[str, str]:
        """Return the username→password map, supporting both single- and multi-user env."""
        if self.signal_users.strip():
            try:
                parsed = json.loads(self.signal_users)
                if isinstance(parsed, dict):
                    return {str(k): str(v) for k, v in parsed.items() if k and v}
            except json.JSONDecodeError:
                pass
        if self.signal_username and self.signal_password:
            return {self.signal_username: self.signal_password}
        return {}

    # Spend/volume guards for the daily run. None (unset/empty) = unlimited.
    memo_max_per_run: int | None = Field(
        25, ge=1, description="Max viability memos written per ingestion run; empty = unlimited"
    )
    digest_max_items: int | None = Field(
        10, ge=1, description="Max clusters listed in one daily digest; empty = unlimited"
    )
    # DEATH-ALERT CAP (new 2026-12-11, easy to turn off).
    # Wider NHTSA coverage means many first-time death clusters on the first
    # run. With the cap ON, at most `death_alert_max_per_run` single death
    # emails go out per run; the rest go in ONE clearly labelled roll-up email.
    # Turn it off with DEATH_ALERT_CAP_ENABLED=false (or an empty
    # DEATH_ALERT_MAX_PER_RUN) to get one email per cluster, as before.
    death_alert_cap_enabled: bool = Field(True)
    death_alert_max_per_run: int | None = Field(
        5, ge=1, description="Max individual death-alert emails per run; empty = unlimited"
    )

    @field_validator("memo_max_per_run", "digest_max_items", "death_alert_max_per_run",
                     mode="before")
    @classmethod
    def _empty_cap_is_unlimited(cls, v):
        if v is None or (isinstance(v, str) and v.strip() == ""):
            return None
        return v

    log_level: str = Field("INFO")
    environment: str = Field("development")


settings = Settings()  # type: ignore[call-arg]
