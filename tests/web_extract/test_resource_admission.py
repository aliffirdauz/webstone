"""Remote slot observations gate the existing scheduler without provider retries."""

import copy
from unittest.mock import patch

import pytest

from harness.record_io import bytes_sha256, json_bytes, parse_jsonl, read_json
from harness.web_extract import certification, pipeline
from harness.web_extract import resource_admission as gate
from harness.web_extract.example import create
from tests.web_extract.test_execution_boundaries import collection_context

pytestmark = pytest.mark.usefixtures("stubbed_serial_collection")


@pytest.fixture
def prepared(tmp_path, request):
    maximum = getattr(request, "param", 23)
    home = create(tmp_path / "fixture")
    run = home / "runs/native"
    existing = pipeline.run_jobs

    def interrupt(jobs, execute, commit, policy, **options):
        def committed(job, row, error):
            commit(job, row, error)
            raise RuntimeError("Synthetic stop after retained deadline")

        return existing(jobs, execute, committed, policy, **options)

    failure = {"state": "call_error", "elapsed_seconds": 120, "error": "Outer deadline exceeded"}
    with (
        collection_context(),
        patch.object(pipeline, "provider_call", return_value=failure),
        patch.object(pipeline, "run_jobs", interrupt),
    ):
        with pytest.raises(RuntimeError, match="Synthetic stop"):
            pipeline.probe(
                home, ["cloudflare-json"], full=True, run_dir=run, maximum_physical_calls=maximum
            )
    (run / "certification-precall.json").write_bytes(
        json_bytes({"pipeline_sha256": read_json(run / "contract.json")["pipeline_sha256"]})
    )
    script = tmp_path / "probe.py"
    script.write_text("print('synthetic read-only slot observation')\n", encoding="utf-8")
    script_hash = bytes_sha256(script.read_bytes())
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

    def observation(state):
        return {
            "state": state,
            "identity": copy.deepcopy(identity),
            "probe_script_sha256": script_hash,
            "lock_records": ["1: FLOCK ADVISORY WRITE 1 00:01:42 0 EOF"] if state == "busy" else [],
        }

    known = tmp_path / "known-inflight.json"
    known.write_bytes(json_bytes({"case_id": "synthetic-known-active-case"}))
    visibility = tmp_path / "visibility.json"
    visibility.write_bytes(
        json_bytes(
            {
                "schema": "web-extract-slot-probe-validation/1",
                "observation": observation("busy"),
                "known_inflight": {"path": known.name, "sha256": bytes_sha256(known.read_bytes())},
                "extraction_api_calls_performed": 0,
                "container_state_changed": False,
            }
        )
    )
    gate.prepare(
        run,
        pipeline,
        probe_script=script,
        identity=identity,
        visibility_validation=visibility,
        poll_seconds=0.001,
    )
    return home, run, observation


def test_no_dispatch_after_prepare_needs_no_observations(prepared):
    _, run, _ = prepared
    assert (run / gate.OBSERVATIONS).read_bytes() == b""
    assert gate.verify(run)


@pytest.mark.parametrize(
    "damage", [None, "empty", "no-initial", "no-rearm", "no-idle", "wrong-job"]
)
def test_busy_waits_before_prepare_deadline_rearms_and_success_does_not_probe(prepared, damage):
    home, run, observation = prepared
    contract = (run / "contract.json").read_bytes()
    precall = (run / "certification-precall.json").read_bytes()
    first = next((run / "calls").glob("*.json"))
    original = first.read_bytes()
    states = iter(["busy", "busy", "idle", "busy", "idle"])
    seen = []

    def observe(script):
        assert bytes_sha256(script.read_bytes()) == observation("idle")["probe_script_sha256"]
        assert not (run / "inflight.json").exists()
        state = next(states)
        seen.append(state)
        return observation(state)

    with (
        collection_context(),
        patch.object(
            pipeline,
            "provider_call",
            side_effect=[
                {"state": "call_error", "elapsed_seconds": 120, "error": "Outer deadline exceeded"},
                {"http_status": 200, "response": {"result": {"sku": "native"}}},
            ],
        ) as call,
    ):

        def invoke():
            result = pipeline.probe(
                home, ["cloudflare-json"], full=True, run_dir=run, maximum_physical_calls=23
            )
            certification.save_json(
                run / "measurement.json",
                {"manifest_sha256": bytes_sha256((run / "manifest.json").read_bytes())},
            )
            return result

        gate.run_with_gate(run, pipeline, certification, invoke, probe=observe)
        assert call.call_count == 2
    assert seen == ["busy", "busy", "idle", "busy", "idle"]
    assert (run / "contract.json").read_bytes() == contract
    assert (run / "certification-precall.json").read_bytes() == precall
    assert first.read_bytes() == original
    manifest = read_json(run / "manifest.json")
    assert len(manifest["calls"]) == len(manifest["physical_calls"]) == 3
    assert read_json(first)["elapsed_seconds"] == 120
    assert read_json(first)["physical_attempt"] == 1
    assert gate.verify(run) == manifest["resource_admission"]
    assert pipeline.load_run(run)[1][0]["normalized_fields"] is None
    rows = parse_jsonl((run / gate.OBSERVATIONS).read_bytes())
    assert len([row for row in rows if row["event"] == "wait_finished"]) == 2
    assert all(row["wait_seconds"] >= 0 for row in rows if row["event"] == "wait_finished")
    completion = read_json(run / "measurement.json")
    if damage:
        if damage == "empty":
            rows = []
        elif damage == "no-initial":
            rows = rows[5:]
        elif damage == "no-rearm":
            rows = rows[:5]
        elif damage == "no-idle":
            rows.pop(-2)
        else:
            rows[0]["job"] = rows[4]["job"] = "other/job"
        previous = None
        for index, event in enumerate(rows):
            event.update(previous_sha256=previous, sequence=index)
            previous = bytes_sha256(json_bytes(event))
        raw = b"".join(json_bytes(event).replace(b"\n", b"") + b"\n" for event in rows)
        (run / gate.OBSERVATIONS).write_bytes(raw)
        manifest["resource_admission"]["observations"]["sha256"] = bytes_sha256(raw)
        (run / "manifest.json").write_bytes(json_bytes(manifest))
        completion.update(
            resource_admission=manifest["resource_admission"],
            manifest_sha256=bytes_sha256(json_bytes(manifest)),
        )
        (run / "measurement.json").write_bytes(json_bytes(completion))
        for loader in (gate.verify, pipeline.load_run):
            with pytest.raises(ValueError, match="resource wait"):
                loader(run)
        return
    completion.pop("resource_admission")
    with pytest.raises(ValueError, match="Unbound"):
        gate.verify(run, completion=completion)
    manifest.pop("resource_admission")
    with pytest.raises(ValueError, match="Unbound"):
        gate.verify(run, manifest=manifest)


@pytest.mark.parametrize("damage", ["unknown", "foreign", "script", "missing", "exception"])
def test_unavailable_or_foreign_probe_blocks_without_preparing_a_call(prepared, damage):
    home, run, observation = prepared
    before = (run / "calls.journal.jsonl").read_bytes()
    value = observation("idle")
    if damage == "unknown":
        value["state"] = "unknown"
    elif damage == "foreign":
        value["identity"]["pod_name"] = "foreign"
    elif damage == "script":
        value["probe_script_sha256"] = "c" * 64
    elif damage == "missing":
        value.pop("identity")

    def observe(_script):
        if damage == "exception":
            raise RuntimeError("Synthetic unavailable probe")
        return value

    with collection_context(), patch.object(pipeline, "provider_call") as call:
        with pytest.raises(ValueError, match="observation unavailable"):
            gate.run_with_gate(
                run,
                pipeline,
                certification,
                lambda: pipeline.probe(
                    home, ["cloudflare-json"], full=True, run_dir=run, maximum_physical_calls=23
                ),
                probe=observe,
            )
        call.assert_not_called()
    assert (run / "calls.journal.jsonl").read_bytes() == before
    assert not (run / "inflight.json").exists()


@pytest.mark.parametrize("target", [gate.SOURCE, gate.PROBE, gate.VISIBILITY, gate.KNOWN_INFLIGHT])
def test_changed_source_probe_or_busy_proof_is_rejected(prepared, target):
    _, run, _ = prepared
    path = run / target
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="authority changed"):
        gate.verify(run)


def test_missing_probe_is_rejected_before_any_provider_call(prepared):
    _, run, _ = prepared
    with patch.object(pipeline, "provider_call") as call:
        with pytest.raises(ValueError, match="receipt and probe"):
            gate.run_with_gate(run, pipeline, certification, lambda: None, probe=None)
        call.assert_not_called()


def test_gate_does_not_allow_a_changed_physical_budget(prepared):
    home, run, observation = prepared
    before = (run / "calls.journal.jsonl").read_bytes()
    with collection_context(), patch.object(pipeline, "provider_call") as call:
        with pytest.raises(ValueError, match="Physical call budget must cover"):
            gate.run_with_gate(
                run,
                pipeline,
                certification,
                lambda: pipeline.probe(
                    home, ["cloudflare-json"], full=True, run_dir=run, maximum_physical_calls=1
                ),
                probe=lambda _: observation("idle"),
            )
        call.assert_not_called()
    assert (run / "calls.journal.jsonl").read_bytes() == before


def test_idle_does_not_hide_genuine_quota_denial(prepared):
    home, run, observation = prepared
    with (
        collection_context(),
        patch.object(
            pipeline,
            "provider_call",
            return_value={"http_status": 429, "response": {"error": "quota_exceeded"}},
        ) as call,
    ):
        with pytest.raises(PermissionError, match="quota_or_permission"):
            gate.run_with_gate(
                run,
                pipeline,
                certification,
                lambda: pipeline.probe(
                    home, ["cloudflare-json"], full=True, run_dir=run, maximum_physical_calls=23
                ),
                probe=lambda _: observation("idle"),
            )
        assert call.call_count == 1
    assert read_json(run / "access-blocked.json")["reason"] == "quota_or_permission"


@pytest.mark.parametrize(
    "row,expected",
    [
        ({"state": "call_error"}, True),
        ({"http_status": 502}, True),
        ({"http_status": 503}, True),
        ({"http_status": 504}, True),
        ({"http_status": 200, "response": {"http_status": 504}}, True),
        ({"http_status": 429, "response": {"detail": "Extraction worker capacity reached"}}, True),
        ({"http_status": 429, "response": {"error": "quota_exceeded"}}, False),
        ({"http_status": 200, "response": {"success": False, "error": "Validation failed"}}, False),
        ({"http_status": 200, "response": {"success": True}}, False),
    ],
)
def test_only_remote_cleanup_outcomes_rearm_the_gate(row, expected):
    assert gate._needs_gate(row) is expected


def test_unproven_visibility_cannot_be_prepared(prepared, tmp_path):
    _, run, observation = prepared
    bad = tmp_path / "unproven.json"
    bad.write_bytes(
        json_bytes(
            {
                "schema": "web-extract-slot-probe-validation/1",
                "observation": observation("idle"),
                "extraction_api_calls_performed": 0,
                "container_state_changed": False,
            }
        )
    )
    with pytest.raises(ValueError, match="proven read-only busy-slot"):
        gate.prepare(
            run,
            pipeline,
            probe_script=run / gate.PROBE,
            identity=observation("idle")["identity"],
            visibility_validation=bad,
        )


def test_foreign_observation_log_is_rejected(prepared):
    _, run, observation = prepared
    value = observation("idle")
    value["identity"]["host_boot_sha256"] = "f" * 64
    row = {"sequence": 0, "previous_sha256": None, "event": "probe", "observation": value}
    (run / gate.OBSERVATIONS).write_bytes(json_bytes(row).replace(b"\n", b"") + b"\n")
    with pytest.raises(ValueError, match="foreign"):
        gate.verify(run)
