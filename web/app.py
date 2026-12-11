"""SIGNAL FastAPI dashboard.

Server-rendered Jinja templates + HTMX for interactivity. Tailwind is compiled
ahead of time into web/static/app.css (see tailwind.config.js / package.json).
Replaces src/signalwarn/app.py (Streamlit).

Run locally:
    uvicorn web.app:app --reload --port 8080
"""
from __future__ import annotations

import logging
import re
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

import threading
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape
from starlette.middleware.sessions import SessionMiddleware

from signalwarn.config import settings
from signalwarn.filings_check import filing_status_label
from signalwarn.migrations import apply_pending
from signalwarn.viability import regenerate_memo_if_needed
from web import charts, queries
from web import mass_tort_queries as mtq
from web.mass_tort_api import router as mass_tort_router

log = logging.getLogger(__name__)

WEB_ROOT = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(WEB_ROOT / "templates"))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Apply pending DDL on every boot so deploys auto-migrate.

    Every statement in `signalwarn.migrations.PENDING` is idempotent
    (`IF NOT EXISTS`), so calling this on every container start is safe
    and a no-op once the schema is up to date. Failures are logged but
    don't crash the app — a transient DB blip at boot shouldn't take
    the web service down.
    """
    apply_pending()
    yield


def _resolve_session_secret() -> str:
    """Signing key for session cookies.

    Uses `SESSION_SECRET` when set. Otherwise generates an ephemeral random
    key at startup, which means every restart logs everyone out — fine for
    local dev, not for production. The key is never derived from the login
    password: rotating a password must not silently invalidate or weaken
    live sessions.
    """
    if settings.session_secret:
        return settings.session_secret
    log.warning(
        "SESSION_SECRET is not set; generated an ephemeral session key. "
        "Sessions will reset on restart."
    )
    return secrets.token_urlsafe(32)


app = FastAPI(title="SIGNAL", docs_url=None, redoc_url=None, lifespan=lifespan)
app.add_middleware(
    SessionMiddleware,
    secret_key=_resolve_session_secret(),
    same_site="lax",
    https_only=settings.environment == "production",
    max_age=60 * 60 * 24 * 365,  # 1 year — auth is for competitive protection, not turnover
)
app.mount("/static", StaticFiles(directory=str(WEB_ROOT / "static")), name="static")
app.include_router(mass_tort_router)


# ─── Template globals ──────────────────────────────────────────────────

# Make header_stats available to every authenticated template via a context
# processor (Jinja global rebuilt per-request via templates.env... but simpler
# to fetch in the route and pass).


def _ticker_ctx() -> dict:
    """Stats for the top status-strip. Fetched per page load — sub-ms query."""
    return {"ticker": queries.header_stats()}


# One palette, every template. Values are full Tailwind class strings (never
# fragments) so the compiler's content scan of this file emits them — the
# templates must not build class names by string concatenation.
CLASSIFICATION_PALETTE: dict[str, dict[str, str]] = {
    "CRITICAL": {
        "text": "text-rose-400", "dot": "bg-rose-400", "bar": "bg-rose-500",
        "spark": "bg-rose-400/40 hover:bg-rose-400",
        "spark_stat": "bg-rose-400/30 group-hover:bg-rose-400/60",
        "halo": "stat-halo-rose",
        "badge": "bg-rose-500/15 text-rose-300 ring-rose-500/30",
        "hex": "#fb7185",
    },
    "HOT": {
        "text": "text-orange-400", "dot": "bg-orange-400", "bar": "bg-orange-500",
        "spark": "bg-orange-400/40 hover:bg-orange-400",
        "spark_stat": "bg-orange-400/30 group-hover:bg-orange-400/60",
        "halo": "stat-halo-orange",
        "badge": "bg-orange-500/15 text-orange-300 ring-orange-500/30",
        "hex": "#fb923c",
    },
    "WATCH": {
        "text": "text-amber-400", "dot": "bg-amber-400", "bar": "bg-amber-500",
        "spark": "bg-amber-400/40 hover:bg-amber-400",
        "spark_stat": "bg-amber-400/30 group-hover:bg-amber-400/60",
        "halo": "stat-halo-amber",
        "badge": "bg-amber-500/15 text-amber-300 ring-amber-500/30",
        "hex": "#fbbf24",
    },
    "MONITOR": {
        "text": "text-emerald-400", "dot": "bg-emerald-400", "bar": "bg-emerald-500",
        "spark": "bg-emerald-400/40 hover:bg-emerald-400",
        "spark_stat": "bg-emerald-400/30 group-hover:bg-emerald-400/60",
        "halo": "stat-halo-emerald",
        "badge": "bg-emerald-500/15 text-emerald-300 ring-emerald-500/30",
        "hex": "#34d399",
    },
    "NOISE": {
        "text": "text-zinc-400", "dot": "bg-zinc-400", "bar": "bg-zinc-500",
        "spark": "bg-zinc-400/40 hover:bg-zinc-400",
        "spark_stat": "bg-zinc-400/30 group-hover:bg-zinc-400/60",
        "halo": "",
        "badge": "bg-zinc-500/15 text-zinc-300 ring-zinc-500/30",
        "hex": "#98a2ba",
    },
}
CLASSIFICATION_ORDER = ("CRITICAL", "HOT", "WATCH", "MONITOR")

# Lane B human labels (mass tort). Full Tailwind class strings — never
# concatenated in templates so the content scan of this file emits them.
# Distinct from NHTSA CLASSIFICATION_PALETTE; invest_score is unrelated.
MASS_TORT_LABEL_PALETTE: dict[str, dict[str, str]] = {
    "INVEST": {
        "text": "text-rose-400", "dot": "bg-rose-400",
        "badge": "bg-rose-500/15 text-rose-300 ring-rose-500/30",
    },
    "CHASE": {
        "text": "text-orange-400", "dot": "bg-orange-400",
        "badge": "bg-orange-500/15 text-orange-300 ring-orange-500/30",
    },
    "WATCH": {
        "text": "text-amber-400", "dot": "bg-amber-400",
        "badge": "bg-amber-500/15 text-amber-300 ring-amber-500/30",
    },
    "HOLD": {
        "text": "text-zinc-400", "dot": "bg-zinc-400",
        "badge": "bg-zinc-500/15 text-zinc-300 ring-zinc-500/30",
    },
    # PASS kept for back-compat reads; UI displays PASS as HOLD.
    "PASS": {
        "text": "text-zinc-400", "dot": "bg-zinc-400",
        "badge": "bg-zinc-500/15 text-zinc-300 ring-zinc-500/30",
    },
}
MASS_TORT_LABEL_ORDER = ("INVEST", "CHASE", "WATCH", "HOLD")

MASS_TORT_EVENT_LABELS: dict[str, str] = {
    "jpml_motion": "JPML motion",
    "transfer_order": "Transfer order",
    "tag_along": "Tag-along",
    "settlement": "Settlement",
    "bellwether": "Bellwether",
    "other": "Other",
}

# Stage strip from last_event_type (no separate stage column).
MASS_TORT_STAGE_STRIP: dict[str, str] = {
    "jpml_motion": "Filings",
    "transfer_order": "MDL",
    "tag_along": "MDL",
    "bellwether": "Bellwether",
    "settlement": "Settlement",
    "other": "Other",
}

templates.env.globals["PALETTE"] = CLASSIFICATION_PALETTE
templates.env.globals["CLASSIFICATION_ORDER"] = CLASSIFICATION_ORDER
templates.env.globals["MT_PALETTE"] = MASS_TORT_LABEL_PALETTE
templates.env.globals["MT_LABEL_ORDER"] = MASS_TORT_LABEL_ORDER
templates.env.globals["MT_EVENT_LABELS"] = MASS_TORT_EVENT_LABELS
templates.env.globals["MT_STAGE_STRIP"] = MASS_TORT_STAGE_STRIP
templates.env.globals["mt_decision_label"] = mtq.decision_label
templates.env.globals["mt_preferred_url"] = mtq.preferred_source_url
templates.env.globals["mt_stage_label"] = mtq.stage_strip_label
templates.env.globals["ACTIVITY_WINDOWS"] = queries.ACTIVITY_WINDOWS
templates.env.globals["SOL_YEARS"] = settings.sol_years
# Pure function (row in, label out) — templates call it instead of re-deriving
# the check state from the raw class_action_* columns.
templates.env.globals["filing_status_label"] = filing_status_label

_URL_RE = re.compile(r"https?://[^\s<>\"']+")


def linkify(text: str | None) -> Markup:
    """Escape text, then turn bare http(s) URLs into links.

    Used for the research addendum, which carries Descrybe case links. Escape
    first so nothing in the stored text can inject markup; trailing
    punctuation is left outside the anchor so sentences read naturally.
    """
    if not text:
        return Markup("")
    safe = str(escape(text))

    def _anchor(m: re.Match[str]) -> str:
        url = m.group(0)
        tail = ""
        while url and url[-1] in ".,;:)":
            tail = url[-1] + tail
            url = url[:-1]
        return (
            f'<a href="{url}" target="_blank" rel="noopener" '
            f'class="underline underline-offset-4 hover:text-white">{url}</a>{tail}'
        )

    return Markup(_URL_RE.sub(_anchor, safe))


templates.env.filters["linkify"] = linkify


# ─── Auth ───────────────────────────────────────────────────────────────

def require_auth(request: Request) -> str:
    """Dependency: redirect to /login if not signed in."""
    user = request.session.get("user")
    if not user:
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    return user


@app.exception_handler(303)
async def redirect_handler(_request: Request, exc: HTTPException) -> Response:
    return RedirectResponse(exc.headers.get("Location", "/login"), status_code=303)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request, error: str | None = None) -> Response:
    if request.session.get("user"):
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(
        request, "login.html", {"error": error, "title": "Sign in"}
    )


@app.post("/login")
def login(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
) -> Response:
    users = settings.users()
    if users.get(username) == password:
        request.session["user"] = username
        # Fresh sign-in plays the intro once, then hands off to the dashboard.
        return RedirectResponse("/intro", status_code=303)
    return RedirectResponse("/login?error=invalid", status_code=303)


@app.get("/intro", response_class=HTMLResponse)
def intro(request: Request, user: str = Depends(require_auth)) -> Response:
    """Post-login splash. Standalone page; it redirects itself to `/`."""
    return templates.TemplateResponse(request, "intro.html", {"user": user})


@app.get("/logout")
def logout(request: Request) -> Response:
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


# ─── Dashboard ──────────────────────────────────────────────────────────

PAGE_SIZE = 50


@app.get("/", response_class=HTMLResponse)
def dashboard(
    request: Request,
    user: str = Depends(require_auth),
    window: str = Query("Past 6 months"),
    make: str | None = Query(None),
    # Accept str so the empty-string the filter form submits when "All years"
    # is selected (year=) parses cleanly. Coerce to int below.
    year: str | None = Query(None),
    component: str | None = Query(None),
    classification: str | None = Query(None),
    recall: str | None = Query(None),
    filed: str | None = Query(None),
    tx: str | None = Query(None),
    ewr: str | None = Query(None),
    q: str | None = Query(None),
    sort: str = Query("score"),
    direction: str = Query("desc"),
    page: int = Query(1, ge=1),
) -> Response:
    year_int: int | None = None
    if year:
        try:
            year_int = int(year)
        except ValueError:
            year_int = None
    tx_min: int | None = None
    if tx:
        try:
            tx_min = max(0, int(tx)) or None
        except ValueError:
            tx_min = None
    if sort not in queries.SORT_COLUMNS:
        sort = "score"
    direction = direction.lower()
    if direction not in ("asc", "desc"):
        direction = "desc"
    window_days = queries.ACTIVITY_WINDOWS.get(window)
    offset = (page - 1) * PAGE_SIZE
    # Every query below that has to agree with the table shares this slice.
    active_filters = dict(
        activity_window_days=window_days,
        make=make,
        model_year=year_int,
        component=component,
        classification=classification,
        recall=recall,
        filed=filed,
        tx_min=tx_min,
        ewr=ewr,
        search=q,
    )
    clusters, total = queries.list_clusters(
        **active_filters,
        sort=sort,
        direction=direction,
        limit=PAGE_SIZE,
        offset=offset,
    )
    counts = queries.classification_counts(
        **{k: v for k, v in active_filters.items() if k != "classification"}
    )
    last_page = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    stat_sparks = queries.classification_sparklines(months=12)
    chart_ctx = _chart_context(stat_sparks, active_filters)

    sparklines = queries.sparklines_for_clusters(
        [c["id"] for c in clusters], months=12
    )

    from datetime import date as _date
    today_local = _date.today()
    for c in clusters:
        last = c.get("last_complaint_date")
        c["days_since_last"] = (today_local - last).days if last else None
        c["sparkline"] = sparklines.get(c["id"], [])
        c["sparkline_max"] = max(c["sparkline"]) if c["sparkline"] else 0

    # Build a query string preserving filters for pagination links.
    from urllib.parse import urlencode
    # Filters only (no sort/direction) — used by sortable column headers so
    # clicking a header keeps the filter context.
    filter_params = {
        "window": window, "make": make or "", "year": year_int or "",
        "component": component or "", "classification": classification or "",
        "recall": recall or "", "filed": filed or "", "tx": tx_min or "", "ewr": ewr or "", "q": q or "",
    }
    filters_qs = urlencode({k: v for k, v in filter_params.items() if v})
    # Filters + sort/direction — used by pagination links so the page stays sorted.
    base_params = {
        **filter_params,
        "sort": sort if sort != "score" else "",
        "direction": direction if (sort != "score" or direction != "desc") else "",
    }
    base_qs = urlencode({k: v for k, v in base_params.items() if v})

    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {
            "title": "SIGNAL",
            "user": user,
            "active_nav": "clusters",
            "clusters": clusters,
            "total": total,
            "counts": counts,
            "stat_sparks": stat_sparks,
            "makes": queries.all_makes(),
            "years": queries.all_years(),
            "components": queries.all_components(),
            "selected_window": window,
            "selected_make": make,
            "selected_year": year_int,
            "selected_component": component,
            "selected_recall": recall or "",
            "selected_filed": filed or "",
            "selected_tx": str(tx_min) if tx_min else "",
            "selected_ewr": ewr or "",
            "selected_sort": sort,
            "selected_direction": direction,
            "sort_default_dir": queries.SORT_DEFAULT_DIR,
            "selected_classification": classification or "ALL",
            "q": q or "",
            "page": page,
            "last_page": last_page,
            "page_size": PAGE_SIZE,
            "base_qs": base_qs,
            "filters_qs": filters_qs,
            "last_ingestion": queries.last_ingestion(),
            **chart_ctx,
            **_ticker_ctx(),
        },
    )


# Chart geometry (SVG viewBox units). Kept next to the route so the template
# only ever draws what it is handed.
VOLUME_W, VOLUME_H, VOLUME_PAD_X, VOLUME_PAD_Y = 320, 120, 4, 8
HBAR_MAX_W = 100  # percent of the track


def _chart_context(stat_sparks: dict[str, list[int]], active_filters: dict) -> dict:
    """Series + SVG geometry for the chart cards.

    Volume: total monthly complaints across tracked clusters (de-emphasis
    gray) with the score >= 70 slice (HOT + CRITICAL) as the emphasized line.
    Two series, one hue + gray — the dataviz "emphasis" form.
    Breakdowns: nominal categories, so one hue for every bar.
    """
    axis = queries.months_axis(12)
    n = len(axis)
    total = [sum(v[i] for v in stat_sparks.values()) for i in range(n)]
    hot = [stat_sparks["CRITICAL"][i] + stat_sparks["HOT"][i] for i in range(n)]
    y_max = charts.nice_max(max(total) if total else 0)
    box = dict(width=VOLUME_W, height=VOLUME_H, y_max=y_max,
               pad_x=VOLUME_PAD_X, pad_y=VOLUME_PAD_Y)
    pts_total = charts.scale_points(total, **box)
    pts_hot = charts.scale_points(hot, **box)
    baseline = VOLUME_H - VOLUME_PAD_Y
    inner_h = VOLUME_H - 2 * VOLUME_PAD_Y
    tick_rows = [
        {"value": t, "y": round(baseline - inner_h * t / y_max, 1)}
        for t in charts.y_ticks(y_max, n=2)
    ]
    volume_points = [
        {
            "month": m, "label": m.strftime("%b"), "total": total[i], "hot": hot[i],
            "x": pts_total[i][0], "y_total": pts_total[i][1], "y_hot": pts_hot[i][1],
        }
        for i, m in enumerate(axis)
    ]
    return {
        "volume": {
            "w": VOLUME_W, "h": VOLUME_H, "baseline": baseline,
            "points": volume_points,
            "total_path": charts.line_path(pts_total),
            "total_area": charts.area_path(pts_total, baseline_y=baseline),
            "hot_path": charts.line_path(pts_hot),
            "ticks": tick_rows,
            "sum_total": sum(total), "sum_hot": sum(hot),
        },
        "by_component": charts.hbar_layout(
            queries.breakdown_in_view("component", limit=7, **active_filters),
            max_width=HBAR_MAX_W,
        ),
        "by_make": charts.hbar_layout(
            queries.breakdown_in_view("make", limit=7, **active_filters),
            max_width=HBAR_MAX_W,
        ),
        "signals": queries.signal_counts_in_view(**active_filters),
    }


# ─── Memos ──────────────────────────────────────────────────────────────

MEMO_PAGE_SIZE = 25


@app.get("/memos", response_class=HTMLResponse)
def memos_page(
    request: Request,
    user: str = Depends(require_auth),
    q: str | None = Query(None, max_length=120),
    page: int = Query(1, ge=1),
) -> Response:
    """Every AI viability memo in one place, newest first."""
    offset = (page - 1) * MEMO_PAGE_SIZE
    memos, total = queries.list_memos(search=q, limit=MEMO_PAGE_SIZE, offset=offset)
    last_page = max(1, (total + MEMO_PAGE_SIZE - 1) // MEMO_PAGE_SIZE)
    for m in memos:
        at_gen = m.get("memo_complaint_count_at_gen")
        m["new_since_memo"] = (m["complaint_count"] - at_gen) if at_gen else 0
    return templates.TemplateResponse(
        request,
        "memos.html",
        {
            "title": "SIGNAL — Memos",
            "user": user,
            "active_nav": "memos",
            "memos": memos,
            "total": total,
            "q": q or "",
            "page": page,
            "last_page": last_page,
            "page_size": MEMO_PAGE_SIZE,
            **_ticker_ctx(),
        },
    )


# ─── Injury first (read-only second ranking) ───────────────────────────

INJURY_PAGE_SIZE = 50


@app.get("/injury-first", response_class=HTMLResponse)
def injury_first_page(
    request: Request,
    user: str = Depends(require_auth),
    view: str = Query("rollup", pattern="^(rollup|per-year)$"),
    make: str | None = Query(None, max_length=40),
    probe: bool = Query(False),
    page: int = Query(1, ge=1),
) -> Response:
    """Clusters ranked by harm, not by class-action score. Writes nothing."""
    rows, total = queries.list_injury_first(
        view=view, make=make or None, probe_only=probe,
        limit=INJURY_PAGE_SIZE, offset=(page - 1) * INJURY_PAGE_SIZE,
    )
    last_page = max(1, (total + INJURY_PAGE_SIZE - 1) // INJURY_PAGE_SIZE)
    return templates.TemplateResponse(
        request,
        "injury_first.html",
        {
            "title": "SIGNAL — Injury first",
            "user": user,
            "active_nav": "injury",
            "rows": rows,
            "total": total,
            "view": view,
            "make": make or "",
            "probe": probe,
            "page": page,
            "last_page": last_page,
            "page_size": INJURY_PAGE_SIZE,
            **_ticker_ctx(),
        },
    )


# ─── Mass tort (Lane B, internal) ───────────────────────────────────────
# List + slide-in drawer. Uses mass_tort_queries only — no NHTSA charts,
# no Filevine, no Jev. Alerts are a later PR; Searcher harvest write is PUT /api/mass-tort/matters/{slug}/harvest.


@app.get("/mass-tort", response_class=HTMLResponse)
def mass_tort_page(
    request: Request,
    user: str = Depends(require_auth),
    label: str | None = Query(None),
) -> Response:
    """Internal Mass Tort tab: INVEST stack on top; filter WATCH / HOLD / all."""
    selected = (label or "ALL").upper()
    if selected == "ALL":
        selected = "ALL"
        filter_label = None
    elif selected in mtq.HUMAN_LABELS:
        filter_label = selected
    else:
        selected = "ALL"
        filter_label = None

    try:
        rows = mtq.list_matters(human_label=filter_label)
    except ValueError:
        rows = mtq.list_matters()
        selected = "ALL"

    # Label counts across the full set (for filter chips), not the filtered slice.
    all_rows = rows if filter_label is None else mtq.list_matters()
    label_counts = {k: 0 for k in MASS_TORT_LABEL_ORDER}
    for r in all_rows:
        hl = mtq.decision_label(r.get("human_label"))
        if hl in label_counts:
            label_counts[hl] += 1
    label_total = sum(label_counts.values())

    matters = mtq.nest_matters_for_display(rows)
    return templates.TemplateResponse(
        request,
        "mass_tort.html",
        {
            "title": "SIGNAL — Mass tort",
            "user": user,
            "active_nav": "mass-tort",
            "matters": matters,
            "total": len(matters),
            "selected_label": selected,
            "label_counts": label_counts,
            "label_total": label_total,
            **_ticker_ctx(),
        },
    )


@app.get("/mass-tort/{slug}/panel", response_class=HTMLResponse)
def mass_tort_panel(
    request: Request,
    slug: str,
    user: str = Depends(require_auth),
) -> Response:
    """Slim detail HTML for the Mass Tort slide-in drawer."""
    row = mtq.get_matter_by_slug(slug)
    if row is None:
        raise HTTPException(404, "Matter not found")
    events = mtq.list_events_for_matter(row["id"])
    urls = row.get("source_urls") or []
    if not isinstance(urls, list):
        urls = list(urls)
    matter = dict(row)
    matter["source_urls"] = [str(u) for u in urls]
    return templates.TemplateResponse(
        request,
        "_mass_tort_panel.html",
        {
            "matter": matter,
            "events": events,
        },
    )


# ─── Cluster detail ─────────────────────────────────────────────────────

@app.get("/cluster/{cluster_id}", response_class=HTMLResponse)
def cluster_detail(
    request: Request,
    cluster_id: int,
    page: int = Query(1, ge=1),
    user: str = Depends(require_auth),
) -> Response:
    cluster = queries.get_cluster(cluster_id)
    if cluster is None:
        raise HTTPException(404, "Cluster not found")

    page_size = 20
    offset = (page - 1) * page_size
    complaints = queries.list_complaints(cluster_id, limit=page_size, offset=offset)
    total = queries.count_complaints(cluster_id)
    last_page = max(1, (total + page_size - 1) // page_size)

    return templates.TemplateResponse(
        request,
        "cluster.html",
        {
            "title": f"{cluster['make']} {cluster['model']} — {cluster['component']}",
            "user": user,
            "cluster": cluster,
            "complaints": complaints,
            "states": queries.states_for_cluster(cluster_id),
            "volume": queries.complaints_per_month(cluster_id),
            "page": page,
            "last_page": last_page,
            "total_complaints": total,
            **_ticker_ctx(),
        },
    )


@app.get("/search", response_class=HTMLResponse)
def search(
    request: Request,
    q: str = Query("", max_length=120),
    user: str = Depends(require_auth),
) -> Response:
    """Cmd+K palette: returns an HTML fragment of matching clusters."""
    results = queries.search_clusters(q, limit=10)
    return templates.TemplateResponse(
        request, "_search_results.html", {"results": results, "q": q}
    )


@app.get("/cluster/{cluster_id}/panel", response_class=HTMLResponse)
def cluster_panel(
    request: Request,
    cluster_id: int,
    user: str = Depends(require_auth),
) -> Response:
    """Slim detail HTML for the dashboard's slide-in side panel."""
    cluster = queries.get_cluster(cluster_id)
    if cluster is None:
        raise HTTPException(404)
    return templates.TemplateResponse(
        request,
        "_panel.html",
        {
            "cluster": cluster,
            "complaints": queries.list_complaints(cluster_id, limit=20, offset=0),
            "states": queries.states_for_cluster(cluster_id),
            "volume": queries.complaints_per_month(cluster_id),
            "total_complaints": queries.count_complaints(cluster_id),
        },
    )


# ─── Admin operations ───────────────────────────────────────────────────
#
# Admin tasks (re-checking filings, rescoring all clusters, manually applying
# migrations) used to require `railway ssh` + manually running scripts. That
# was painful and brittle (PowerShell-on-Windows + remote SSH = bad). The
# admin page below exposes one-click triggers for each operation, runs them
# as background threads, and shows the latest status in-page. No SSH needed.
#
# Tasks run in daemon threads so they survive uvicorn worker recycling
# gracefully and write logs to stdout (visible in Railway Logs tab).

_admin_status: dict[str, dict] = {
    "check_filings": {"state": "idle", "started_at": None, "finished_at": None,
                      "summary": None, "args": None, "error": None},
    "rescore_all":   {"state": "idle", "started_at": None, "finished_at": None,
                      "summary": None, "args": None, "error": None},
    "refresh_complaints": {"state": "idle", "started_at": None, "finished_at": None,
                           "summary": None, "args": None, "error": None},
    "ewr_import": {"state": "idle", "started_at": None, "finished_at": None,
                   "summary": None, "args": None, "error": None},
}
_admin_lock = threading.Lock()


def _admin_run(task_key: str, args: dict, fn, *fn_args, **fn_kwargs) -> None:
    """Background-thread wrapper that updates _admin_status as the task progresses."""
    with _admin_lock:
        _admin_status[task_key].update(
            state="running",
            started_at=datetime.now(timezone.utc),
            finished_at=None,
            summary=None,
            args=args,
            error=None,
        )
    try:
        result = fn(*fn_args, **fn_kwargs)
        with _admin_lock:
            _admin_status[task_key].update(
                state="done",
                finished_at=datetime.now(timezone.utc),
                summary=result,
            )
    except Exception as e:  # noqa: BLE001
        log.exception("admin task %s failed", task_key)
        with _admin_lock:
            _admin_status[task_key].update(
                state="error",
                finished_at=datetime.now(timezone.utc),
                error=str(e),
            )


def _admin_busy(task_key: str) -> bool:
    with _admin_lock:
        return _admin_status[task_key]["state"] == "running"


@app.get("/admin", response_class=HTMLResponse)
def admin_page(request: Request, user: str = Depends(require_auth)) -> Response:
    """Operations dashboard. Shows current task status + buttons to trigger work."""
    with _admin_lock:
        status_snapshot = {k: dict(v) for k, v in _admin_status.items()}
    return templates.TemplateResponse(
        request,
        "admin.html",
        {
            "title": "SIGNAL — Admin",
            "user": user,
            "status": status_snapshot,
            **_ticker_ctx(),
        },
    )


@app.post("/admin/check-filings")
def admin_check_filings(
    request: Request,
    user: str = Depends(require_auth),
    min_score: int = Form(70),
    matched_only: bool = Form(False),
    recheck_days: int | None = Form(None),
) -> Response:
    """Kick off a CourtListener filings check as a background thread."""
    if _admin_busy("check_filings"):
        return RedirectResponse("/admin?msg=already-running", status_code=303)

    from signalwarn.filings_check import run_check_filings

    # Empty field = "use whatever FILINGS_RECHECK_DAYS says here", so the page
    # can't silently narrow the re-check window against the cron's config.
    if recheck_days is None:
        recheck_days = settings.filings_recheck_days
    args = {"min_score": min_score, "matched_only": matched_only,
            "recheck_days": recheck_days}
    threading.Thread(
        target=_admin_run,
        args=("check_filings", args, run_check_filings),
        kwargs={"min_score": min_score, "matched_only": matched_only,
                "recheck_days": recheck_days},
        daemon=True,
        name="check_filings",
    ).start()
    return RedirectResponse("/admin?msg=started", status_code=303)


@app.post("/admin/rescore-all")
def admin_rescore_all(request: Request, user: str = Depends(require_auth)) -> Response:
    """Kick off a full rescore as a background thread."""
    if _admin_busy("rescore_all"):
        return RedirectResponse("/admin?msg=already-running", status_code=303)

    from signalwarn.historical import rescore_all_clusters

    def _run() -> dict:
        n = rescore_all_clusters()
        return {"clusters_rescored": n}

    threading.Thread(
        target=_admin_run,
        args=("rescore_all", {}, _run),
        daemon=True,
        name="rescore_all",
    ).start()
    return RedirectResponse("/admin?msg=started", status_code=303)


@app.post("/admin/refresh-complaints")
def admin_refresh_complaints(
    request: Request,
    user: str = Depends(require_auth),
    lookback_days: int = Form(180),
) -> Response:
    """Pull recent NHTSA complaints on demand (same job as the cron, minus
    memos and emails). Lookback is passed explicitly so this service's env
    can't shorten it."""
    if _admin_busy("refresh_complaints"):
        return RedirectResponse("/admin?msg=already-running", status_code=303)

    from signalwarn.ingestion import run_daily_ingestion

    lookback_days = max(1, min(365, lookback_days))

    def _run() -> dict:
        r = run_daily_ingestion(lookback_days=lookback_days)
        return {
            "ingested": r.ingested,
            "skipped_existing": r.skipped,
            "clusters_touched": r.clusters_touched,
            "errors": len(r.errors),
        }

    threading.Thread(
        target=_admin_run,
        args=("refresh_complaints", {"lookback_days": lookback_days}, _run),
        daemon=True,
        name="refresh_complaints",
    ).start()
    return RedirectResponse("/admin?msg=started", status_code=303)


@app.post("/admin/upload-ewr")
async def admin_upload_ewr(
    request: Request,
    user: str = Depends(require_auth),
    files: list[UploadFile] = File(...),
) -> Response:
    """Ingest NHTSA EWR Death & Injury exports (one file per manufacturer per
    quarter, downloaded by hand from NHTSA's EWR Data Search) and roll the
    counts up onto clusters. Files are read here; DB work runs in the
    background thread like the other admin tasks."""
    if _admin_busy("ewr_import"):
        return RedirectResponse("/admin?msg=already-running", status_code=303)

    from signalwarn.ewr import import_ewr_files

    payload: list[tuple[str, str]] = []
    for f in files:
        raw = await f.read()
        if raw:
            payload.append((f.filename or "upload.txt", raw.decode("utf-8", errors="replace")))
    if not payload:
        return RedirectResponse("/admin?msg=no-files", status_code=303)

    threading.Thread(
        target=_admin_run,
        args=("ewr_import", {"files": [n for n, _ in payload]}, import_ewr_files, payload),
        daemon=True,
        name="ewr_import",
    ).start()
    return RedirectResponse("/admin?msg=started", status_code=303)


# ─── Cluster operations (existing) ──────────────────────────────────────


@app.post("/cluster/{cluster_id}/regenerate-memo", response_class=HTMLResponse)
def regenerate_memo(
    request: Request,
    cluster_id: int,
    user: str = Depends(require_auth),
) -> Response:
    if not settings.anthropic_api_key:
        return HTMLResponse(
            '<div class="text-rose-400 text-sm">ANTHROPIC_API_KEY not set; '
            'memo generation disabled.</div>',
            status_code=400,
        )
    try:
        regenerate_memo_if_needed(cluster_id, force=True)
    except Exception as e:  # noqa: BLE001
        log.exception("memo regen failed for cluster %s", cluster_id)
        return HTMLResponse(
            f'<div class="text-rose-400 text-sm">Failed: {e}</div>',
            status_code=500,
        )

    cluster = queries.get_cluster(cluster_id)
    if cluster is None:
        raise HTTPException(404)
    # Return just the memo card so HTMX can swap it in place.
    return templates.TemplateResponse(
        request, "_memo_card.html", {"cluster": cluster}
    )
