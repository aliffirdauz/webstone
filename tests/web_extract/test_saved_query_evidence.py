"""Frozen native answers feed the existing leaderboard without HTTP fabrication."""

import copy
import json

import pytest
from bs4 import BeautifulSoup

from harness.web_extract import queries, query_report
from harness.web_extract import saved_query_evidence as subagent_evidence
from harness.web_extract.pipeline import digest, read_json, save_json
from harness.web_extract.query_contract import score
from tests.web_extract.test_queries import catalog


def saved_native(tmp_path):
    catalog_path = catalog(tmp_path)
    value = read_json(catalog_path)
    value["pages"] = value["pages"][:1]
    value["pages"][0]["queries"] = value["pages"][0]["queries"][:1]
    value["input_mode"] = "live"
    save_json(catalog_path, value)
    home = tmp_path / "home"
    queries.prepare(home, catalog_path, unit="query", live_recheck=True)
    truth = read_json(home / "dataset/dataset/ground-truth.json")
    cid, case = next(iter(truth.items()))
    root = tmp_path / "native"
    folder = root / "cases/0001"
    folder.mkdir(parents=True)
    request = (home / "dataset/requests" / (cid + ".json")).read_bytes()
    (folder / "request.json").write_bytes(request)
    answer = json.dumps(case["values"]).encode()
    (folder / "answer.json").write_bytes(answer)
    contract = {
        "model": "gpt-6-luna",
        "reasoning_effort": "low",
        "cases": [{"case_id": cid, "slot": "0001", "request_sha256": digest(request)}],
        "execution_policy": {"max_in_flight": 1},
    }
    save_json(root / "contract.json", contract)
    save_json(root / "summary.json", {"extraction_usage": {"total_tokens": 10}})
    save_json(root / "scores.json", score(truth, {cid: case["values"]}))
    frozen = root / "frozen-inputs"
    frozen.mkdir()
    (frozen / "ground-truth.json").write_bytes(
        (home / "dataset/dataset/ground-truth.json").read_bytes()
    )
    save_json(
        folder / "metadata.json",
        {
            "case_id": cid,
            "subagent_id": "child",
            "source": {"subagent": {"thread_spawn": {"depth": 1}}},
            "model": "gpt-6-luna",
            "reasoning_effort": "low",
            "model_responses_after_completion": 0,
            "extraction_seconds": 1,
        },
    )
    save_json(
        folder / "completion.json",
        {
            "child_id": "child",
            "followup_messages_sent_to_child": 0,
            "answer_saved": True,
            "answer_sha256": digest(answer),
            "child_turn": {"status": "completed", "durationMs": 1000},
            "child_started_event_at": "2026-12-07T00:00:00Z",
            "child_completed_event_at": "2026-12-07T00:00:01Z",
        },
    )
    files = [
        {"path": p.relative_to(root).as_posix(), "sha256": digest(p.read_bytes())}
        for p in root.rglob("*")
        if p.is_file()
    ]
    save_json(root / "inventory.json", {"files": files})
    binding = {"sha256": digest((root / "inventory.json").read_bytes()), "method": "codex"}
    return root, binding, home, truth


def test_native_answers_reproduce_and_http_is_not_applicable(tmp_path):
    source, binding, home, truth = saved_native(tmp_path)
    method, value = subagent_evidence.load_subagent(source, binding, home, truth)
    assert method == "codex" and value["http_status_applicable"] is False
    assert sum(r["accepted"] for r in value["results"].values()) == 1
    matrix = {"cases": truth, "methods": {method: value}}
    table = BeautifulSoup(query_report.metric_table(matrix, {method: "Codex"}), "html.parser")
    assert table.select_one("tbody tr td:last-child").get_text(strip=True) == "—"
    statuses = BeautifulSoup(query_report.failure_table(matrix, {method: "Codex"}), "html.parser")
    assert statuses.select_one("tbody tr td:last-child").get_text(strip=True) == "—"


@pytest.mark.parametrize("artifact", ["answer.json", "request.json", "metadata.json"])
def test_tampered_native_evidence_is_rejected(tmp_path, artifact):
    source, binding, home, truth = saved_native(tmp_path)
    (source / "cases/0001" / artifact).write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="changed"):
        subagent_evidence.load_subagent(source, binding, home, truth)


def test_native_does_not_change_existing_api_transport_counts():
    rows = {"a": {"accepted": True, "structured": True, "http_status": 200}}
    native = {
        "results": rows,
        "page_all_correct": {"accepted": 1, "total": 1},
        "http_status_applicable": False,
    }
    api = copy.deepcopy(native)
    api.pop("http_status_applicable")
    matrix = {"cases": {"a": {}}, "methods": {"api": api, "native": native}}
    document = BeautifulSoup(
        query_report.metric_table(matrix, {"api": "API", "native": "Codex"}), "html.parser"
    )
    assert [row.select("td")[-1].get_text(strip=True) for row in document.select("tbody tr")] == [
        "0",
        "—",
    ]


def test_saved_presentation_keeps_acquisition_evaluator_guard(tmp_path, monkeypatch):
    from harness.web_extract.pipeline import validate_dataset

    _, _, home, _ = saved_native(tmp_path)
    monkeypatch.setattr(queries, "exported_evaluator", lambda: b"different evaluator")
    with pytest.raises(ValueError, match="evaluator differs"):
        validate_dataset(home)
    assert validate_dataset(home, require_runtime_evaluator=False)["cases"] == 1


def test_frozen_report_keeps_values_and_rejects_changed_input(tmp_path):
    source = tmp_path / "source"
    home = tmp_path / "home"
    (home / "dataset").mkdir(parents=True)
    truth = {"case": {"request_input": "requests/case.json"}}
    files = {"requests/case.json": "a" * 64, "dataset/ground-truth.json": "b" * 64}
    save_json(
        home / "dataset/manifest.json",
        {"files": {key: {"sha256": value} for key, value in files.items()}},
    )
    frozen = {
        "cases": {"case": {}},
        "methods": {
            "one": {
                "results": {"case": {"accepted": False, "elapsed_seconds": 1.5}},
                "page_all_correct": {"accepted": 0, "total": 1},
            }
        },
    }
    save_json(source / "data/query-results.json", frozen)
    save_json(source / "profile.json", {"dataset": {"files": files}})
    manifest = {
        "files": {
            name: digest((source / name).read_bytes())
            for name in ("data/query-results.json", "profile.json")
        },
        "input_profile": {"path": "profile.json"},
        "method_labels": {"one": "One"},
    }
    save_json(source / "report-manifest.json", manifest)
    binding = {
        "method": "one",
        "source_label": "One",
        "sha256": digest((source / "report-manifest.json").read_bytes()),
    }
    assert subagent_evidence.load_report(source, binding, home, truth) == (
        "one",
        frozen["methods"]["one"],
    )
    manifest["files"]["data/query-results.json"] = "c" * 64
    save_json(source / "report-manifest.json", manifest)
    binding["sha256"] = digest((source / "report-manifest.json").read_bytes())
    with pytest.raises(ValueError, match="file changed"):
        subagent_evidence.load_report(source, binding, home, truth)


@pytest.mark.parametrize("second_participant", ["codex-new", "codex-old", ""])
def test_saved_configurations_keep_distinct_report_participants(tmp_path, second_participant):
    source, binding, home, truth = saved_native(tmp_path)
    saved = {"kind": "native-subagent", "path": str(source), **binding}
    model = {
        "dataset_manifest": str(home / "dataset/manifest.json"),
        "evidence_runs": [],
        "saved_query_runs": [
            {**saved, "participant": "codex-old"},
            {**saved, "participant": second_participant},
        ],
        "participants": {"codex-old": {"label": "Old"}, second_participant: {"label": "New"}},
    }
    if second_participant != "codex-new":
        with pytest.raises(ValueError, match="participant"):
            query_report.verified_matrix(home, home / "profile.json", model)
        return
    matrix = query_report.verified_matrix(home, home / "profile.json", model)
    assert set(matrix["methods"]) == {"codex-old", "codex-new"}
    _, original = subagent_evidence.load_subagent(source, binding, home, truth)
    assert matrix["methods"]["codex-old"] == original
    assert matrix["methods"]["codex-new"] == original
    document = BeautifulSoup(
        query_report.metric_table(matrix, {"codex-old": "Old", "codex-new": "New"}),
        "html.parser",
    )
    assert {row.select_one("td").get_text(strip=True) for row in document.select("tbody tr")} == {
        "Old",
        "New",
    }


def saved_calls_with_supplement(tmp_path, supplement):
    """Build one selected attempt with genuine, offline-verified supplement receipts."""
    from pathlib import Path

    from harness.record_io import json_bytes
    from harness.web_extract import admission, pipeline, resource_admission

    _, _, home, truth = saved_native(tmp_path)
    source = tmp_path / "saved-calls"
    run = source / "run"
    execution = run / "execution"
    execution.mkdir(parents=True)
    contract = {
        "native_options": {},
        "timeout_seconds": 120,
        "retries": 0,
        "concurrency": 1,
        "extraction_instructions": "Synthetic fixed query instructions",
        "execution_policy": {"max_in_flight": 1},
        "access_retry_limit": 1,
    }
    for name, owner, field in (
        ("pipeline.py", Path(pipeline.__file__), "pipeline"),
        (
            "benchmark_execution.py",
            Path(pipeline.__file__).parents[1] / "benchmark_execution.py",
            "execution_scheduler",
        ),
    ):
        (execution / name).write_bytes(owner.read_bytes())
        contract[field + "_snapshot"] = "execution/" + name
        contract[field + "_sha256"] = digest(owner.read_bytes())
    cid = next(iter(truth))
    method = "scrapfly-json" if supplement == "admission" else "cloudflare-json"
    contract.update(methods=[method], case_ids=[cid])
    save_json(run / "contract.json", contract)
    save_json(run / "certification-precall.json", {"pipeline_sha256": contract["pipeline_sha256"]})
    row = {
        "method": method,
        "case_id": cid,
        "physical_attempt": 1,
        "input_sha256": digest((home / "dataset/requests" / (cid + ".json")).read_bytes()),
        "normalized_fields": None,
        "compatibility": "no_structured_output",
        "access_denial": None,
        "http_status": 429 if supplement == "admission" else None,
        "elapsed_seconds": 1.5,
        "response": {"result": {"error": {"code": "ERR::SCRAPE::QUOTA_LIMIT_REACHED"}}},
        "provider_usage": {"X-Scrapfly-Api-Cost": "0"},
    }
    selected = run / "calls/selected.json"
    save_json(selected, row)
    entry = {"path": "calls/selected.json", "sha256": digest(selected.read_bytes())}
    (run / "calls.journal.jsonl").write_bytes(json_bytes(entry).replace(b"\n", b"") + b"\n")
    if supplement == "admission":
        receipt = admission.prepare_native_quota(
            run, pipeline, reason="Synthetic native quota refusal"
        )
        supplements = {"admission_correction": receipt}
    elif supplement == "resource":
        script = tmp_path / "slot-probe.py"
        script.write_text("print('synthetic read-only probe')\n", encoding="utf-8")
        identity = {
            "team_name": "synthetic",
            "region_name": "synthetic",
            "app_id": 1,
            "service_id": "synthetic",
            "pod_name": "synthetic",
            "container_name": "synthetic",
            "host_boot_sha256": "a" * 64,
            "probe_adapter_sha256": "b" * 64,
            "pid_namespace": "pid:[123]",
            "slot_dev": 1,
            "slot_inode": 42,
        }
        known = tmp_path / "known-inflight.json"
        save_json(known, {"case_id": cid})
        visibility = tmp_path / "visibility.json"
        save_json(
            visibility,
            {
                "schema": "web-extract-slot-probe-validation/1",
                "extraction_api_calls_performed": 0,
                "container_state_changed": False,
                "known_inflight": {"path": known.name, "sha256": digest(known.read_bytes())},
                "observation": {
                    "state": "busy",
                    "identity": identity,
                    "probe_script_sha256": digest(script.read_bytes()),
                    "lock_records": ["1: FLOCK ADVISORY WRITE 1 00:01:42 0 EOF"],
                },
            },
        )
        receipt = resource_admission.prepare(
            run, pipeline, probe_script=script, identity=identity, visibility_validation=visibility
        )
        supplements = {"resource_admission": receipt}
    else:
        supplements = {}
    save_json(
        run / "manifest.json",
        {
            "contract_sha256": digest((run / "contract.json").read_bytes()),
            "calls": [entry],
            "physical_calls": [entry],
            **supplements,
        },
    )
    save_json(
        run / "measurement.json",
        {
            "manifest_sha256": digest((run / "manifest.json").read_bytes()),
            **supplements,
        },
    )
    saved = score(truth, {cid: None})
    save_json(source / "scores.json", {method: saved})
    save_json(
        source / "summary.json",
        {
            "unique_queries": 1,
            "query_accuracy": saved["query_accuracy"],
            "page_all_correct": saved["page_all_correct"],
        },
    )
    save_json(source / "inventory.json", {"calls": [{**entry, "run": "run", "case_id": cid}]})
    binding = {
        "kind": "saved-calls",
        "path": str(source),
        "method": method,
        "inventory": "inventory.json",
        "sha256": digest((source / "inventory.json").read_bytes()),
        "scores": {"path": "scores.json", "sha256": digest((source / "scores.json").read_bytes())},
        "summary": {
            "path": "summary.json",
            "sha256": digest((source / "summary.json").read_bytes()),
        },
        "contracts": [
            {"path": "run/contract.json", "sha256": digest((run / "contract.json").read_bytes())}
        ],
    }
    return source, binding, home, truth


@pytest.mark.parametrize("supplement", ["admission", "resource"])
@pytest.mark.parametrize("completed", [False, True])
def test_saved_call_supplements_are_verified_and_frozen_as_report_authority(
    tmp_path, supplement, completed
):
    from harness.reporting.publication import PublicationSnapshot

    source, binding, home, truth = saved_calls_with_supplement(tmp_path, supplement)
    if not completed:
        (source / "run/manifest.json").unlink()
        (source / "run/measurement.json").unlink()
    assert subagent_evidence.load_calls(source, binding, home, truth)[0] == binding["method"]
    inputs = subagent_evidence.authority_inputs(binding)
    receipt = (
        "admission-correction.json" if supplement == "admission" else "resource-admission.json"
    )
    required = [receipt, "certification-precall.json", "calls.journal.jsonl"]
    if completed:
        required += ["manifest.json", "measurement.json"]
    if supplement == "resource":
        required += [
            "resource-admission-observations.jsonl",
            "execution/resource-admission-probe.py",
            "execution/resource-admission-visibility.json",
            "execution/resource-admission-inflight.json",
        ]
    assert all(source / "run" / name in inputs for name in required)
    snapshot = PublicationSnapshot.for_inputs(inputs)
    save_json(source / "run/unrelated-worker.json", {"unrelated": True})
    snapshot.check()
    path = source / "run" / receipt
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="publication inputs changed"):
        snapshot.check()


@pytest.mark.parametrize(
    "supplement,damage",
    [
        ("admission", "receipt"),
        ("admission", "unbound"),
        ("resource", "observations"),
        ("resource", "receipt"),
        ("resource", "unbound"),
    ],
)
def test_changed_supplement_is_rejected_with_selected_calls_contract_and_scores_intact(
    tmp_path, supplement, damage
):
    source, binding, home, truth = saved_calls_with_supplement(tmp_path, supplement)
    protected = [
        source / "run/calls/selected.json",
        source / "run/contract.json",
        source / "scores.json",
    ]
    original = [path.read_bytes() for path in protected]
    assert subagent_evidence.load_calls(source, binding, home, truth)[0] == binding["method"]
    if damage == "unbound":
        path = source / "run/manifest.json"
        manifest = read_json(path)
        manifest.pop("admission_correction" if supplement == "admission" else "resource_admission")
        save_json(path, manifest)
    else:
        name = (
            "resource-admission-observations.jsonl"
            if damage == "observations"
            else "admission-correction.json"
            if supplement == "admission"
            else "resource-admission.json"
        )
        path = source / "run" / name
        path.write_bytes(path.read_bytes() + b" ")
    assert [path.read_bytes() for path in protected] == original
    with pytest.raises(ValueError, match="Unbound"):
        subagent_evidence.load_calls(source, binding, home, truth)
    with pytest.raises(ValueError, match="Unbound"):
        subagent_evidence.authority_inputs(binding)


def test_saved_calls_without_supplements_keep_their_existing_authority_scope(tmp_path):
    source, binding, home, truth = saved_calls_with_supplement(tmp_path, None)
    method, value = subagent_evidence.load_calls(source, binding, home, truth)
    assert method == binding["method"]
    assert len(value["results"]) == 1
    assert all(not row["accepted"] for row in value["results"].values())
    inputs = subagent_evidence.authority_inputs(binding)
    assert source / "run/calls/selected.json" in inputs
    assert source / "run/manifest.json" not in inputs
