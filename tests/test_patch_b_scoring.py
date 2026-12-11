from signalwarn.scoring import ClusterFacts, compute_score


def test_velocity_tripled_rule_for_all_recent_complaints():
    assert compute_score(ClusterFacts(complaint_count=17, velocity_30d=17)) == 51
