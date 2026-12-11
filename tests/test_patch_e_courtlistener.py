"""Patch E1: the EXHAUST bucket feeds the CourtListener query builder."""
from __future__ import annotations

from signalwarn.courtlistener import COMPONENT_KEYWORDS, build_query


EXHAUST_TERMS = ("exhaust", "carbon monoxide", "fumes", "muffler")


def test_exhaust_bucket_exists_with_terms():
    terms = COMPONENT_KEYWORDS["EXHAUST"]
    for term in EXHAUST_TERMS:
        assert term in terms


def test_build_query_for_exhaust_contains_its_terms():
    q = build_query("FORD", "F-150", "EXHAUST")
    assert q is not None
    assert "Ford" in q and "F-150" in q and "class action" in q
    for term in EXHAUST_TERMS:
        assert term in q
