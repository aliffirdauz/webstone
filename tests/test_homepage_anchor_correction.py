from harness.web_fetch.reference_lifecycle import homepage_prompt_anchor_correction
import copy


def test_homepage_anchor_reference_correction_preserves_reader_constraints():
    suffix = "不点击子页面、翻页、登录或执行其他 Browser Use 操作。"
    old = {
        "source_benchmark": {"mode": "ranked_domain_homepage"},
        "task_prompt": "保留 Current；Retired。" + suffix,
        "reference_answer": "保留 Current；Retired。" + suffix,
        "acceptance_contract": {
            "version": 1,
            "schema": "body_text",
            "minimum_records": 0,
            "stable_text_anchors": [
                {"id": "current", "alternatives": ["Current"]},
                {"id": "retired", "alternatives": ["Retired"]},
            ],
        },
    }
    current = copy.deepcopy(old)
    current["task_prompt"] = current["reference_answer"] = "保留 Current。" + suffix
    current["acceptance_contract"]["stable_text_anchors"] = [
        {"id": "current", "alternatives": ["Current"]},
    ]
    assert homepage_prompt_anchor_correction(old, current)

    current["task_prompt"] = current["reference_answer"] = (
        "保留 Current。不点击子页面、翻页后再登录。"
    )
    assert not homepage_prompt_anchor_correction(old, current)
