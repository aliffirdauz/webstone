"""Synthetic controls for the explicitly bound frozen-admission overlay."""

import inspect
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from harness.web_extract import admission_correction as correction
from harness.web_extract import certification as cert
from harness.web_extract import pipeline
from harness.web_extract.example import create
from tests.web_extract.test_execution_boundaries import collection_context

pytestmark = pytest.mark.usefixtures("stubbed_serial_collection")


@pytest.fixture
def frozen_classifier(tmp_path, monkeypatch):
    owner = Path(pipeline.__file__)
    original_source = inspect.getsource(pipeline.access_blocker)
    old_source = original_source.replace(r"(?<![a-z])quotas?(?![a-z])|", "quota|")
    old_source = old_source.replace('r"quota|"\n        r"(?:', 'r"quota|(?:')
    full_source = owner.read_text(encoding="utf-8").replace(original_source, old_source)
    fake = tmp_path / "frozen/harness/web_extract/pipeline.py"
    fake.parent.mkdir(parents=True)
    fake.write_text(full_source, encoding="utf-8")
    (fake.parents[1] / "benchmark_execution.py").write_bytes(
        (owner.parents[1] / "benchmark_execution.py").read_bytes()
    )
    monkeypatch.setattr(pipeline, "__file__", str(fake))
    namespace = dict(vars(pipeline))
    exec(compile(old_source, "<synthetic-frozen-classifier>", "exec"), namespace)
    return namespace["access_blocker"], old_source


def test_correction_retains_failure_skips_retry_and_preserves_real_quota_stop(
    tmp_path, frozen_classifier
):
    home = create(tmp_path / "example")
    run = home / "runs/corrected"
    frozen_classifier, old_source = frozen_classifier
    failure = {
        "http_status": 200,
        "response": {
            "success": False,
            "error": "expected string received null; surrounding quotation marks",
        },
    }
    quota = {"http_status": 429, "response": {"error": "insufficient_quota"}}
    success = {"http_status": 200, "response": {"result": {"sku": "value"}}}
    with (
        collection_context(),
        patch.object(pipeline, "access_blocker", frozen_classifier),
        patch.object(pipeline, "provider_call", return_value=failure),
    ):
        with pytest.raises(PermissionError, match="quota_or_permission"):
            pipeline.probe(home, ["cloudflare-json"], full=True, run_dir=run)
    pipeline.save_json(
        run / "certification-precall.json",
        {"pipeline_sha256": pipeline.read_json(run / "contract.json")["pipeline_sha256"]},
    )
    before = {
        name: (run / name).read_bytes()
        for name in ("contract.json", "certification-precall.json", "calls.journal.jsonl")
    }
    call_path = next((run / "calls").glob("*.json"))
    call_bytes = call_path.read_bytes()
    with (
        patch.object(pipeline, "access_blocker", frozen_classifier),
        patch.object(correction.inspect, "getsource", return_value=old_source),
    ):
        correction.prepare(run, pipeline, reason="Bare quota matched quotation in native error")
        with (
            collection_context(),
            patch.object(pipeline, "provider_call", return_value=quota) as call,
        ):
            with pytest.raises(PermissionError, match="quota_or_permission"):
                correction.run_with_correction(
                    run,
                    pipeline,
                    cert,
                    lambda: pipeline.probe(home, ["cloudflare-json"], full=True, run_dir=run),
                )
            assert call.call_count == 1
        with (
            collection_context(),
            patch.object(pipeline, "provider_call", return_value=success) as call,
        ):

            def resume():
                result = pipeline.probe(home, ["cloudflare-json"], full=True, run_dir=run)
                cert.save_json(run / "measurement.json", {"synthetic": True})
                return result

            correction.run_with_correction(run, pipeline, cert, resume)
            assert call.call_count == 2
    assert pipeline.read_json(run / "contract.json") == json.loads(before["contract.json"])
    assert pipeline.read_json(call_path)["physical_attempt"] == 1
    assert pipeline.read_json(call_path)["normalized_fields"] is None
    assert pipeline.read_json(call_path)["elapsed_seconds"] >= 0
    assert call_path.read_bytes() == call_bytes
    for name in ("contract.json", "certification-precall.json"):
        assert (run / name).read_bytes() == before[name]
    assert (run / "calls.journal.jsonl").read_bytes().startswith(before["calls.journal.jsonl"])
    manifest = pipeline.read_json(run / "manifest.json")
    assert len(manifest["calls"]) == 3
    assert len(manifest["physical_calls"]) == 4
    assert correction.verify(run) == manifest["admission_correction"]
    assert (
        pipeline.read_json(run / "measurement.json")["admission_correction"]
        == manifest["admission_correction"]
    )
    assert pipeline.load_run(run)[1][0]["response"] == failure["response"]
    completion = pipeline.read_json(run / "measurement.json")
    completion.pop("admission_correction")
    with pytest.raises(ValueError, match="Unbound"):
        correction.verify(run, completion=completion)
    source = run / correction.SOURCE
    source_bytes = source.read_bytes()
    source.write_bytes(source_bytes + b"\n")
    with pytest.raises(ValueError, match="evidence changed"):
        correction.verify(run)
    source.write_bytes(source_bytes)
    raw = (run / correction.RECEIPT).read_bytes()
    (run / correction.RECEIPT).write_bytes(raw + b" ")
    with pytest.raises(ValueError, match="Unbound"):
        correction.verify(run)
    (run / correction.RECEIPT).write_bytes(raw)
    manifest.pop("admission_correction")
    with pytest.raises(ValueError, match="Unbound"):
        correction.verify(run, manifest=manifest)

    # Rebind every reference to a genuine denial, keeping receipts consistent.
    receipt = pipeline.read_json(run / correction.RECEIPT)
    initial = receipt["call"]
    denied = pipeline.read_json(call_path)
    denied["response"]["error"] = "Quota exceeded"
    pipeline.save_json(call_path, denied)
    replacement = correction.binding(run, initial["path"])
    receipt["call"] = replacement
    blocked = pipeline.read_json(run / receipt["blocked"]["path"])
    blocked["call"] = replacement
    pipeline.save_json(run / receipt["blocked"]["path"], blocked)
    receipt["blocked"] = correction.binding(run, receipt["blocked"]["path"])
    pipeline.save_json(run / correction.RECEIPT, receipt)
    for field in ("calls", "physical_calls"):
        manifest[field] = [replacement if item == initial else item for item in manifest[field]]
    journal = run / "calls.journal.jsonl"
    journal.write_bytes(
        journal.read_bytes().replace(initial["sha256"].encode(), replacement["sha256"].encode())
    )
    manifest["admission_correction"] = correction.binding(run, correction.RECEIPT)
    pipeline.save_json(run / "manifest.json", manifest)
    completion.update(
        admission_correction=manifest["admission_correction"],
        manifest_sha256=correction.binding(run, "manifest.json")["sha256"],
    )
    pipeline.save_json(run / "measurement.json", completion)
    for loader in (correction.verify, pipeline.load_run):
        with pytest.raises(ValueError, match="quota-token false positive"):
            loader(run)


@pytest.mark.parametrize(
    "status,error",
    [(200, "Quota exceeded"), (402, "Payment required"), (429, "insufficient_quota")],
)
def test_correction_cannot_waive_a_real_account_denial(tmp_path, frozen_classifier, status, error):
    frozen, old_source = frozen_classifier
    home = create(tmp_path / "account-denied")
    run = home / "runs/denied"
    with (
        collection_context(),
        patch.object(pipeline, "access_blocker", frozen),
        patch.object(
            pipeline,
            "provider_call",
            return_value={"http_status": status, "response": {"success": False, "error": error}},
        ),
    ):
        with pytest.raises(PermissionError):
            pipeline.probe(home, ["cloudflare-json"], full=True, run_dir=run)
    pipeline.save_json(
        run / "certification-precall.json",
        {"pipeline_sha256": pipeline.read_json(run / "contract.json")["pipeline_sha256"]},
    )
    with (
        patch.object(pipeline, "access_blocker", frozen),
        patch.object(correction.inspect, "getsource", return_value=old_source),
    ):
        with pytest.raises(ValueError, match="not a verified"):
            correction.prepare(run, pipeline, reason="Synthetic negative control")
    assert not (run / correction.RECEIPT).exists()
