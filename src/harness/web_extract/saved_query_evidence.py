"""Read frozen native-subagent measurements into the existing query report model."""

import json
from datetime import datetime
from pathlib import Path

from harness.record_io import parse_jsonl
from harness.web_extract.pipeline import digest, read_json
from harness.web_extract.query_contract import score, strict_json


def load_subagent(source, binding, home, truth):
    """Verify original requests, answers, completion receipts and saved verdicts offline."""
    if source.is_symlink() or digest((source / "inventory.json").read_bytes()) != binding["sha256"]:
        raise ValueError("Native subagent inventory differs")
    inventory = read_json(source / "inventory.json")
    files = {item["path"]: item for item in inventory["files"]}
    if len(files) != len(inventory["files"]):
        raise ValueError("Duplicate native evidence files")

    def verified(relative):
        name = Path(relative)
        if name.is_absolute() or ".." in name.parts:
            raise ValueError("Unsafe native evidence path")
        path = source / name
        if path.is_symlink() or any(p.is_symlink() for p in path.parents):
            raise ValueError("Symlink native evidence")
        raw = path.read_bytes()
        if digest(raw) != files[relative]["sha256"]:
            raise ValueError("Native evidence changed: " + relative)
        return raw

    contract = json.loads(verified("contract.json"))
    summary = json.loads(verified("summary.json"))
    saved = json.loads(verified("scores.json"))
    original_truth = verified("frozen-inputs/ground-truth.json")
    if original_truth != (home / "dataset/dataset/ground-truth.json").read_bytes():
        raise ValueError("Native measurement references differ from this report")
    cases = contract["cases"]
    if (
        len(cases) != len(truth)
        or {case["case_id"] for case in cases} != set(truth)
        or len({case["slot"] for case in cases}) != len(cases)
    ):
        raise ValueError("Native measurement population differs")
    method = binding["method"]
    predictions, results = {}, {}
    for case in cases:
        cid = case["case_id"]
        folder = "cases/" + case["slot"] + "/"
        request = verified(folder + "request.json")
        if (
            digest(request) != case["request_sha256"]
            or request != (home / "dataset/requests" / (cid + ".json")).read_bytes()
        ):
            raise ValueError("Native task URL, query or schema differs")
        metadata = json.loads(verified(folder + "metadata.json"))
        completion = json.loads(verified(folder + "completion.json"))
        spawn = metadata["source"]["subagent"]["thread_spawn"]
        if (
            metadata["case_id"] != cid
            or metadata["subagent_id"] != completion["child_id"]
            or spawn["depth"] != 1
            or metadata["model"] != contract["model"]
            or metadata["reasoning_effort"] != contract["reasoning_effort"]
            or metadata["model_responses_after_completion"] != 0
            or completion["followup_messages_sent_to_child"] != 0
        ):
            raise ValueError("Native subagent provenance differs")
        text = None
        if completion["answer_saved"]:
            raw = verified(folder + "answer.json")
            if (
                digest(raw) != completion["answer_sha256"]
                or completion["child_turn"]["status"] != "completed"
            ):
                raise ValueError("Native final answer differs")
            text = raw.decode("utf-8")
        try:
            prediction = strict_json(text) if text is not None else None
        except (ValueError, TypeError):
            prediction = None
        predictions[cid] = prediction
        start = datetime.fromisoformat(completion["child_started_event_at"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(completion["child_completed_event_at"].replace("Z", "+00:00"))
        if (
            end < start
            or abs(metadata["extraction_seconds"] - completion["child_turn"]["durationMs"] / 1000)
            > 0.000001
        ):
            raise ValueError("Native extraction timing differs")
        results[cid] = {
            "accepted": False,
            "schema_valid": False,
            "http_status": None,
            "elapsed_seconds": metadata["extraction_seconds"],
            "structured": isinstance(prediction, dict),
            "completion_status": "completed" if completion["answer_saved"] else "timeout",
            "failure_stage": "timeout"
            if text is None
            else "invalid_json"
            if prediction is None
            else "content_or_schema",
        }
    # Use the report's scorer, not the stored pass/fail labels. Preserve original verdicts too.
    recalculated = score(truth, predictions)
    if recalculated != saved:
        raise ValueError("Native saved scores do not reproduce under the report scorer")
    for verdict in recalculated["requests"]:
        cid = verdict["id"]
        results[cid]["accepted"] = verdict["accepted"]
        results[cid]["schema_valid"] = verdict["schema_valid"]
    return method, {
        "results": results,
        "page_all_correct": recalculated["page_all_correct"],
        "plan_sha256": digest(verified("contract.json")),
        "measurement_sha256": digest(verified("summary.json")),
        "execution_policy": contract["execution_policy"],
        "physical_calls": len(cases),
        "retry_seconds": 0,
        "http_status_applicable": False,
        "tokens": summary["extraction_usage"],
        "source_inventory_sha256": binding["sha256"],
    }


def _supplement_authorities(run):
    """Verify the shared admission owners and freeze exactly their evidence chain."""
    from harness.web_extract import admission, resource_admission

    verified = (admission.verify(run), resource_admission.verify(run))
    receipts = [
        run / name
        for name in (admission.RECEIPT, admission.RESPONSE_RECEIPT, resource_admission.RECEIPT)
        if (run / name).exists()
    ]
    if not receipts:
        return ()
    metadata = [
        run / name
        for name in (
            "manifest.json",
            "measurement.json",
            "certificate.json",
            "certification-precall.json",
        )
        if (run / name).exists()
    ]
    journal = run / "calls.journal.jsonl"
    paths = [*receipts, *metadata, journal]

    def include(value):
        if isinstance(value, dict):
            if "path" in value and "sha256" in value:
                relative = Path(value["path"])
                path = run / relative
                if (
                    relative.is_absolute()
                    or ".." in relative.parts
                    or any(parent.is_symlink() for parent in (path, *path.parents))
                ):
                    raise ValueError("Unsafe saved-call supplement authority")
                paths.append(path)
            for child in value.values():
                include(child)
        elif isinstance(value, list):
            for child in value:
                include(child)

    for value in verified:
        include(value)
    for path in [*receipts, *metadata]:
        include(read_json(path))
    include(parse_jsonl(journal.read_bytes()))
    return tuple(dict.fromkeys(paths))


def load_calls(source, binding, home, truth):
    """Read a hash-bound selection of disjoint saved calls without creating a run."""
    from harness.web_extract.pipeline import verify_execution_snapshot

    def bound_file(item):
        relative = Path(item["path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Unsafe saved-call input path")
        path = source / relative
        if path.is_symlink() or any(parent.is_symlink() for parent in path.parents):
            raise ValueError("Symlink saved-call evidence")
        raw = path.read_bytes()
        if digest(raw) != item["sha256"]:
            raise ValueError("Saved-call evidence changed: " + str(relative))
        return raw

    inventory = json.loads(bound_file({"path": binding["inventory"], "sha256": binding["sha256"]}))
    saved = json.loads(bound_file(binding["scores"]))[binding["method"]]
    summary = json.loads(bound_file(binding["summary"]))
    contracts = {}
    for item in binding["contracts"]:
        contract = json.loads(bound_file(item))
        run = (source / item["path"]).parent
        verify_execution_snapshot(run, contract)
        _supplement_authorities(run)
        contracts[run.relative_to(source).as_posix()] = contract
    method = binding["method"]
    rows, seen = [], set()
    for item in inventory["calls"]:
        run = item["run"]
        if run not in contracts:
            raise ValueError("Saved call has no frozen execution contract")
        row = json.loads(bound_file({"path": run + "/" + item["path"], "sha256": item["sha256"]}))
        cid = row["case_id"]
        if cid not in truth or cid in seen or row["method"] != method or item["case_id"] != cid:
            raise ValueError("Saved-call population differs")
        expected = (home / "dataset/requests" / (cid + ".json")).read_bytes()
        if row["input_sha256"] != digest(expected) or row.get("physical_attempt", 1) != 1:
            raise ValueError("Saved-call request or attempt differs")
        seen.add(cid)
        rows.append(row)
    if seen != set(truth) or summary["unique_queries"] != len(truth):
        raise ValueError("Saved calls must cover the complete population")
    settings = (
        "native_options",
        "timeout_seconds",
        "retries",
        "concurrency",
        "extraction_instructions",
    )
    first = next(iter(contracts.values()))
    if any(any(contract[key] != first[key] for key in settings) for contract in contracts.values()):
        raise ValueError("Saved segments have different execution settings")
    # Execute the independently hash-verified historical evaluator, keeping its
    # saved normalized answer boundary instead of applying newer projection fixes.
    import runpy

    frozen_score = runpy.run_path(str(home / "dataset/evaluate.py"))["score"]
    recalculated = frozen_score(truth, {row["case_id"]: row["normalized_fields"] for row in rows})
    if recalculated != saved:
        raise ValueError("Saved-call scores do not reproduce")
    verdicts = {item["id"]: item for item in saved["requests"]}
    results = {
        row["case_id"]: {
            "accepted": verdicts[row["case_id"]]["accepted"],
            "schema_valid": verdicts[row["case_id"]]["schema_valid"],
            "http_status": row.get("http_status"),
            "elapsed_seconds": row.get("elapsed_seconds"),
            "structured": row.get("compatibility") == "structured_output",
            "failure_stage": "" if verdicts[row["case_id"]]["accepted"] else "content_or_runtime",
        }
        for row in rows
    }
    if (
        summary["query_accuracy"] != saved["query_accuracy"]
        or summary["page_all_correct"] != saved["page_all_correct"]
    ):
        raise ValueError("Saved-call summary differs from preserved scores")
    return method, {
        "results": results,
        "page_all_correct": saved["page_all_correct"],
        "plan_sha256": binding["sha256"],
        "measurement_sha256": binding["summary"]["sha256"],
        "execution_policy": first["execution_policy"],
        "physical_calls": len(rows),
        "retry_seconds": 0,
    }


def load_report(source, binding, home, truth):
    """Retain measured values from a frozen report when run-local manifests retired."""
    from harness.web_extract.dataset import case_input_relative

    manifest_raw = (source / "report-manifest.json").read_bytes()
    if source.is_symlink() or digest(manifest_raw) != binding["sha256"]:
        raise ValueError("Frozen source report identity changed")
    manifest = json.loads(manifest_raw)

    def verified(name):
        if Path(name).is_absolute() or ".." in Path(name).parts:
            raise ValueError("Unsafe frozen report file path")
        path = source / name
        if path.is_symlink() or digest(path.read_bytes()) != manifest["files"][name]:
            raise ValueError("Frozen source report file changed")
        return json.loads(path.read_bytes())

    matrix = verified("data/query-results.json")
    profile = verified(manifest["input_profile"]["path"])
    current = json.loads((home / "dataset/manifest.json").read_bytes())
    if set(matrix["cases"]) != set(truth):
        raise ValueError("Frozen report population differs")
    for cid, value in truth.items():
        relative = case_input_relative(cid, value)
        if profile["dataset"]["files"][relative] != current["files"][relative]["sha256"]:
            raise ValueError("Frozen report query or schema differs")
    if (
        profile["dataset"]["files"]["dataset/ground-truth.json"]
        != current["files"]["dataset/ground-truth.json"]["sha256"]
    ):
        raise ValueError("Frozen report reference bytes differ")
    method = binding["method"]
    if manifest["method_labels"][method] != binding["source_label"]:
        raise ValueError("Frozen report participant differs")
    return method, matrix["methods"][method]


def authority_inputs(binding):
    """Freeze only selected immutable evidence, excluding unrelated worker files."""
    source = Path(binding["path"])
    if binding["kind"] == "saved-report":
        manifest = read_json(source / "report-manifest.json")
        return (
            source / "report-manifest.json",
            source / "data/query-results.json",
            source / manifest["input_profile"]["path"],
        )
    if binding["kind"] == "native-subagent":
        inventory = read_json(source / "inventory.json")
        return (source / "inventory.json", *(source / item["path"] for item in inventory["files"]))
    inventory = read_json(source / binding["inventory"])
    return (
        source / binding["inventory"],
        source / binding["scores"]["path"],
        source / binding["summary"]["path"],
        *(source / item["path"] for item in binding["contracts"]),
        *((source / item["path"]).parent / "execution" for item in binding["contracts"]),
        *(
            path
            for item in binding["contracts"]
            for path in _supplement_authorities((source / item["path"]).parent)
        ),
        *(source / item["run"] / item["path"] for item in inventory["calls"]),
    )
