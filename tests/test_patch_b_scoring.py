"""Patch B: additive velocity bonus properties and exact branch values."""
from __future__ import annotations

import pytest

from signalwarn.scoring import ClusterFacts, compute_score


def test_volume_leader_not_inverted_by_recent_burst():
    """50 complaints with no recent activity outrank 17 all-recent complaints."""
    quiet_volume = compute_score(ClusterFacts(complaint_count=50, velocity_30d=0))
    recent_burst = compute_score(ClusterFacts(complaint_count=17, velocity_30d=17))
    assert quiet_volume > recent_burst


@pytest.mark.parametrize("v30", [0, 1, 5, 10, 17, 30, 40, 100])
def test_adding_complaint_never_lowers_score_at_fixed_velocity(v30):
    for count in range(0, 50):
        before = compute_score(ClusterFacts(complaint_count=count, velocity_30d=v30))
        after = compute_score(
            ClusterFacts(complaint_count=count + 1, velocity_30d=v30)
        )
        assert after >= before, (count, v30, before, after)


def test_all_recent_outscores_none_recent():
    all_recent = compute_score(ClusterFacts(complaint_count=30, velocity_30d=30))
    none_recent = compute_score(ClusterFacts(complaint_count=30, velocity_30d=0))
    assert all_recent > none_recent


# ─── Exact hand-computed values, one per branch ─────────────────────────

def test_exact_count_zero_branch():
    # count == 0 forces velocity_bonus to 0:
    # base = min(0, 50) + 0 = 0
    assert compute_score(ClusterFacts(complaint_count=0, velocity_30d=10)) == 0


def test_exact_v30_zero_branch():
    # v30 == 0 forces velocity_bonus to 0:
    # base = min(20, 50) + 0 = 20
    assert compute_score(ClusterFacts(complaint_count=20, velocity_30d=0)) == 20


def test_exact_full_recent_share_branch():
    # v30 == count, so min(1.0, v30 / count) = 1.0:
    # base = min(30, 50) + min(30, 30) * 1.0 = 30 + 30 = 60
    assert compute_score(ClusterFacts(complaint_count=30, velocity_30d=30)) == 60


def test_exact_partial_recent_share_branch():
    # 0 < v30 < count:
    # base = min(20, 50) + min(30, 10) * min(1.0, 10/20) = 20 + 10 * 0.5 = 25
    assert compute_score(ClusterFacts(complaint_count=20, velocity_30d=10)) == 25


def test_exact_velocity_cap_branch():
    # v30 > 30 hits the min(30, v30) cap:
    # base = min(100, 50) + min(30, 40) * min(1.0, 40/100) = 50 + 30 * 0.4 = 62
    assert compute_score(ClusterFacts(complaint_count=100, velocity_30d=40)) == 62
