"""Synthetic controls for native serialization, without calls or saved answers."""
import pytest

from lexbench_webfetch.metrics import task_passed
from lexbench_webfetch.scoring import score_attempt
from lexbench_webfetch.scoring_regressions import load_scoring_regressions


def scoring_controls():
    for name, control in load_scoring_regressions().items():
        if name.startswith('native-serialization-'):
            yield control


@pytest.mark.parametrize('control', list(scoring_controls()), ids=lambda row: row['id'])
def test_native_serialization_controls(control):
    metrics = score_attempt(control['case'], control['artifact'].encode(), ok=control['ok'])
    assert task_passed(control['ok'], metrics, 'body') is control['expected_task_pass']


def test_projection_cannot_turn_inline_text_into_a_literal_reference():
    from lexbench_webfetch.reference_quality import visible_mixed_html_text
    marker = '\ue010<span></span>\ue010'
    raw = marker + '0' + marker
    assert visible_mixed_html_text(raw) == '\ue010\ue0100\ue010\ue010'
