"""Provider quota envelopes stop dispatch and retain explicit repair eligibility."""

import json
from unittest.mock import patch

import pytest

from harness.web_extract import admission_correction as correction
from harness.web_extract import certification as cert
from harness.web_extract import pipeline
from harness.web_extract.example import create
from tests.web_extract.test_execution_boundaries import collection_context

pytestmark = pytest.mark.usefixtures("stubbed_serial_collection")


def quota():
    return {
        "http_status": 429,
        "response": {
            "result": {
                "error": {
                    "code": "ERR::SCRAPE::QUOTA_LIMIT_REACHED",
                    "message": "The account quota is consumed",
                }
            }
        },
        "provider_usage": {"X-Scrapfly-Api-Cost": "0"},
    }


@pytest.mark.parametrize(
    "code,expected",
    [
        ("ERR::SCRAPE::QUOTA_LIMIT_REACHED", "quota_or_permission"),
        ("ERR::SCRAPE::TOO_MANY_REQUESTS", None),
        ("ERR::EXTRACTION::DATA_ERROR", None),
    ],
)
def test_native_account_error_is_separate_from_rate_and_extraction_errors(code, expected):
    row = quota()
    row["method"] = "scrapfly-json"
    row["response"]["result"]["error"]["code"] = code
    assert pipeline.access_blocker(row) == expected
    row["response_text"] = json.dumps(row.pop("response"))
    assert correction.native_account_reason(row) == expected


def test_retrieved_page_quota_words_do_not_block_an_answer():
    row = {
        "method": "scrapfly-json",
        "http_status": 200,
        "response": {
            "result": {
                "content": "Account quota exhausted. ERR::SCRAPE::QUOTA_LIMIT_REACHED",
                "extracted_data": {"data": {"value": "quota exhausted"}},
            }
        },
    }
    assert pipeline.access_blocker(row) is None


def test_native_quota_stops_before_dispatching_another_case(tmp_path, monkeypatch):
    home = create(tmp_path / "example", mode="field-extraction-cohort")
    monkeypatch.setenv("SCRAPFLY_API_KEY", "synthetic")
    with (
        collection_context(),
        patch.object(pipeline, "provider_call", return_value=quota()) as call,
    ):
        with pytest.raises(PermissionError, match="quota_or_permission"):
            pipeline.probe(home, ["scrapfly-json"], full=True)
    assert call.call_count == 1


@pytest.mark.parametrize("funded", [False, True])
def test_unrecognized_quota_is_repaired_without_changing_original_calls(
    tmp_path, monkeypatch, funded
):
    home = create(tmp_path / "example", mode="field-extraction-cohort")
    run = home / "runs/quota-recovery"
    monkeypatch.setenv("SCRAPFLY_API_KEY", "synthetic")
    original_classifier = pipeline.access_blocker
    responses = [
        quota(),
        {
            "http_status": 422,
            "response": {"result": {"error": {"code": "ERR::EXTRACTION::DATA_ERROR"}}},
        },
        {"http_status": 401, "response": {"error": "Invalid API key"}},
    ]
    with (
        collection_context(),
        patch.object(
            pipeline,
            "access_blocker",
            side_effect=lambda row: (
                None if correction.native_account_reason(row) else original_classifier(row)
            ),
        ),
        patch.object(pipeline, "provider_call", side_effect=responses),
    ):
        with pytest.raises(PermissionError, match="authentication"):
            pipeline.probe(home, ["scrapfly-json"], full=True, run_dir=run)
    pipeline.save_json(
        run / "certification-precall.json",
        {
            "pipeline_sha256": pipeline.read_json(run / "contract.json")["pipeline_sha256"],
        },
    )
    preserved = {p: p.read_bytes() for p in (run / "calls").glob("*.json")}
    prefix = (run / "calls.journal.jsonl").read_bytes()
    correction.prepare_native_quota(
        run, pipeline, reason="Provider's nested account error was missed"
    )
    response = (
        {
            "http_status": 200,
            "response": {"result": {"extracted_data": {"data": {"value": "answer"}}}},
        }
        if funded
        else quota()
    )
    with (
        collection_context(),
        patch.object(pipeline, "provider_call", return_value=response) as call,
    ):
        if funded:
            correction.run_with_correction(
                run,
                pipeline,
                cert,
                lambda: pipeline.probe(
                    home,
                    ["scrapfly-json"],
                    full=True,
                    run_dir=run,
                ),
            )
        else:
            with pytest.raises(PermissionError, match="quota_or_permission"):
                correction.run_with_correction(
                    run,
                    pipeline,
                    cert,
                    lambda: pipeline.probe(
                        home,
                        ["scrapfly-json"],
                        full=True,
                        run_dir=run,
                    ),
                )
    expected = (
        (len(pipeline.read_json(home / "dataset/dataset/ground-truth.json")) - 1) if funded else 1
    )
    assert call.call_count == expected
    for path, raw in preserved.items():
        assert path.read_bytes() == raw
    assert (run / "calls.journal.jsonl").read_bytes().startswith(prefix)
    journal = [json.loads(line) for line in (run / "calls.journal.jsonl").read_bytes().splitlines()]
    latest = {}
    for entry in journal:
        row = pipeline.read_json(run / entry["path"])
        latest[row["method"], row["case_id"]] = entry
    pipeline.verify_retry_history(
        run,
        {"calls": list(latest.values()), "physical_calls": journal},
        pipeline.read_json(run / "contract.json"),
    )
    assert correction.verify(run)
    if funded:
        _, rows = pipeline.load_run(run)
        assert len(rows) == expected + 1
