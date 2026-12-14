"""Append-only correction of a frozen quota classifier's quotation false positive.

Load this owner explicitly from the correction checkout when resuming a frozen
checkout. Only admission decisions change; calls, native execution and scoring
continue through the original modules.
"""

import ast
import inspect
import json
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from harness.record_io import bytes_sha256, json_bytes, read_json

# Immutable implementation retained in the original run, verified as data only.
FROZEN_SOURCE_SHA256 = "c25a0357c5c6c9666e74cf4a30a95e1d15858a8d6e9f8758cff5577f7fa7f992"
SCHEMA = "web-extract-admission-correction/1"
RECEIPT = "admission-correction.json"
SOURCE = "execution/admission-correction.py"
OLD = 'r"quota|(?:insufficient|not enough|out of|exhausted|no remaining) credits?|"'
NEW = OLD.replace("quota|", r"(?<![a-z])quotas?(?![a-z])|")


def binding(run, name):
    path = Path(run) / name
    return {"path": name, "sha256": bytes_sha256(path.read_bytes())}


def bound(run, value):
    relative = Path(value["path"])
    path = Path(run) / relative
    if (
        relative.is_absolute()
        or ".." in relative.parts
        or any(part.is_symlink() for part in (path, *path.parents))
    ):
        raise ValueError("Unsafe admission-correction evidence path")
    if bytes_sha256(path.read_bytes()) != value["sha256"]:
        raise ValueError("Admission-correction evidence changed")
    return path


def write(path, value):
    raw = json_bytes(value)
    with Path(path).open("xb") as output:
        output.write(raw)


def corrected_classifier(pipeline):
    original = inspect.getsource(pipeline.access_blocker)
    if original.count(OLD) != 1:
        raise ValueError("Correction requires the original bare-quota classifier")
    corrected = original.replace(OLD, NEW)
    return (
        _classifier(pipeline, corrected),
        bytes_sha256(original.encode()),
        bytes_sha256(corrected.encode()),
    )


def _classifier(pipeline, trusted_source):
    namespace = dict(vars(pipeline))
    exec(compile(trusted_source, "<bound-admission-correction>", "exec"), namespace)
    return namespace["access_blocker"]


def _verify_false_positive(original, call):
    # Only compile the trusted local collector, never the run's source snapshot.
    from harness.web_extract import pipeline

    trusted = inspect.getsource(pipeline.access_blocker)
    quota = r"(?<![a-z])quotas?(?![a-z])|"
    old = trusted.replace(quota, "quota|")
    fixed = trusted.replace(OLD, NEW)
    if (
        ast.dump(ast.parse(old)) != ast.dump(ast.parse(original))
        or ast.dump(ast.parse(fixed)) != ast.dump(ast.parse(original.replace(OLD, NEW)))
        or _classifier(pipeline, old)(call) != "quota_or_permission"
        or _classifier(pipeline, fixed)(call) is not None
    ):
        raise ValueError("Retained call is not a verified quota-token false positive")


def prepare(run, pipeline, *, reason):
    """Bind one retained false-positive failure; perform no provider calls."""
    run = Path(run)
    if not reason.strip() or (run / "inflight.json").exists():
        raise ValueError("Correction requires a reason and no unresolved dispatch")
    if any(
        (run / name).exists() for name in ("manifest.json", "measurement.json", "certificate.json")
    ):
        raise ValueError("Admission correction requires an interrupted, incomplete run")
    contract = read_json(run / "contract.json")
    if bytes_sha256(Path(pipeline.__file__).read_bytes()) != contract["pipeline_sha256"]:
        raise ValueError("Admission correction must use the original frozen pipeline")
    blocked = read_json(run / "access-blocked.json")
    call = read_json(bound(run, blocked["call"]))
    classifier, original_hash, corrected_hash = corrected_classifier(pipeline)
    if (
        call.get("http_status") != 200
        or call.get("compatibility") == "structured_output"
        or call.get("access_denial") != "quota_or_permission"
        or blocked.get("reason") != "quota_or_permission"
        or pipeline.access_blocker(call) != "quota_or_permission"
        or classifier(call) is not None
    ):
        raise ValueError("Call is not a verified quota-token false positive")
    journal = [json.loads(line) for line in (run / "calls.journal.jsonl").read_bytes().splitlines()]
    latest = {}
    for entry in journal:
        row = read_json(bound(run, entry))
        latest[row["method"], row["case_id"]] = entry
    if latest.get((call["method"], call["case_id"])) != blocked["call"]:
        raise ValueError("Correction does not select the retained final failure")
    pipeline.verify_retry_history(
        run, {"calls": list(latest.values()), "physical_calls": journal}, contract
    )
    target = run / SOURCE
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as output:
        output.write(Path(__file__).read_bytes())
    blocked_snapshot = run / "execution/admission-blocked.json"
    with blocked_snapshot.open("xb") as output:
        output.write((run / "access-blocked.json").read_bytes())
    value = {
        "schema": SCHEMA,
        "action": "retain-failed-call-without-retry",
        "reason": reason,
        "contract": binding(run, "contract.json"),
        "precall": binding(run, "certification-precall.json"),
        "blocked": binding(run, "execution/admission-blocked.json"),
        "call": blocked["call"],
        "implementation": binding(run, SOURCE),
        "original_classifier_sha256": original_hash,
        "corrected_classifier_sha256": corrected_hash,
    }
    write(run / RECEIPT, value)
    return binding(run, RECEIPT)


def verify(run, *, manifest=None, completion=None):
    """Verify correction provenance for old renderers and current load boundaries.

    An absent correction returns None. A present correction must be bound by every
    available completed manifest/receipt, and must never introduce another call
    for the retained failed case.
    """
    run = Path(run)
    manifest = (
        manifest
        if manifest is not None
        else (read_json(run / "manifest.json") if (run / "manifest.json").exists() else None)
    )
    if completion is None:
        completions = [
            read_json(run / name)
            for name in ("measurement.json", "certificate.json")
            if (run / name).exists()
        ]
    else:
        completions = [completion]
    declared = [
        item.get("admission_correction") for item in [manifest, *completions] if item is not None
    ]
    present = (run / RECEIPT).exists() or (run / SOURCE).exists()
    if not present and not any(declared):
        return None
    expected = binding(run, RECEIPT)
    if any(value != expected for value in declared):
        raise ValueError("Unbound admission-correction supplement")
    receipt = read_json(bound(run, expected))
    if (
        receipt.get("schema") != SCHEMA
        or receipt.get("action") != "retain-failed-call-without-retry"
    ):
        raise ValueError("Unsupported admission correction")
    for key in ("contract", "precall", "blocked", "call", "implementation"):
        bound(run, receipt[key])
    if receipt["implementation"]["sha256"] not in {
        FROZEN_SOURCE_SHA256,
        bytes_sha256(Path(__file__).read_bytes()),
    }:
        raise ValueError("Admission-correction implementation differs from trusted owner")
    for key, name in (
        ("contract", "contract.json"),
        ("precall", "certification-precall.json"),
        ("blocked", "execution/admission-blocked.json"),
        ("implementation", SOURCE),
    ):
        if receipt[key] != binding(run, name):
            raise ValueError("Admission-correction authority path changed")
    contract = read_json(run / "contract.json")
    if (
        read_json(run / "certification-precall.json").get("pipeline_sha256")
        != contract["pipeline_sha256"]
    ):
        raise ValueError("Admission correction differs from the frozen precall source")
    snapshot = bound(
        run, {"path": contract["pipeline_snapshot"], "sha256": contract["pipeline_sha256"]}
    )
    text = snapshot.read_text(encoding="utf-8")
    nodes = [
        node
        for node in ast.parse(text).body
        if isinstance(node, ast.FunctionDef) and node.name == "access_blocker"
    ]
    if len(nodes) != 1:
        raise ValueError("Frozen admission classifier is unavailable")
    node = nodes[0]
    original = "".join(text.splitlines(keepends=True)[node.lineno - 1 : node.end_lineno])
    if (
        original.count(OLD) != 1
        or bytes_sha256(original.encode()) != receipt["original_classifier_sha256"]
        or bytes_sha256(original.replace(OLD, NEW).encode())
        != receipt["corrected_classifier_sha256"]
    ):
        raise ValueError("Admission classifier correction changed")
    for item in completions:
        if (
            "manifest_sha256" in item
            and bytes_sha256((run / "manifest.json").read_bytes()) != item["manifest_sha256"]
        ):
            raise ValueError("Admission-correction completion manifest changed")
    call = read_json(bound(run, receipt["call"]))
    blocked = read_json(bound(run, receipt["blocked"]))
    if (
        blocked.get("call") != receipt["call"]
        or blocked.get("reason") != "quota_or_permission"
        or call.get("access_denial") != "quota_or_permission"
        or call.get("http_status") != 200
        or call.get("compatibility") == "structured_output"
    ):
        raise ValueError("Admission correction does not retain the bound native failure")
    _verify_false_positive(original, call)
    entries = (
        manifest.get("physical_calls", manifest["calls"])
        if manifest
        else [json.loads(line) for line in (run / "calls.journal.jsonl").read_bytes().splitlines()]
    )
    matches = []
    for entry in entries:
        row = read_json(bound(run, entry))
        if (row["method"], row["case_id"]) == (call["method"], call["case_id"]):
            matches.append(entry)
    if not matches or matches[-1] != receipt["call"]:
        raise ValueError("Corrected failure was replaced or retried")
    return expected


def run_with_correction(run, pipeline, certification, invoke):
    """Invoke the original certification entry with an explicit admission overlay."""
    run = Path(run)
    receipt_binding = verify(run)
    if receipt_binding is None:
        raise ValueError("An explicit prepared admission correction is required")
    receipt = read_json(run / RECEIPT)
    contract = read_json(run / "contract.json")
    if bytes_sha256(Path(pipeline.__file__).read_bytes()) != contract["pipeline_sha256"]:
        raise ValueError("Correction must run the original frozen pipeline")
    classifier, old_hash, new_hash = corrected_classifier(pipeline)
    if (old_hash, new_hash) != (
        receipt["original_classifier_sha256"],
        receipt["corrected_classifier_sha256"],
    ):
        raise ValueError("Admission classifier correction changed")
    original_reason = pipeline.retained_access_reason
    retained = read_json(bound(run, receipt["call"]))
    if (
        classifier(retained) is not None
        or original_reason(retained, contract) != "quota_or_permission"
    ):
        raise ValueError("Retained call no longer qualifies for correction")

    def retained_reason(row, frozen):
        if (row["method"], row["case_id"]) == (retained["method"], retained["case_id"]):
            if row != retained:
                raise ValueError("Corrected failure changed")
            return None
        return original_reason(row, frozen)

    def writer(original):
        def save(path, value, *args, **kwargs):
            if Path(path) in {
                run / "manifest.json",
                run / "measurement.json",
                run / "certificate.json",
            }:
                value = {**value, "admission_correction": receipt_binding}
            return original(path, value, *args, **kwargs)

        return save

    with ExitStack() as stack:
        stack.enter_context(patch.object(pipeline, "access_blocker", classifier))
        stack.enter_context(patch.object(pipeline, "retained_access_reason", retained_reason))
        stack.enter_context(patch.object(pipeline, "save_json", writer(pipeline.save_json)))
        stack.enter_context(
            patch.object(certification, "save_json", writer(certification.save_json))
        )
        result = invoke()
    verify(run)
    return result
