"""Post-score native views omit source bytes while retaining every answer field."""

import json
from copy import deepcopy

import pytest

from harness.record_io import json_dumps
from harness.reporting.publication_privacy import project_native_response_payload
from harness.web_extract import pipeline, queries, query_details

ANSWER = ["result", "extracted_data", "data"]
OMIT = [["result", "content"]]


def native(fields):
    return {
        "result": {
            "content": "<html>Unredistributed source</html>",
            "extracted_data": {"data": fields},
            "status_code": 200,
        }
    }


@pytest.mark.parametrize(
    "fields",
    [
        {"value": "answer", "extra": [False, None, 0]},
        {"value": ["answer"], "invalid_scalar": "preserved"},
        None,
    ],
)
def test_source_payload_view_preserves_complete_native_answer(fields):
    original = json.dumps(native(fields)).encode()
    public, receipt = project_native_response_payload(original, answer_path=ANSWER, omit_paths=OMIT)
    decoded = json.loads(public)
    assert decoded["result"]["extracted_data"]["data"] == fields
    assert "content" not in decoded["result"]
    assert decoded["result"]["status_code"] == 200
    assert receipt["original_sha256"] == pipeline.digest(original)
    assert receipt["published_sha256"] == pipeline.digest(public)
    assert receipt["omitted_source_paths"] == OMIT
    assert receipt["original_retained_privately"] is True
    for payload in [json.loads(original), decoded]:
        assert pipeline.normalize("scrapfly-json", payload, preserve_native_types=True) == (
            fields if isinstance(fields, dict) else None
        )


@pytest.mark.parametrize(
    "omitted",
    [
        [["result"]],
        [["result", "extracted_data"]],
        [ANSWER],
        [ANSWER + ["extra"]],
    ],
)
def test_answer_fields_cannot_be_omitted(omitted):
    with pytest.raises(ValueError, match="overlap"):
        project_native_response_payload(
            json.dumps(native({"extra": 1})).encode(),
            answer_path=ANSWER,
            omit_paths=omitted,
        )


def test_duplicate_key_response_is_never_repaired_by_publication():
    with pytest.raises(ValueError, match="duplicate"):
        project_native_response_payload(
            b'{"result":{"content":"x","extracted_data":{"data":{"x":1,"x":2}}}}',
            answer_path=ANSWER,
            omit_paths=OMIT,
        )


def test_absent_source_payload_retains_exact_original_bytes():
    raw = b'{ "error": {"message": "Extraction failed"} }'
    public, receipt = project_native_response_payload(raw, answer_path=ANSWER, omit_paths=OMIT)
    assert public == raw and receipt is None


def test_publication_keeps_precise_native_json_numbers():
    raw = b'{"result":{"content":"x","extracted_data":{"data":{"x":0.1234567890123456789}}}}'
    public, receipt = project_native_response_payload(raw, answer_path=ANSWER, omit_paths=OMIT)
    assert b"0.1234567890123456789" in public
    assert receipt["answer_sha256"]


def test_detail_view_uses_bound_source_projection_without_changing_answer(tmp_path):
    fields = {"value": "answer", "extra": [False, 0, None]}
    payload = native(fields)
    row = {
        "method": "scrapfly-json",
        "case_id": "one",
        "input_sha256": "a" * 64,
        "normalized_fields": fields,
        "response_text": json.dumps(payload),
        "request": {"source_url": "https://source.test", "schema": {}},
    }
    original = deepcopy(row)
    path = tmp_path / "call.json"
    path.write_text(json_dumps(row), encoding="utf-8")
    spec = {
        "method": "scrapfly-json",
        "answer_projection": "native",
        "calls": {"one": {"path": str(path), "sha256": pipeline.digest(path.read_bytes())}},
        "request_hashes": {"one": "a" * 64},
        "native_response_publication": {"answer_path": ANSWER, "omit_paths": OMIT},
    }
    view = query_details._call_evidence(
        "one", spec, {"url": "https://source.test", "schema": {}}, {}, {}
    )
    assert view["actual"] == fields and view["stored_projection"] == fields
    assert "content" not in json.loads(view["raw_response"])["result"]
    assert view["native_response_publication"]["answer_sha256"]
    assert json.loads(path.read_text(encoding="utf-8")) == original
    assert queries.scored_prediction(row, {}) == fields
