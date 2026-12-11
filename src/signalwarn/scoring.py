"""Scoring engine — assigns 0-100 to each complaint cluster.

Formula matches docs/SIGNAL_TECHNICAL_SPEC.md §7.2 (rebalanced 2026-05-09 to
prioritize Rule 23 class-certification signals over mass-tort severity). Two
intentional deltas from the original spec:
1. Velocity is an additive bonus, not a multiplier: min(30, v30) scaled by the
   recent share (v30 / count), so a recent burst can never invert the ordering
   established by total complaint volume.
2. The 2026-05-09 rebalance lifts numerosity/commonality/manufacturer-knowledge
   weights and reduces severity weights — see commit history for the rationale.

The class-action lens is primary; mass tort is secondary. Severe individual
injury defeats predominance under *Amchem*, so death/injury escalators stay in
scope but no longer dominate the score.
"""
from __future__ import annotations

from dataclasses import dataclass

# Classification thresholds (spec §7.3, lower bound inclusive).
_THRESHOLDS = (
    (90, "CRITICAL"),
    (70, "HOT"),
    (50, "WATCH"),
    (25, "MONITOR"),
    (0, "NOISE"),
)


@dataclass
class ClusterFacts:
    """Inputs to the scoring formula. One per cluster row."""
    complaint_count: int = 0
    velocity_30d: int = 0
    injury_count: int = 0
    death_count: int = 0
    crash_count: int = 0
    fire_count: int = 0
    is_multi_year: bool = False
    nhtsa_investigation_open: bool = False
    recall_issued: bool = False
    class_action_filed: bool = False


def compute_score(facts: ClusterFacts) -> int:
    """Return a 0-100 score for the given cluster facts."""
    # ── NUMEROSITY — Rule 23(a)(1). Volume is THE class-action signal. ──
    count = facts.complaint_count

    # ── VELOCITY — additive bonus; recency can lift, never invert, volume. ──
    v30 = facts.velocity_30d
    velocity_bonus = 0.0
    if count > 0 and v30 > 0:
        velocity_bonus = min(30, v30) * min(1.0, v30 / count)
    base = min(count, 50) + velocity_bonus
    score = base

    # ── COMMONALITY — Rule 23(a)(2). Multi-year systemic defect. ──
    if facts.is_multi_year:
        score += 20

    # ── MANUFACTURER KNOWLEDGE — failure-to-warn / scienter foundation. ──
    if facts.nhtsa_investigation_open:
        score += 25
    if facts.recall_issued:
        score += 30

    # ── SEVERITY ESCALATORS — secondary (mass-tort lens). Reduced weights. ──
    if facts.injury_count > 0:
        score += 10
    if facts.death_count > 0:
        score += 20
    if facts.crash_count > 0:
        score += 5
    if facts.fire_count > 0:
        score += 10

    # ── EXISTING CLASS ACTION PENALTY — we want to be early. ──
    if facts.class_action_filed:
        score -= 30

    return max(0, min(100, int(round(score))))


def classify(score: int) -> str:
    """Return CRITICAL / HOT / WATCH / MONITOR / NOISE for a score."""
    for lower, label in _THRESHOLDS:
        if score >= lower:
            return label
    return "NOISE"
