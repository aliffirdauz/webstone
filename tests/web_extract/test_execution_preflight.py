"""The public workflow checks a bounded sample before expensive full collection."""

from unittest.mock import patch

import pytest

from harness.web_extract.certification import create_plan, execution_preflight, run
from harness.web_extract.example import create
from harness.web_extract.pipeline import load_run, read_json
from tests.web_extract.snapshot_inputs import bind_inputs, serve_input
from tests.web_extract.test_execution_boundaries import accepted, collection_context, make_live

pytestmark = pytest.mark.usefixtures("stubbed_serial_collection")


def test_live_run_is_a_resumable_measurement_without_source_fetches(tmp_path):
    home = create(tmp_path / "example")
    make_live(home)
    plan, target = tmp_path / "plan.json", tmp_path / "run"
    with patch("harness.web_extract.certification.validate_dataset"):
        create_plan(home, ["firecrawl-json"], plan)

    def score(home, run_dir):
        value = {"scores": {"firecrawl-json": {}}}
        from harness.web_extract.pipeline import save_json
        save_json(run_dir / "scores.json", value)
        return value

    with (
        collection_context(),
        patch("harness.web_extract.certification.validate_dataset"),
        patch("harness.web_extract.pipeline.provider_call", side_effect=accepted) as calls,
        patch("harness.web_extract.certification.score_run", side_effect=score),
        patch("harness.web_extract.queries.qualify_live") as query_audit,
        patch("harness.web_extract.records.qualify_live") as record_audit,
        patch("harness.http_client.request") as source_request,
        patch.dict("os.environ", {"FIRECRAWL_API_KEY": "synthetic"}),
    ):
        run(home, plan, "firecrawl-json", target)
        assert calls.call_count == 3
        run(home, plan, "firecrawl-json", target)
        assert calls.call_count == 3
    query_audit.assert_not_called()
    record_audit.assert_not_called()
    source_request.assert_not_called()
    assert not (target / "certificate.json").exists()
    measurement = read_json(target / "measurement.json")
    assert measurement["schema"] == "web-extract-live-measurement/1"
    assert measurement["certified"] is False
    assert measurement["reference_validation"] == "frozen_dataset_only"


@pytest.mark.parametrize("limit", [1, 2])
def test_self_hosted_plan_shares_and_respects_the_frozen_service_limit(tmp_path, limit):
    from tests.web_extract.test_self_hosted import OPTIONS, RUNTIME

    home = create(tmp_path / "example")
    methods = ["crawl4ai-json", "stagehand-local-json"]
    options = {m: {**OPTIONS, "runtime_identity": {
        **RUNTIME, "engine": "crawl4ai" if m == methods[0] else "stagehand",
        "service_worker_capacity": limit}} for m in methods}
    with (patch("harness.web_extract.certification.validate_dataset"),
          patch("harness.web_extract.snapshots.validate_dataset")):
        snapshot = bind_inputs(home, tmp_path / "snapshots.json")
        value = create_plan(home, methods, tmp_path / "plan.json", snapshots=snapshot,
                            native_options=options, concurrency=4, execution_purpose="quality")
    policies = [value["participants"][m]["execution_policy"] for m in methods]
    assert all(p["max_in_flight"] == limit for p in policies)
    assert policies[0]["resources"] == policies[1]["resources"]
    assert list(policies[0]["resources"].values())[0]["capacity"] == limit


def test_preflight_is_separate_and_full_collection_requires_its_bound_assessment(tmp_path):
    home = create(tmp_path / "example")
    candidate, final = tmp_path / "candidate.json", tmp_path / "final.json"
    assessment = tmp_path / "execution-assessment.json"
    diagnostic, measured = tmp_path / "sample", tmp_path / "measured"
    with (
        patch("harness.web_extract.certification.validate_dataset"),
        patch("harness.web_extract.snapshots.validate_dataset"),
    ):
        snapshot = bind_inputs(home, tmp_path / "snapshots.json")
        create_plan(
            home,
            ["cloudflare-json"],
            candidate,
            snapshots=snapshot,
            require_execution_assessment=True,
        )
    with (
        collection_context(),
        patch("harness.web_extract.certification.validate_dataset"),
        patch("harness.web_extract.pipeline.qualify_fixture", side_effect=serve_input),
        patch("harness.web_extract.pipeline.provider_call", side_effect=accepted) as call,
    ):
        with pytest.raises(ValueError, match="execution preflight"):
            run(home, candidate, "cloudflare-json", measured)
        call.assert_not_called()
        result = execution_preflight(
            home,
            candidate,
            "cloudflare-json",
            diagnostic,
            assessment,
            sample_size=2,
            wall_time_budget_seconds=600,
        )
        assert result["diagnostic"] is True and call.call_count == 2
        assert not (diagnostic / "certificate.json").exists()
        contract, rows = load_run(diagnostic)
        assert contract["kind"] == "execution_preflight" and len(rows) == 2
        assert set(contract["case_ids"]) == set(sorted(
            read_json(home / "dataset/dataset/ground-truth.json")
        )[-2:])
        original_receipt = (diagnostic / "execution-preflight.json").read_bytes()
        execution_preflight(
            home,
            candidate,
            "cloudflare-json",
            diagnostic,
            assessment,
            sample_size=2,
            wall_time_budget_seconds=600,
        )
        assert call.call_count == 2
        assert (diagnostic / "execution-preflight.json").read_bytes() == original_receipt
        create_plan(
            home,
            ["cloudflare-json"],
            final,
            snapshots=snapshot,
            require_execution_assessment=True,
            execution_assessments=[assessment],
        )
        run(home, final, "cloudflare-json", measured)
        assert call.call_count == 5
        certificate = read_json(measured / "certificate.json")
        assert certificate["case_count"] == 3
        assert certificate["preflight_response_matches"] == []
        from harness.web_extract.pipeline import save_json

        save_json(measured / "certificate.json",
                  {**certificate, "preflight_response_matches": [rows[0]["case_id"]]})
        with pytest.raises(ValueError, match="Preflight response matches"):
            run(home, final, "cloudflare-json", measured)
        save_json(measured / "certificate.json", certificate)
        (diagnostic / "execution-preflight.json").write_text(
            "changed readiness evidence", encoding="utf-8"
        )
        with pytest.raises(ValueError, match="evidence changed"):
            run(home, final, "cloudflare-json", measured)
        assert call.call_count == 5


def test_preflight_rejects_bad_sample_size_before_dispatch(tmp_path):
    with patch("harness.web_extract.pipeline.provider_call") as call:
        with pytest.raises(ValueError, match="sample_size"):
            execution_preflight(
                tmp_path,
                tmp_path / "profile.json",
                "cloudflare-json",
                tmp_path / "sample",
                tmp_path / "assessment.json",
                sample_size=True,
            )
        call.assert_not_called()


def test_preflight_resume_retains_time_spent_before_interruption(tmp_path):
    home = create(tmp_path / "example")
    candidate = tmp_path / "candidate.json"
    diagnostic, assessment = tmp_path / "sample", tmp_path / "assessment.json"
    with (
        patch("harness.web_extract.certification.validate_dataset"),
        patch("harness.web_extract.snapshots.validate_dataset"),
    ):
        snapshot = bind_inputs(home, tmp_path / "snapshots.json")
        create_plan(home, ["cloudflare-json"], candidate, snapshots=snapshot)
    with (
        collection_context(),
        patch("harness.web_extract.certification.validate_dataset"),
        patch("harness.web_extract.certification.time.time", return_value=100),
        patch("harness.web_extract.certification.probe", side_effect=KeyboardInterrupt),
        pytest.raises(KeyboardInterrupt),
    ):
        execution_preflight(
            home, candidate, "cloudflare-json", diagnostic, assessment, sample_size=2
        )
    with (
        collection_context(),
        patch("harness.web_extract.certification.validate_dataset"),
        patch("harness.web_extract.certification.time.time", return_value=200),
        patch("harness.web_extract.pipeline.qualify_fixture", side_effect=serve_input),
        patch("harness.web_extract.pipeline.provider_call", side_effect=accepted),
    ):
        execution_preflight(
            home, candidate, "cloudflare-json", diagnostic, assessment, sample_size=2
        )
    assert read_json(diagnostic / "execution-preflight.json")["wall_seconds"] >= 100


@pytest.mark.parametrize("changed", ["pipeline.py", "benchmark_execution.py"])
def test_preflight_cannot_authorize_a_changed_collector_but_frozen_evidence_stays_readable(
    tmp_path, monkeypatch, changed
):
    from pathlib import Path

    from harness.web_extract import certification

    home = create(tmp_path / "example")
    candidate, final = tmp_path / "candidate.json", tmp_path / "final.json"
    assessment, diagnostic = tmp_path / "assessment.json", tmp_path / "sample"
    with (
        collection_context(),
        patch.object(certification, "validate_dataset"),
        patch("harness.web_extract.pipeline.qualify_fixture", side_effect=serve_input),
        patch("harness.web_extract.pipeline.provider_call", side_effect=accepted) as call,
    ):
        snapshot = bind_inputs(home, tmp_path / "snapshots.json")
        create_plan(home, ["cloudflare-json"], candidate, snapshots=snapshot)
        execution_preflight(
            home, candidate, "cloudflare-json", diagnostic, assessment, sample_size=2
        )
        create_plan(
            home,
            ["cloudflare-json"],
            final,
            snapshots=snapshot,
            require_execution_assessment=True,
            execution_assessments=[assessment],
        )
        contract, _ = load_run(diagnostic)
        owner = Path(certification.__file__)
        replacement = tmp_path / "replacement/web_extract"
        replacement.mkdir(parents=True)
        for name, source, destination in (
            ("pipeline.py", owner.with_name("pipeline.py"), replacement / "pipeline.py"),
            (
                "benchmark_execution.py",
                owner.parents[1] / "benchmark_execution.py",
                replacement.parent / "benchmark_execution.py",
            ),
        ):
            destination.write_bytes(
                b"changed implementation" if name == changed else source.read_bytes()
            )
        monkeypatch.setattr(certification, "__file__", str(replacement / "certification.py"))
        with pytest.raises(ValueError, match="implementation"):
            run(home, final, "cloudflare-json", tmp_path / "measured")
        assert call.call_count == 2
        certification.verify_execution_assessment(
            read_json(final), "cloudflare-json", execution_sources=contract
        )


def test_preflight_covers_distinct_media_and_rejects_incompatible_fetch(tmp_path):
    from harness.web_extract.pipeline import save_json

    home = create(tmp_path / "example")
    make_live(home)
    candidate = tmp_path / "plan.json"
    with patch("harness.web_extract.certification.validate_dataset"):
        create_plan(home, ["firecrawl-json"], candidate)
    source = home / "dataset/dataset/ground-truth.json"
    truth = read_json(source)
    document = sorted(truth)[-1]
    truth[document]["source_media_type"] = "application/pdf"
    save_json(source, truth)
    sample = tmp_path / "sample"
    sample.mkdir()
    assessment = tmp_path / "assessment.json"
    args = (home, candidate, "firecrawl-json", sample, assessment)
    with patch("harness.web_extract.certification.run") as run:
        with pytest.raises(ValueError, match="media type"):
            execution_preflight(*args, sample_size=1)
        run.assert_not_called()
        save_json(sample / "manifest.json", {})
        def collect_sample(*args, sample_case_ids):
            save_json(sample / "certification-precall.json", {
                "started_at_unix": 0, "sample_case_ids": sample_case_ids
            })

        run.side_effect = collect_sample
        failure = {"response": {"error": {"type": "fetch_provider_config"}}}
        with patch("harness.web_extract.certification.load_run", return_value=({}, [{}, failure])):
            with pytest.raises(ValueError, match="rejected the fetch configuration"):
                execution_preflight(*args, sample_size=2)
        assert document in run.call_args.kwargs["sample_case_ids"]
        assert not assessment.exists()


def test_preflight_matches_require_complete_response_and_same_request():
    import json

    from harness.web_extract.certification import preflight_response_matches

    raw = {"request_id": "req-1", "result": {"value": "answer"}}
    row = {"method": "service", "case_id": "q", "http_status": 200, "input_sha256": "digest",
           "request": {"prompt": "question"}, "response": raw, "response_text": json.dumps(raw)}
    assert preflight_response_matches([row], [{**row, "elapsed_seconds": 0.5}]) == ["q"]
    for delta in (
        {"case_id": "other"}, {"method": "other"}, {"http_status": 502},
        {"response_text": None}, {"response_text": " " + row["response_text"]},
        {"request": {"prompt": "changed"}}, {"input_sha256": "other"},
        {"response": {**raw, "request_id": "req-2"}},
    ):
        assert not preflight_response_matches([row], [{**row, **delta}])
    for payload in ({"value": "answer"}, {}, None):
        anonymous = {**row, "response": payload, "response_text": json.dumps(payload)}
        assert not preflight_response_matches([anonymous], [anonymous])
