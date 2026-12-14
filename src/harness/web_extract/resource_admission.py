"""Bind remote-slot observations to the original collector's ready_at boundary."""

import math
import os
import time
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from harness.record_io import bytes_sha256, json_bytes, json_dumps, parse_jsonl, read_json

# Immutable implementation retained in the original run, verified as data only.
FROZEN_SOURCE_SHA256 = "fae7e181d06ae3278be53fa5de9912dae56f5519ddc6020922f10b8f92493716"
RECEIPT = "resource-admission.json"
SOURCE = "execution/resource-admission.py"
PROBE = "execution/resource-admission-probe.py"
OBSERVATIONS = "resource-admission-observations.jsonl"
VISIBILITY = "execution/resource-admission-visibility.json"
KNOWN_INFLIGHT = "execution/resource-admission-inflight.json"
IDENTITY_FIELDS = {
    "team_name",
    "region_name",
    "app_id",
    "service_id",
    "pod_name",
    "container_name",
    "host_boot_sha256",
    "pid_namespace",
    "slot_dev",
    "slot_inode",
    "probe_adapter_sha256",
}


def _binding(run, name):
    return {"path": name, "sha256": bytes_sha256((run / name).read_bytes())}


def _bound(run, binding, *, name=None):
    relative = Path(binding["path"])
    path = run / relative
    if (
        relative.is_absolute()
        or ".." in relative.parts
        or (name is not None and relative.as_posix() != name)
        or any(parent.is_symlink() for parent in (path, *path.parents))
    ):
        raise ValueError("Unsafe resource-admission authority")
    if bytes_sha256(path.read_bytes()) != binding["sha256"]:
        raise ValueError("Resource-admission authority changed")
    return path


def _exclusive(path, raw):
    with path.open("xb") as output:
        output.write(raw)
        output.flush()
        os.fsync(output.fileno())


def _identity(value):
    if (
        not isinstance(value, dict)
        or set(value) != IDENTITY_FIELDS
        or any(
            not isinstance(v, (str, int)) or isinstance(v, bool) or v == "" for v in value.values()
        )
        or type(value["slot_dev"]) is not int
        or type(value["slot_inode"]) is not int
        or value["slot_dev"] < 0
        or value["slot_inode"] <= 0
        or len(str(value["host_boot_sha256"])) != 64
    ):
        raise ValueError("Incomplete remote-slot identity")
    return value


def _observation(value, identity, script_hash):
    if isinstance(value, dict):
        _identity(value.get("identity"))
    if (
        not isinstance(value, dict)
        or set(value) != {"state", "identity", "probe_script_sha256", "lock_records"}
        or value.get("state") not in {"busy", "idle"}
        or value.get("identity") != identity
        or value.get("probe_script_sha256") != script_hash
        or not isinstance(value.get("lock_records"), list)
        or any(not isinstance(line, str) or not line for line in value["lock_records"])
        or bool(value["lock_records"]) != (value["state"] == "busy")
    ):
        raise ValueError("Unknown or foreign remote-slot observation")


def _visibility(value, identity, script_hash):
    if (
        value.get("schema") != "web-extract-slot-probe-validation/1"
        or value.get("extraction_api_calls_performed") != 0
        or value.get("container_state_changed") is not False
        or value.get("observation", {}).get("state") != "busy"
    ):
        raise ValueError("A proven read-only busy-slot observation is required")
    _observation(value["observation"], identity, script_hash)


def prepare(run, pipeline, *, probe_script, identity, visibility_validation, poll_seconds=1):
    """Freeze a read-only probe and admission supplement without provider calls."""
    run = Path(run)
    _identity(identity)
    if (
        isinstance(poll_seconds, bool)
        or not isinstance(poll_seconds, (int, float))
        or not math.isfinite(poll_seconds)
        or poll_seconds <= 0
    ):
        raise ValueError("Resource probe interval must be positive and finite")
    if (run / "inflight.json").exists():
        raise ValueError("Unresolved collector dispatch before admission preparation")
    if any(
        (run / name).exists() for name in ("manifest.json", "measurement.json", "certificate.json")
    ):
        raise ValueError("Resource admission requires an incomplete run")
    contract = read_json(run / "contract.json")
    if contract.get("concurrency") != 1:
        raise ValueError("Remote-slot gate requires frozen concurrency one")
    if bytes_sha256(Path(pipeline.__file__).read_bytes()) != contract["pipeline_sha256"]:
        raise ValueError("Resource gate must use the original pipeline")
    scheduler = Path(pipeline.__file__).parents[1] / "benchmark_execution.py"
    if bytes_sha256(scheduler.read_bytes()) != contract["execution_scheduler_sha256"]:
        raise ValueError("Resource gate must use the original scheduler")
    visibility_path = Path(visibility_validation)
    visibility = read_json(visibility_path)
    expected_probe = bytes_sha256(Path(probe_script).read_bytes())
    _visibility(visibility, identity, expected_probe)
    known = _bound(visibility_path.parent, visibility["known_inflight"])
    for name, raw in (
        (SOURCE, Path(__file__).read_bytes()),
        (PROBE, Path(probe_script).read_bytes()),
        (VISIBILITY, visibility_path.read_bytes()),
        (KNOWN_INFLIGHT, known.read_bytes()),
    ):
        path = run / name
        path.parent.mkdir(parents=True, exist_ok=True)
        _exclusive(path, raw)
    journal = (run / "calls.journal.jsonl").read_bytes()
    value = {
        "schema": "web-extract-resource-admission/1",
        "scope": "wait-for-remote-slot-before-original-prepare",
        "contract": _binding(run, "contract.json"),
        "precall": _binding(run, "certification-precall.json"),
        "implementation": _binding(run, SOURCE),
        "probe": _binding(run, PROBE),
        "visibility": _binding(run, VISIBILITY),
        "known_inflight": _binding(run, KNOWN_INFLIGHT),
        "pipeline": {"path": contract["pipeline_snapshot"], "sha256": contract["pipeline_sha256"]},
        "scheduler": {
            "path": contract["execution_scheduler_snapshot"],
            "sha256": contract["execution_scheduler_sha256"],
        },
        "initial_journal": {"bytes": len(journal), "sha256": bytes_sha256(journal)},
        "identity": identity,
        "poll_seconds": poll_seconds,
    }
    _exclusive(run / RECEIPT, json_bytes(value))
    _exclusive(run / OBSERVATIONS, b"")
    return verify(run)


def verify(run, *, manifest=None, completion=None):
    """Validate immutable source, identity, observations and completed bindings."""
    run = Path(run)
    if manifest is None and (run / "manifest.json").exists():
        manifest = read_json(run / "manifest.json")
    completions = (
        [completion]
        if completion is not None
        else [
            read_json(run / name)
            for name in ("measurement.json", "certificate.json")
            if (run / name).exists()
        ]
    )
    declarations = [
        value.get("resource_admission") for value in [manifest, *completions] if value is not None
    ]
    present = any((run / name).exists() for name in (RECEIPT, SOURCE, PROBE, OBSERVATIONS))
    if not present and not any(declarations):
        return None
    result = {"receipt": _binding(run, RECEIPT), "observations": _binding(run, OBSERVATIONS)}
    if any(value != result for value in declarations):
        raise ValueError("Unbound resource-admission supplement")
    receipt = read_json(_bound(run, result["receipt"], name=RECEIPT))
    if (
        receipt.get("schema") != "web-extract-resource-admission/1"
        or receipt.get("scope") != "wait-for-remote-slot-before-original-prepare"
    ):
        raise ValueError("Unsupported resource-admission supplement")
    for key, name in (
        ("contract", "contract.json"),
        ("precall", "certification-precall.json"),
        ("implementation", SOURCE),
        ("probe", PROBE),
        ("visibility", VISIBILITY),
        ("known_inflight", KNOWN_INFLIGHT),
    ):
        _bound(run, receipt[key], name=name)
    if receipt["implementation"]["sha256"] not in {
        FROZEN_SOURCE_SHA256,
        bytes_sha256(Path(__file__).read_bytes()),
    }:
        raise ValueError("Resource-admission implementation differs from trusted owner")
    contract = read_json(run / "contract.json")
    if (
        read_json(run / "certification-precall.json")["pipeline_sha256"]
        != contract["pipeline_sha256"]
    ):
        raise ValueError("Resource gate precall source changed")
    for key, path_key, hash_key in (
        ("pipeline", "pipeline_snapshot", "pipeline_sha256"),
        ("scheduler", "execution_scheduler_snapshot", "execution_scheduler_sha256"),
    ):
        if receipt[key] != {"path": contract[path_key], "sha256": contract[hash_key]}:
            raise ValueError("Resource gate original source changed")
        _bound(run, receipt[key])
    _identity(receipt["identity"])
    visibility = read_json(_bound(run, receipt["visibility"], name=VISIBILITY))
    _visibility(visibility, receipt["identity"], receipt["probe"]["sha256"])
    if visibility["known_inflight"]["sha256"] != receipt["known_inflight"]["sha256"]:
        raise ValueError("Known busy observation no longer binds its in-flight evidence")
    initial = receipt["initial_journal"]
    journal = (run / "calls.journal.jsonl").read_bytes()
    size = initial["bytes"]
    if (
        type(size) is not int
        or not 0 <= size <= len(journal)
        or (size and journal[size - 1 : size] != b"\n")
        or bytes_sha256(journal[:size]) != initial["sha256"]
    ):
        raise ValueError("Resource gate changed the retained call prefix")
    calls = parse_jsonl(journal)
    if manifest is not None and calls != manifest.get("physical_calls", manifest["calls"]):
        raise ValueError("Resource gate call inventory differs")
    raw = _bound(run, result["observations"], name=OBSERVATIONS).read_bytes()
    if raw and not raw.endswith(b"\n"):
        raise ValueError("Incomplete resource-admission observation")
    _verify_waits(run, calls, len(parse_jsonl(journal[:size])), parse_jsonl(raw), receipt)
    for item in completions:
        if (
            "manifest_sha256" in item
            and bytes_sha256((run / "manifest.json").read_bytes()) != item["manifest_sha256"]
        ):
            raise ValueError("Resource-admission completion manifest changed")
    return result


def _verify_waits(run, calls, first, events, receipt):
    # A wait belongs to the next physical call after its recorded predecessor.
    positions = {item["sha256"]: i + 1 for i, item in enumerate(calls)}
    completed = {}
    previous = active = None
    position = first
    idle = False
    for index, row in enumerate(events):
        if row.get("sequence") != index or row.get("previous_sha256") != previous:
            raise ValueError("Resource-admission observation chain changed")
        previous = bytes_sha256(json_bytes(row))
        event = row.get("event")
        if event == "wait_started":
            preceding = row["preceding_call"]
            slot = positions.get(preceding["sha256"], -1) if preceding is not None else 0
            if (
                slot < position
                or (slot and calls[slot - 1] != preceding)
                or (active is not None and row.get("reason") != "resume")
            ):
                raise ValueError("Invalid resource wait predecessor")
            position = slot
            active = row["job"]
            idle = False
            completed.pop(slot, None)
        elif event == "probe":
            _observation(row["observation"], receipt["identity"], receipt["probe"]["sha256"])
            if not active or idle:
                raise ValueError("Unexpected resource probe")
            idle = row["observation"]["state"] == "idle"
        elif event == "probe_failed" and active and not idle:
            active = None
        elif event == "wait_finished":
            duration = row.get("wait_seconds")
            if (
                not active
                or not idle
                or row.get("job") != active
                or type(duration) not in (int, float)
                or not math.isfinite(duration)
                or duration < 0
            ):
                raise ValueError("Invalid resource wait completion")
            completed[position] = (active, datetime.fromisoformat(row["recorded_at"]))
            active = None
        else:
            raise ValueError("Unknown resource-admission observation")

    required = True
    for index in range(first, len(calls)):
        call = read_json(_bound(run, calls[index]))
        if required or index in completed:
            job = f"{call['method']}/{call['case_id']}"
            if (
                index not in completed
                or completed[index][0] != job
                or completed[index][1] > datetime.fromisoformat(call["started_at"])
            ):
                raise ValueError("Missing resource wait before dispatch")
        required = _needs_gate(call)


def _needs_gate(row):
    native = row.get("response", {})
    return (
        row.get("state") == "call_error"
        or row.get("http_status") in {502, 503, 504}
        or (
            isinstance(native, dict)
            and (
                native.get("http_status") == 504
                or (
                    row.get("http_status") == 429
                    and native.get("detail") == "Extraction worker capacity reached"
                )
            )
        )
    )


def run_with_gate(run, pipeline, certification, invoke, *, probe):
    """Add a remote-slot ready_at gate around the original execution owner."""
    run = Path(run)
    if verify(run) is None or not callable(probe):
        raise ValueError("An explicit resource-admission receipt and probe are required")
    receipt = read_json(run / RECEIPT)
    contract = read_json(run / "contract.json")
    if bytes_sha256(Path(pipeline.__file__).read_bytes()) != contract["pipeline_sha256"]:
        raise ValueError("Resource gate requires the original collector")
    original_jobs = pipeline.run_jobs
    required, waiting, reason, probe_after = True, None, "resume", 0
    calls = parse_jsonl((run / "calls.journal.jsonl").read_bytes())
    preceding = calls[-1] if calls else None
    rows = parse_jsonl((run / OBSERVATIONS).read_bytes())
    sequence = len(rows)
    previous = bytes_sha256(json_bytes(rows[-1])) if rows else None

    def append(event, **fields):
        nonlocal sequence, previous
        row = {
            "sequence": sequence,
            "previous_sha256": previous,
            "event": event,
            "recorded_at": datetime.now(UTC).isoformat(),
            **fields,
        }
        with (run / OBSERVATIONS).open("ab") as output:
            output.write((json_dumps(row, ensure_ascii=False) + "\n").encode())
            output.flush()
            os.fsync(output.fileno())
        sequence += 1
        previous = bytes_sha256(json_bytes(row))

    def gated_jobs(jobs, execute, commit, policy, **options):
        if policy.max_in_flight != 1 or any(value != 1 for value in policy.resources.values()):
            raise ValueError("Resource gate requires the original capacity-one policy")
        ready_at = options.pop("ready_at", lambda _job: 0)

        def ready(job):
            nonlocal required, waiting, probe_after
            available = ready_at(job)
            if not required or available > time.monotonic():
                return available
            if probe_after > time.monotonic():
                return max(available, probe_after)
            if waiting is None:
                waiting = time.monotonic()
                append("wait_started", job=job.key, reason=reason, preceding_call=preceding)
            try:
                value = probe(_bound(run, receipt["probe"], name=PROBE))
                _observation(value, receipt["identity"], receipt["probe"]["sha256"])
            except Exception as error:
                append("probe_failed", error_type=type(error).__name__)
                raise ValueError(
                    "Remote-slot observation unavailable; admission stopped"
                ) from error
            append("probe", observation=value)
            if value["state"] == "busy":
                probe_after = time.monotonic() + receipt["poll_seconds"]
                return probe_after
            append("wait_finished", job=job.key, wait_seconds=time.monotonic() - waiting)
            required, waiting = False, None
            return max(available, time.monotonic())

        def committed(job, row, error):
            nonlocal required, reason, preceding
            commit(job, row, error)
            if isinstance(row, dict) and _needs_gate(row):
                required, reason = True, "previous_call_requires_remote_cleanup"
                entries = parse_jsonl((run / "calls.journal.jsonl").read_bytes())
                preceding = entries[-1]

        return original_jobs(jobs, execute, committed, policy, ready_at=ready, **options)

    def writer(original):
        def save(path, value, *args, **kwargs):
            if Path(path) in {
                run / "manifest.json",
                run / "measurement.json",
                run / "certificate.json",
            }:
                value = {**value, "resource_admission": verify(run)}
            return original(path, value, *args, **kwargs)

        return save

    with ExitStack() as stack:
        stack.enter_context(patch.object(pipeline, "run_jobs", gated_jobs))
        stack.enter_context(patch.object(pipeline, "save_json", writer(pipeline.save_json)))
        stack.enter_context(
            patch.object(certification, "save_json", writer(certification.save_json))
        )
        result = invoke()
    verify(run)
    return result
