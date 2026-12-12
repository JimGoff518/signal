"""Parser tests for recommended_action and its mapping to Jev option names."""
from __future__ import annotations

import pytest

from signalwarn import research
from signalwarn.jev_shadow import NEXT_HUMAN_ACTION_OPTIONS, claude_action_to_jev_option


@pytest.mark.parametrize(
    ("memo", "expected"),
    [
        # Plain phrases, as the prompt asks for them.
        ("RECOMMENDED ACTION: INVESTIGATE NOW", "INVESTIGATE NOW"),
        ("RECOMMENDED ACTION: MONITOR CLOSELY", "MONITOR CLOSELY"),
        ("RECOMMENDED ACTION: LOW PRIORITY", "LOW PRIORITY"),
        # Brackets, trailing period, trailing prose.
        ("RECOMMENDED ACTION: [INVESTIGATE NOW]", "INVESTIGATE NOW"),
        ("RECOMMENDED ACTION: INVESTIGATE NOW.", "INVESTIGATE NOW"),
        ("RECOMMENDED ACTION: [MONITOR CLOSELY] \u2014 volume still climbing.", "MONITOR CLOSELY"),
        # Markdown around the whole line, the label, or the value.
        ("**RECOMMENDED ACTION: INVESTIGATE NOW**", "INVESTIGATE NOW"),
        ("**RECOMMENDED ACTION:** INVESTIGATE NOW", "INVESTIGATE NOW"),
        ("RECOMMENDED ACTION: **INVESTIGATE NOW**", "INVESTIGATE NOW"),
        ("**RECOMMENDED ACTION:** **Monitor Closely**", "MONITOR CLOSELY"),
        ("*Recommended Action:* _Low Priority_", "LOW PRIORITY"),
        ("- **Recommended Action**: [Investigate Now]", "INVESTIGATE NOW"),
        # Case variants.
        ("Recommended Action: Investigate Now", "INVESTIGATE NOW"),
        ("RECOMMENDED ACTION: Investigate now", "INVESTIGATE NOW"),
        # Underscores.
        ("RECOMMENDED ACTION: INVESTIGATE_NOW", "INVESTIGATE NOW"),
        ("RECOMMENDED ACTION: **LOW_PRIORITY**", "LOW PRIORITY"),
        # Value on the next line.
        ("RECOMMENDED ACTION:\nINVESTIGATE NOW", "INVESTIGATE NOW"),
        # Jev's fourth option, written with a space.
        ("RECOMMENDED ACTION: SKIP FILED", "SKIP FILED"),
        # Inside a full memo.
        (
            "CASE TYPE: CLASS ACTION\n...\nRECOMMENDED ACTION: **Investigate Now**\n\nKeep it short.",
            "INVESTIGATE NOW",
        ),
    ],
)
def test_recommended_action_reads_formatted_lines(memo, expected):
    assert research.recommended_action(memo) == expected


@pytest.mark.parametrize(
    "memo",
    [
        # Copied template: slash between options.
        "RECOMMENDED ACTION: [INVESTIGATE NOW / MONITOR CLOSELY / LOW PRIORITY]",
        "RECOMMENDED ACTION: **INVESTIGATE NOW / MONITOR CLOSELY / LOW PRIORITY**",
        # More than one option named, no slash.
        "RECOMMENDED ACTION: INVESTIGATE NOW or MONITOR CLOSELY",
        # Unknown or partial values are not guessed.
        "RECOMMENDED ACTION: MONITOR",
        "RECOMMENDED ACTION: INVESTIGATE",
        "RECOMMENDED ACTION: FILE SUIT",
        "RECOMMENDED ACTION:",
        # No action line.
        "No action line here.",
        "",
        None,
    ],
)
def test_recommended_action_none_for_templates_and_unknowns(memo):
    assert research.recommended_action(memo) is None


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        ("INVESTIGATE NOW", "INVESTIGATE_NOW"),
        ("MONITOR CLOSELY", "MONITOR_CLOSELY"),
        ("LOW PRIORITY", "LOW_PRIORITY"),
        ("SKIP FILED", "SKIP_FILED"),
        ("investigate_now", "INVESTIGATE_NOW"),
        ("INVESTIGATE", None),
        ("FILE SUIT", None),
        ("", None),
        (None, None),
    ],
)
def test_claude_action_maps_to_jev_option_names(action, expected):
    mapped = claude_action_to_jev_option(action)
    assert mapped == expected
    assert mapped is None or mapped in NEXT_HUMAN_ACTION_OPTIONS


def test_memo_line_flows_to_jev_option_name():
    memo = "**RECOMMENDED ACTION:** **Monitor closely**"
    assert claude_action_to_jev_option(research.recommended_action(memo)) == "MONITOR_CLOSELY"
