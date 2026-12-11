"""Render every dashboard template against a fake context.

No database: this only proves the Jinja templates compile and that every
variable / palette key they reference is supplied by the routes. A missing
context key or a typo in a macro fails here instead of as a 500 in prod.
"""

from __future__ import annotations

import os
import re
from datetime import date, datetime
from types import SimpleNamespace

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql://x:x@localhost:5432/x")

from web import app as webapp  # env must be set before this import
from web import queries

TODAY = date.today()


def _cluster(**over):
    base = dict(
        id=7,
        make="FORD",
        model="F-150",
        model_year=2019,
        component="ENGINE",
        is_multi_year=False,
        complaint_count=412,
        injury_count=3,
        death_count=0,
        crash_count=5,
        fire_count=1,
        velocity_30d=18,
        score=84,
        classification="HOT",
        first_complaint_date=date(2019, 3, 1),
        last_complaint_date=TODAY,
        recall_issued=True,
        nhtsa_investigation_open=False,
        class_action_filed=True,
        class_action_status="pending",
        class_action_case_name="Doe v. Ford Motor Co.",
        class_action_court="E.D. Mich.",
        class_action_filed_date=date(2024, 1, 5),
        class_action_url="https://example.test/x",
        viability_memo="Numerosity looks strong.",
        memo_generated_at=datetime(2026, 5, 9, 14, 3),
        has_memo=True,
        tx_complaint_count=12,
        ewr_incident_count=2,
        ewr_death_count=1,
        ewr_injury_count=3,
        days_since_last=0,
        sparkline=[1, 4, 2, 0, 3],
        sparkline_max=4,
    )
    base.update(over)
    if "year_label" not in over:
        if base.get("model_year") is not None:
            base["year_label"] = str(base["model_year"])
        elif base.get("year_min") is not None and base.get("year_max") is not None:
            ymin, ymax = base["year_min"], base["year_max"]
            base["year_label"] = str(ymin) if ymin == ymax else f"{ymin}–{ymax}"
        else:
            base.setdefault("year_min", None)
            base.setdefault("year_max", None)
            base["year_label"] = "Multi-year"
    return base


def _render(name: str, **ctx) -> str:
    return webapp.templates.env.get_template(name).render(**ctx)


def _dashboard_ctx(**over):
    sparks = {k: [0, 2, 5, 3, 1, 0, 4, 6, 2, 1, 0, 3] for k in webapp.CLASSIFICATION_ORDER}
    ctx = dict(
        title="SIGNAL",
        user="jim",
        clusters=[
            _cluster(),
            _cluster(
                id=8,
                classification="CRITICAL",
                score=100,
                model_year=None,
                is_multi_year=True,
                year_min=2015,
                year_max=2024,
                has_memo=False,
                class_action_filed=False,
            ),
        ],
        total=2,
        counts={"CRITICAL": 1, "HOT": 1},
        stat_sparks=sparks,
        makes=["FORD", "TOYOTA"],
        years=[2020, 2019],
        components=["ENGINE", "BRAKES"],
        selected_window="Past 6 months",
        selected_make=None,
        selected_year=None,
        selected_component=None,
        selected_recall="",
        selected_filed="",
        selected_tx="",
        selected_ewr="",
        selected_sort="score",
        selected_direction="desc",
        sort_default_dir=queries.SORT_DEFAULT_DIR,
        selected_classification="ALL",
        q="",
        page=1,
        last_page=1,
        page_size=50,
        base_qs="",
        filters_qs="window=Past+6+months",
        last_ingestion=None,
        ticker={
            "complaints_scanned": 1000,
            "clusters_tracked": 50,
            "memos_written": 4,
            "last_refresh": datetime(2026, 9, 1, 2, 0),
        },
    )
    ctx.update(over)
    return ctx


@pytest.fixture
def chart_ctx(monkeypatch):
    """_chart_context hits the DB for the breakdowns; stub those two queries."""
    monkeypatch.setattr(
        queries,
        "breakdown_in_view",
        lambda column, limit=8, **f: [{"label": "ENGINE", "n": 12}, {"label": "BRAKES", "n": 3}],
    )
    monkeypatch.setattr(
        queries,
        "signal_counts_in_view",
        lambda **f: {"clusters": 15, "recall": 4, "probe": 1, "filed": 2, "memo": 6},
    )
    sparks = {k: [0, 2, 5, 3, 1, 0, 4, 6, 2, 1, 0, 3] for k in webapp.CLASSIFICATION_ORDER}
    return webapp._chart_context(sparks, {})


def test_dashboard_renders_with_charts_and_filters(chart_ctx):
    html = _render("dashboard.html", **_dashboard_ctx(**chart_ctx))
    # new filters are wired with real labels
    for fid in (
        "f-window",
        "f-make",
        "f-year",
        "f-component",
        "f-class",
        "f-recall",
        "f-filed",
        "f-tx",
        "f-ewr",
        "f-q",
    ):
        assert f'for="{fid}"' in html and f'id="{fid}"' in html
    # sortable headers expose aria-sort on the active column only
    assert html.count("aria-sort=") == 1 and 'aria-sort="descending"' in html
    # every row has a real link to its cluster page
    assert html.count('class="row-link') == 2
    # charts: volume paths + both breakdowns + signals strip
    assert '<path d="M' in html and "vol-hit" in html
    assert "By component" in html and "By make" in html
    assert "class action filed" in html
    # score meter renders 10 segments per row, lit count matches score
    assert html.count('<span class="meter') >= 2
    # tags: filed + memo pills, no redundant multi-year pill
    assert ">filed<" in html and ">memo<" in html and "multi-year" not in html.lower()
    # no stale globals
    assert "CLASSIFICATION_BADGE" not in html


def test_dashboard_empty_state_offers_reset(chart_ctx):
    html = _render(
        "dashboard.html", **_dashboard_ctx(clusters=[], total=0, selected_make="FORD", **chart_ctx)
    )
    assert "No clusters match these filters." in html and "Reset filters" in html


def test_panel_and_search_results_render():
    c = _cluster()
    html = _render(
        "_panel.html",
        cluster=c,
        complaints=[
            {
                "date_complaint_filed": TODAY,
                "state": "TX",
                "crash": True,
                "deaths": 0,
                "injuries": 1,
                "description": "x" * 300,
            }
        ],
        states=["TX", "CA"],
        volume=[{"month": date(2026, 8, 1), "n": 3}, {"month": date(2026, 9, 1), "n": 5}],
        total_complaints=412,
    )
    assert 'id="panel-title"' in html and "data-autofocus" in html and "Doe v. Ford" in html
    res = _render("_search_results.html", q="ford", results=[c])
    assert 'role="option"' in res and "F-150" in res
    assert "No matches" in _render("_search_results.html", q="zzz", results=[])
    assert "Type to search" in _render("_search_results.html", q="", results=[])


def test_cluster_login_admin_render():
    html = _render(
        "cluster.html",
        title="x",
        user="jim",
        cluster=_cluster(),
        complaints=[],
        states=[],
        volume=[],
        page=1,
        last_page=1,
        total_complaints=0,
        ticker=None,
    )
    assert (
        "Class action pending" in html and "View as table" not in html
    )  # no volume -> no table toggle
    assert "Sign in" in _render("login.html", error="invalid", title="Sign in")
    status = {
        k: {
            "state": "idle",
            "started_at": None,
            "finished_at": None,
            "summary": None,
            "args": None,
            "error": None,
        }
        for k in ("check_filings", "rescore_all", "refresh_complaints", "ewr_import")
    }
    req = SimpleNamespace(query_params={"msg": "started"})
    html = _render("admin.html", title="x", user="jim", status=status, request=req, ticker=None)
    assert "Task started" in html and 'for="min-score"' in html
    assert 'for="lookback-days"' in html and "/admin/refresh-complaints" in html
    assert 'enctype="multipart/form-data"' in html and 'name="files"' in html


def _cluster_page(**over) -> str:
    return _render(
        "cluster.html",
        title="x",
        user="jim",
        cluster=_cluster(**over),
        complaints=[],
        states=[],
        volume=[],
        page=1,
        last_page=1,
        total_complaints=0,
        ticker=None,
    )


def test_cluster_page_distinguishes_same_defect_from_vehicle_level_match():
    same = _cluster_page(class_action_filed=True, class_action_same_defect=True)
    assert "this defect" in same
    assert "this vehicle" not in same

    vehicle = _cluster_page(class_action_filed=True, class_action_same_defect=False)
    assert "this vehicle" in vehicle
    assert "this defect" not in vehicle

    none = _cluster_page(class_action_filed=False, class_action_same_defect=False)
    assert "this vehicle" not in none and "this defect" not in none


def test_admin_page_links_to_system_map():
    """The system map is reachable from /admin and opens in a new tab."""
    status = {
        k: {
            "state": "idle",
            "started_at": None,
            "finished_at": None,
            "summary": None,
            "args": None,
            "error": None,
        }
        for k in ("check_filings", "rescore_all", "refresh_complaints", "ewr_import")
    }
    req = SimpleNamespace(query_params={})
    html = _render("admin.html", title="x", user="jim", status=status, request=req, ticker=None)
    assert "https://claude.ai/artifact/TFN9z6LajVTrM9c79yFEhL" in html
    assert "System map" in html
    assert 'target="_blank"' in html
    assert 'rel="noopener"' in html


def test_palette_values_are_full_class_strings():
    """Tailwind's scanner only emits classes it sees verbatim in app.py."""
    for tier, spec in webapp.CLASSIFICATION_PALETTE.items():
        for key in ("text", "dot", "bar", "spark", "spark_stat", "badge"):
            assert spec[key], (tier, key)
            for cls in spec[key].split():
                assert "-" in cls and not cls.endswith("-"), (tier, key, cls)


def test_memos_page_renders_and_header_tab_is_active():
    long_memo = "Numerosity: strong. " * 60  # > 600 chars -> collapsible
    rows = [
        {
            **_cluster(),
            "new_since_memo": 40,
            "memo_complaint_count_at_gen": 372,
            "viability_memo": long_memo,
        },
        {
            **_cluster(
                id=9,
                class_action_status="terminated",
                class_action_filed=True,
                viability_memo="Short memo.",
                memo_generated_at=None,
            ),
            "new_since_memo": 0,
        },
    ]
    html = _render(
        "memos.html",
        title="x",
        user="jim",
        active_nav="memos",
        memos=rows,
        total=2,
        q="",
        page=1,
        last_page=1,
        page_size=25,
        ticker=None,
    )
    assert 'aria-current="page"' in html and ">Memos</a>" in html
    assert "Read the full memo" in html and "+40 since memo" in html
    assert ">case closed<" in html
    assert html.count('href="/cluster/7"') >= 2
    empty = _render(
        "memos.html",
        title="x",
        user="jim",
        active_nav="memos",
        memos=[],
        total=0,
        q="brakes",
        page=1,
        last_page=1,
        page_size=25,
        ticker=None,
    )
    assert "No memos mention" in empty


# ── SOL + filed-case exclusion (2026-09-18) ──────────────────────────────────


def test_dashboard_class_action_filter_defaults_to_excluded(chart_ctx):
    html = _render("dashboard.html", **_dashboard_ctx(**chart_ctx))
    assert "Show filed only" in html
    assert "Not yet filed" not in html and "Pending case" not in html
    assert "penalty" not in html  # filed clusters are hidden, not penalised, in the default view


def test_cluster_page_shows_time_barred_count():
    ctx = dict(
        title="x", user="jim", complaints=[], states=[], volume=[], page=1, last_page=1,
        total_complaints=20, ticker=None,
    )
    html = _render("cluster.html", cluster=_cluster(complaint_count=14, time_barred_count=6), **ctx)
    assert "6 time-barred" in html and "4 years" in html
    html = _render("cluster.html", cluster=_cluster(time_barred_count=0), **ctx)
    assert "time-barred" not in html


def test_panel_shows_time_barred_count():
    ctx = dict(complaints=[], states=[], volume=[], total_complaints=20)
    html = _render("_panel.html", cluster=_cluster(time_barred_count=6), **ctx)
    assert "6 time-barred" in html
    html = _render("_panel.html", cluster=_cluster(time_barred_count=0), **ctx)
    assert "time-barred" not in html


def test_class_action_pill_reflects_status():
    ctx = dict(
        title="x", user="jim", complaints=[], states=[], volume=[], page=1, last_page=1,
        total_complaints=0, ticker=None,
    )
    html = _render("cluster.html", cluster=_cluster(class_action_status="terminated"), **ctx)
    assert "Class action terminated" in html and "Class action pending" not in html


# --- /investigate research addendum -------------------------------------------


def test_linkify_escapes_html_and_links_urls():
    out = str(webapp.linkify("<b>x</b> see https://descrybe.com/share/c1?v=2 now"))
    assert "&lt;b&gt;x&lt;/b&gt;" in out
    assert '<a href="https://descrybe.com/share/c1?v=2"' in out
    assert 'rel="noopener"' in out
    assert str(webapp.linkify(None)) == ""


def test_research_card_renders_addendum_with_links():
    c = _cluster(
        research_memo="BOTTOM LINE\nSee https://descrybe.com/share/case-viewer/c173489 (Wolin).",
        research_generated_at=datetime(2026, 9, 18, 10, 30),
    )
    html = _render("_research_card.html", cluster=c)
    assert "Research addendum" in html
    assert '<a href="https://descrybe.com/share/case-viewer/c173489"' in html
    assert "Sep 18, 2026" in html


def test_research_card_empty_state_names_the_skill():
    c = _cluster(research_memo=None, research_generated_at=None)
    html = _render("_research_card.html", cluster=c)
    assert "/investigate 7" in html


def test_memos_page_flags_researched_clusters():
    m = _cluster(research_memo="x", new_since_memo=0)
    m2 = _cluster(id=9, research_memo=None, new_since_memo=0)
    html = _render(
        "memos.html", title="Memos", user="jim", active_nav="memos", memos=[m, m2],
        total=2, page=1, last_page=1, page_size=25, q="", last_ingestion=None,
        ticker={
            "complaints_scanned": 1, "clusters_tracked": 1, "memos_written": 1, "last_refresh": None
        },
    )
    assert html.count(">researched<") == 1


# ─── Post-login intro ───────────────────────────────────────────────────

INTRO_BRANDS = 25


def test_intro_renders_logo_stream_with_static_files():
    html = _render("intro.html", user="jim")
    assert html.count('class="brand"') == INTRO_BRANDS
    assert '<img src="data:' not in html  # logos are served from /static, not inlined
    assert "Chakra Petch" in html and "IBM Plex Sans" in html  # matches the dashboard
    assert "AUTOMOTIVE DEFECT INTELLIGENCE" in html and "GLOBAL" not in html
    assert 'location.replace(DASHBOARD)' in html and 'DASHBOARD = "/"' in html
    for src in re.findall(r'src="/static/logos/([a-z-]+\.png)"', html):
        assert (webapp.WEB_ROOT / "static" / "logos" / src).is_file(), src


def test_login_plays_intro_once_then_dashboard_owns_the_session():
    from fastapi.testclient import TestClient

    username, password = next(iter(webapp.settings.users().items()))
    client = TestClient(webapp.app, base_url="https://testserver", follow_redirects=False)

    assert client.get("/intro").status_code == 303  # anonymous -> /login
    assert client.get("/intro").headers["location"] == "/login"

    r = client.post("/login", data={"username": username, "password": password})
    assert r.status_code == 303 and r.headers["location"] == "/intro"

    r = client.get("/intro")
    assert r.status_code == 200 and 'class="brand"' in r.text


def test_all_years_vehicle_label_uses_year_span(chart_ctx):
    """ALL_YEARS rollups show min–max (or Multi-year), never the literal 'All years'."""
    span = _cluster(model_year=None, is_multi_year=True, year_min=2015, year_max=2024)
    single = _cluster(
        id=9, model_year=None, is_multi_year=True, year_min=2019, year_max=2019
    )
    fallback = _cluster(
        id=10, model_year=None, is_multi_year=True, year_min=None, year_max=None
    )

    dash = _render(
        "dashboard.html",
        **_dashboard_ctx(clusters=[span, single, fallback], total=3, **chart_ctx),
    )
    assert '<option value="">All years</option>' in dash
    body = dash.replace('<option value="">All years</option>', "")
    assert "All years" not in body
    assert "2015–2024" in dash
    assert "Multi-year" in dash

    panel = _render(
        "_panel.html",
        cluster=span,
        complaints=[],
        states=[],
        volume=[],
        total_complaints=0,
    )
    assert "2015–2024 · Ford F-150" in panel
    assert "All years" not in panel

    cluster_page = _render(
        "cluster.html",
        title="x",
        user="jim",
        cluster=span,
        complaints=[],
        states=[],
        volume=[],
        page=1,
        last_page=1,
        total_complaints=0,
        ticker=None,
    )
    assert "2015–2024 · Ford F-150" in cluster_page

    search = _render("_search_results.html", q="ford", results=[span, fallback])
    assert "2015–2024" in search and "Multi-year" in search
    assert "All years" not in search

    memo_row = {
        **span,
        "new_since_memo": 0,
        "memo_complaint_count_at_gen": 100,
        "viability_memo": "Short.",
        "research_memo": None,
    }
    memos = _render(
        "memos.html",
        title="x",
        user="jim",
        active_nav="memos",
        memos=[memo_row],
        total=1,
        q="",
        page=1,
        last_page=1,
        page_size=25,
        ticker=None,
    )
    assert "2015–2024 · Ford F-150" in memos
    assert "All years" not in memos


def test_dashboard_filter_option_still_says_all_years(chart_ctx):
    """Filter dropdown placeholder means 'no year filter' — leave its text alone."""
    html = _render("dashboard.html", **_dashboard_ctx(**chart_ctx))
    assert '<option value="">All years</option>' in html


def test_injury_first_page_renders_and_nav_tab_present():
    row = {**_cluster(), "harm": 55, "year_label": "2021–2026"}
    html = _render("injury_first.html", title="x", user="jim", active_nav="injury", rows=[row],
                   total=1, view="rollup", make="", probe=False, page=1, last_page=1,
                   page_size=50, ticker=None)
    assert ">Injury first</a>" in html and 'aria-current="page"' in html
    assert ">55<" in html and "does not change any score" in html and "class action filed" in html
    empty = _render("injury_first.html", title="x", user="jim", active_nav="injury", rows=[],
                    total=0, view="per-year", make="FORD", probe=True, page=1, last_page=1,
                    page_size=50, ticker=None)
    assert "No clusters match." in empty
