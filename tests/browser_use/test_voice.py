import pytest

from harness.browser_use.voice import compare_inputs

SAVED = {"draft": "hello", "events": ["save"]}
EMPTY = {"draft": "", "events": []}
PLAN = {"write": SAVED, "noise": None}


def observation(case, mode, state, started=True):
    return dict(case=case, mode=mode, state=state, started=started, method="agent")


def sample():
    return [
        observation("write", "text", SAVED),
        observation("write", "voice", EMPTY, False),
        observation("noise", "voice", EMPTY, False),
    ]


def test_ignored_request_stays_in_denominator_and_noise_is_separate():
    result = compare_inputs(EMPTY, PLAN, reversed(sample()))
    assert result["text_only"] == ["write"]
    assert result["false_starts"] == []
    assert result["ignored_requests"] == ["write"]
    assert result["requests"] == 1
    assert result["controls"] == 1


def test_transient_side_effects_and_unwanted_starts_survive_final_state_recovery():
    rows = sample()
    rows[0]["state"] = {"draft": "hello", "events": ["send", "undo", "save"]}
    rows[1] = observation("write", "voice", SAVED)
    rows[2]["started"] = True
    result = compare_inputs(EMPTY, PLAN, rows)
    assert result["voice_only"] == ["write"]
    assert result["false_starts"] == ["noise"]


@pytest.mark.parametrize(
    "change",
    [
        {"case": "unknown"},
        {"mode": "speech"},
        {"method": "other"},
        {"started": 1},
        {"state": {}},
        {"state": {"draft": ""}},
        {"state": SAVED},
    ],
)
def test_reject_inconsistent_ignored_observation(change):
    rows = sample()
    rows[1].update(change)
    with pytest.raises(ValueError):
        compare_inputs(EMPTY, PLAN, rows)


def test_require_complete_unique_pairs_even_if_both_arms_are_absent():
    for rows in (sample()[1:], sample()[2:], sample() * 2, sample()[:-1]):
        with pytest.raises(ValueError):
            compare_inputs(EMPTY, PLAN, rows)


def test_pairing_uses_case_identity_and_preserves_event_order():
    plan = {"a": SAVED, "b": {"draft": "", "events": ["open", "save"]}}
    wrong_order = {"draft": "", "events": ["save", "open"]}
    rows = [
        observation("a", "text", SAVED),
        observation("b", "voice", wrong_order),
        observation("a", "voice", SAVED),
        observation("b", "text", EMPTY),
    ]
    result = compare_inputs(EMPTY, plan, rows)
    assert result["both"] == ["a"]
    assert result["neither"] == ["b"]
    assert result["controls"] == 0


def test_reject_control_in_text_arm_and_unobservable_request():
    with pytest.raises(ValueError):
        compare_inputs(EMPTY, PLAN, [*sample(), observation("noise", "text", EMPTY)])
    with pytest.raises(ValueError):
        compare_inputs(EMPTY, {"write": EMPTY, "noise": None}, sample())
