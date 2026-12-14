"""Collector-size corrections preserve valid and invalid native outcomes alike."""

import importlib.util
import inspect
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from harness.web_extract import admission, certification, pipeline
from harness.web_extract.example import create
from tests.web_extract.test_execution_boundaries import collection_context

pytestmark = pytest.mark.usefixtures("stubbed_serial_collection")


@pytest.fixture
def frozen_pipeline(tmp_path, monkeypatch):
    source = inspect.getsource(pipeline).replace(
        "        raw = response.raw.read(decode_content=True)", admission.RESPONSE_GUARD
    )
    original_path = Path(pipeline.__file__)
    path = tmp_path / "harness/web_extract/pipeline.py"
    path.parent.mkdir(parents=True)
    for sibling in original_path.parent.glob("*.py"):
        (path.parent / sibling.name).write_bytes(sibling.read_bytes())
    (path.parents[1] / "benchmark_execution.py").write_bytes(
        (original_path.parents[1] / "benchmark_execution.py").read_bytes()
    )
    path.write_text(source, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("synthetic_frozen_pipeline", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    monkeypatch.setattr(pipeline, "__file__", str(path))
    monkeypatch.setattr(pipeline, "_raw_html_call", module._raw_html_call)
    return module


def test_large_native_response_is_kept_complete_without_changing_request(frozen_pipeline):
    raw = (
        b'{"result":{"content":"'
        + b"x" * 10_000_001
        + b'","extracted_data":{"data":{"value":"answer","extra":7}}}}'
    )
    response = Mock(status_code=200, headers={})
    response.raw.read.return_value = raw
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=None)
    session = Mock()
    session.get.return_value = response
    frozen_pipeline._RAW_SESSIONS["scrapfly-json"] = session
    call = admission.uncapped_raw_call(frozen_pipeline)[0]
    result = call(
        SimpleNamespace(name="scrapfly-json", input="url"),
        "https://api.example.test/scrape",
        {"key": "synthetic"},
        "",
        "https://example.test/page",
        "https://example.test/page",
        timeout=120,
        native_options={"render_js": True, "cache": False},
    )
    assert result["response_text"].encode() == raw
    assert result["response"]["result"]["extracted_data"]["data"] == {"value": "answer", "extra": 7}
    assert session.get.call_count == 1
    assert session.get.call_args.kwargs == {
        "timeout": 120,
        "stream": True,
        "allow_redirects": False,
    }
    response.raw.read.assert_called_once_with(decode_content=True)


@pytest.mark.parametrize("replacement_ok", [False, True])
@pytest.mark.parametrize("quota_first", [False, True])
@pytest.mark.parametrize("completion_name", ["measurement.json", "certificate.json"])
def test_resume_only_collector_failures_once_and_preserve_predecessor(
    tmp_path, monkeypatch, frozen_pipeline, replacement_ok, quota_first, completion_name
):
    home = create(tmp_path / "example", mode="field-extraction-cohort")
    run = home / "runs/response-limit"
    monkeypatch.setenv("SCRAPFLY_API_KEY", "synthetic")
    valid = {
        "http_status": 200,
        "response": {"result": {"extracted_data": {"data": {"value": "answer"}}}},
    }
    invalid = {
        "http_status": 422,
        "response": {"result": {"error": {"code": "ERR::EXTRACTION::DATA_ERROR"}}},
    }

    def initial(*args, **kwargs):
        initial.count += 1
        if initial.count == 1:
            raise ValueError("Provider response exceeded limit")
        if quota_first:
            if initial.count == 2:
                return {
                    "http_status": 429,
                    "response": {"result": {"error": {"code": "ERR::SCRAPE::QUOTA_LIMIT_REACHED"}}},
                    "provider_usage": {"X-Scrapfly-Api-Cost": "0"},
                }
            return invalid
        return invalid if initial.count == 2 else valid

    initial.count = 0
    original_save = pipeline.save_json
    original_classifier = pipeline.access_blocker

    def interrupted_save(path, value, *args, **kwargs):
        if quota_first and path == run / "manifest.json":
            raise RuntimeError("Synthetic interruption before completion")
        return original_save(path, value, *args, **kwargs)

    with (
        collection_context(),
        patch.object(pipeline, "provider_call", side_effect=initial),
        patch.object(pipeline, "save_json", side_effect=interrupted_save),
        patch.object(
            pipeline,
            "access_blocker",
            side_effect=lambda row: (
                None if admission.native_account_reason(row) else original_classifier(row)
            ),
        ),
    ):
        if quota_first:
            with pytest.raises(RuntimeError, match="Synthetic interruption"):
                pipeline.probe(home, ["scrapfly-json"], full=True, run_dir=run)
        else:
            pipeline.probe(home, ["scrapfly-json"], full=True, run_dir=run)
    pipeline.save_json(
        run / "certification-precall.json",
        {"pipeline_sha256": pipeline.digest(Path(pipeline.__file__).read_bytes())},
    )
    if quota_first:
        admission.prepare_native_quota(run, pipeline, reason="Synthetic missed quota refusal")
        with collection_context(), patch.object(pipeline, "provider_call", return_value=valid):
            admission.run_with_correction(
                run,
                pipeline,
                certification,
                lambda: pipeline.probe(home, ["scrapfly-json"], full=True, run_dir=run),
            )
    pipeline.save_json(run / "scores.json", {"synthetic": True})
    pipeline.save_json(
        run / completion_name,
        {
            "manifest_sha256": pipeline.digest((run / "manifest.json").read_bytes()),
            "scores_sha256": pipeline.digest((run / "scores.json").read_bytes()),
        },
    )
    if quota_first:
        completion = pipeline.read_json(run / completion_name)
        completion["admission_correction"] = admission.binding(run, admission.RECEIPT)
        pipeline.save_json(run / completion_name, completion)
    preserved = {p: p.read_bytes() for p in (run / "calls").glob("*.json")}
    prefix = (run / "calls.journal.jsonl").read_bytes()
    admission.prepare_response_limit(run, pipeline, reason="Synthetic collector-size failure")

    def invoke():
        result = pipeline.probe(home, ["scrapfly-json"], full=True, run_dir=run)
        certification.save_json(
            run / completion_name,
            {"manifest_sha256": pipeline.digest((run / "manifest.json").read_bytes())},
        )
        return result

    with (
        collection_context(),
        patch.object(
            pipeline, "provider_call", return_value=valid if replacement_ok else invalid
        ) as call,
    ):
        admission.run_with_correction(run, pipeline, certification, invoke)
    assert call.call_count == 1
    assert (run / "calls.journal.jsonl").read_bytes().startswith(prefix)
    assert all(path.read_bytes() == data for path, data in preserved.items())
    _, rows = pipeline.load_run(run)
    repaired = [row for row in rows if row.get("response_limit_correction")]
    assert len(repaired) == 1
    assert repaired[0]["http_status"] == (200 if replacement_ok else 422)
    assert sum(row["http_status"] == 422 for row in rows) == (1 if replacement_ok else 2)
    assert admission.verify_response_limit(run)
    # A normal extraction error does not become eligible just because the
    # transport was repaired. A changed scope fails before another call.
    receipt = pipeline.read_json(run / admission.RESPONSE_RECEIPT)
    receipt["calls"].append(receipt["physical_prefix"][1])
    pipeline.save_json(run / admission.RESPONSE_RECEIPT, receipt)
    with pytest.raises(ValueError, match="every collector-size failure"):
        admission.verify_response_limit(run)


@pytest.mark.parametrize("completions", [[], ["measurement.json", "certificate.json"]])
def test_ambiguous_predecessor_rejected_before_any_correction_write(
    tmp_path, frozen_pipeline, completions
):
    run = tmp_path / "ambiguous"
    run.mkdir()
    pipeline.save_json(
        run / "contract.json",
        {
            "pipeline_sha256": pipeline.digest(Path(pipeline.__file__).read_bytes()),
        },
    )
    for name in completions:
        pipeline.save_json(run / name, {"synthetic": True})
    before = {path.name: path.read_bytes() for path in run.iterdir()}
    with pytest.raises(ValueError, match="exactly one completed predecessor"):
        admission.prepare_response_limit(run, pipeline, reason="Synthetic invalid predecessor")
    assert {path.name: path.read_bytes() for path in run.iterdir()} == before
