"""Email alerts via Resend.

Two alert types per spec §10:
  - Daily digest (CRITICAL + HOT clusters; flag NEW HOT)
  - Instant death alert (first time deaths > 0 on a cluster)
"""
from __future__ import annotations

import logging
from datetime import date

import resend

from signalwarn.clustering import EXCLUDE_FILED_SQL
from signalwarn.config import settings
from signalwarn.db import connection

log = logging.getLogger(__name__)

CLASSIFICATION_EMOJI = {
    "CRITICAL": "🔴",
    "HOT": "🟠",
    "WATCH": "🟡",
    "MONITOR": "🟢",
    "NOISE": "⚪",
}


def _send(subject: str, html: str) -> None:
    if not settings.resend_api_key:
        log.warning("RESEND_API_KEY not set; skipping email %r", subject)
        return
    resend.api_key = settings.resend_api_key
    resend.Emails.send(
        {
            "from": settings.alert_from_email,
            "to": [settings.alert_to_email],
            "subject": subject,
            "html": html,
        }
    )


def _format_cluster_line(c: dict) -> str:
    label = f"{c['model_year'] or 'multi-year'} {c['make']} {c['model']}".title()
    return (
        f"{CLASSIFICATION_EMOJI.get(c['classification'], '')} {label} | "
        f"{c['component']} | {c['complaint_count']} complaints | "
        f"Score: {c['score']}"
    )


def _digest_rank_key(r: dict) -> tuple:
    """Mirror the digest SQL ORDER BY (DESC, NULLS LAST) for the cap."""
    return (
        r.get("score") or 0,
        r.get("complaint_count") or 0,
        r.get("tx_complaint_count") or 0,
        str(r.get("last_complaint_date") or ""),
    )


def send_daily_digest() -> None:
    """Send Jim the morning digest of CRITICAL + HOT clusters."""
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT c.* FROM clusters c
             WHERE c.classification IN ('CRITICAL', 'HOT')
               AND {EXCLUDE_FILED_SQL}
             ORDER BY c.score DESC, c.complaint_count DESC, c.tx_complaint_count DESC, c.last_complaint_date DESC NULLS LAST, c.cluster_key ASC
            """
        )
        rows = cur.fetchall()

    today = date.today().isoformat()
    if not rows:
        body = f"<p>No CRITICAL or HOT clusters today ({today}).</p>"
        _send(f"SIGNAL Daily Brief — {today}", body)
        return

    cap = settings.digest_max_items
    omitted = 0
    if cap is not None and len(rows) > cap:
        # Same ordering as the SQL: score/volume/TX/recency DESC (NULLS LAST),
        # then cluster_key ASC. Stable sorts give the mixed directions.
        rows = sorted(rows, key=lambda r: r.get("cluster_key") or "")
        rows = sorted(rows, key=_digest_rank_key, reverse=True)
        omitted = len(rows) - cap
        rows = rows[:cap]

    critical = [r for r in rows if r["classification"] == "CRITICAL"]
    hot = [r for r in rows if r["classification"] == "HOT"]

    body_parts = [f"<h2>SIGNAL Daily Brief — {today}</h2>"]
    if critical:
        body_parts.append(f"<h3>🔴 CRITICAL ({len(critical)})</h3><ul>")
        body_parts.extend(f"<li>{_format_cluster_line(r)}</li>" for r in critical)
        body_parts.append("</ul>")
    if hot:
        body_parts.append(f"<h3>🟠 HOT ({len(hot)})</h3><ul>")
        body_parts.extend(f"<li>{_format_cluster_line(r)}</li>" for r in hot)
        body_parts.append("</ul>")
    if omitted:
        body_parts.append(
            f"<p>+ {omitted} more CRITICAL/HOT cluster(s) omitted (digest shows top {cap} by score).</p>"
        )

    _send(f"SIGNAL Daily Brief — {today}", "".join(body_parts))


def _death_label(cluster: dict) -> str:
    return f"{cluster['model_year'] or 'multi-year'} {cluster['make']} {cluster['model']}"


def send_death_alerts() -> None:
    """Send a one-shot alert for any cluster that just got its first death.

    At most settings.death_alert_max_per_run single alerts go out per run,
    highest death count first. Any beyond that are listed in one roll-up
    email, so the first all-makes flat-file run can't fire 100+ emails.
    Every cluster covered (single or roll-up) is recorded in alerts_sent.
    """
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT c.* FROM clusters c
             WHERE c.death_count > 0
               AND {EXCLUDE_FILED_SQL}
               AND NOT EXISTS (
                 SELECT 1 FROM alerts_sent a
                  WHERE a.cluster_id = c.id AND a.alert_type = 'DEATH'
               )
             ORDER BY c.death_count DESC, c.injury_count DESC, c.id
            """
        )
        new_deaths = list(cur.fetchall())

        cap = settings.death_alert_max_per_run if settings.death_alert_cap_enabled else None
        singles = new_deaths if cap is None else new_deaths[:cap]
        rolled_up = [] if cap is None else new_deaths[cap:]

        for cluster in singles:
            label = _death_label(cluster)
            body = (
                f"<h2>⚠️ SIGNAL DEATH ALERT — {label}</h2>"
                f"<p>A fatality has been reported in an emerging complaint cluster.</p>"
                f"<ul>"
                f"<li>Vehicle: {label}</li>"
                f"<li>Component: {cluster['component']}</li>"
                f"<li>Total Complaints: {cluster['complaint_count']}</li>"
                f"<li>Deaths Reported: {cluster['death_count']}</li>"
                f"<li>Score: {cluster['score']}</li>"
                f"</ul>"
            )
            _send(f"⚠️ SIGNAL DEATH ALERT — {label}", body)
            cur.execute(
                "INSERT INTO alerts_sent (cluster_id, alert_type) VALUES (%s, 'DEATH')",
                (cluster["id"],),
            )

        if rolled_up:
            log.warning(
                "DEATH-ALERT CAP active: %s single alerts sent, %s clusters rolled into one "
                "email. Disable with DEATH_ALERT_CAP_ENABLED=false.", len(singles), len(rolled_up),
            )
            items = "".join(
                f"<li>{_death_label(c)} | {c['component']} | "
                f"{c['death_count']} death complaint(s) | {c['complaint_count']} complaints</li>"
                for c in rolled_up
            )
            _send(
                f"⚠️ SIGNAL DEATH ALERTS — {len(rolled_up)} more cluster(s)",
                f"<h2>⚠️ {len(rolled_up)} more clusters with a first reported death</h2>"
                f"<p><b>Death-alert cap is ON</b>: limit of {cap} single alerts per run, so "
                f"these were bundled. To get one email per cluster, set "
                f"DEATH_ALERT_CAP_ENABLED=false on Railway. See the Injury first tab for "
                f"the full ranked list.</p><ul>{items}</ul>",
            )
            for c in rolled_up:
                cur.execute(
                    "INSERT INTO alerts_sent (cluster_id, alert_type) VALUES (%s, 'DEATH')",
                    (c["id"],),
                )
