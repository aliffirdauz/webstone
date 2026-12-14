"""Append-only corrections of frozen provider admission decisions.

Load this owner explicitly from the correction checkout when resuming a frozen
checkout. Only admission decisions change; calls, native execution and scoring
continue through the original modules.
"""

import ast
import hashlib
import importlib
import inspect
import json
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

SCHEMA = "web-extract-admission-correction/1"
RECEIPT = "admission-correction.json"
SOURCE = "execution/admission-correction.py"
NATIVE_QUOTA_ACTION = "retry-native-quota-denial-after-repair"
LEGACY_OWNER = "c25a0357c5c6c9666e74cf4a30a95e1d15858a8d6e9f8758cff5577f7fa7f992"
OLD = 'r"quota|(?:insufficient|not enough|out of|exhausted|no remaining) credits?|"'
NEW = OLD.replace("quota|", r"(?<![a-z])quotas?(?![a-z])|")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def binding(run, name):
    path = Path(run) / name
    return {"path": name, "sha256": digest(path.read_bytes())}


def bound(run, value):
    relative = Path(value["path"])
    path = Path(run) / relative
    if (
        relative.is_absolute()
        or ".." in relative.parts
        or any(part.is_symlink() for part in (path, *path.parents))
    ):
        raise ValueError("Unsafe admission-correction evidence path")
    if digest(path.read_bytes()) != value["sha256"]:
        raise ValueError("Admission-correction evidence changed")
    return path


def write(path, value):
    raw = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()
    with Path(path).open("xb") as output:
        output.write(raw)


def corrected_classifier(pipeline):
    original = inspect.getsource(pipeline.access_blocker)
    if original.count(OLD) != 1:
        raise ValueError("Correction requires the original bare-quota classifier")
    corrected = original.replace(OLD, NEW)
    namespace = dict(vars(pipeline))
    exec(compile(corrected, "<bound-admission-correction>", "exec"), namespace)
    return namespace["access_blocker"], digest(original.encode()), digest(corrected.encode())


def prepare(run, pipeline, *, reason):
    """Bind one retained false-positive failure; perform no provider calls."""
    run = Path(run)
    if not reason.strip() or (run / "inflight.json").exists():
        raise ValueError("Correction requires a reason and no unresolved dispatch")
    if any(
        (run / name).exists() for name in ("manifest.json", "measurement.json", "certificate.json")
    ):
        raise ValueError("Admission correction requires an interrupted, incomplete run")
    contract = read(run / "contract.json")
    if digest(Path(pipeline.__file__).read_bytes()) != contract["pipeline_sha256"]:
        raise ValueError("Admission correction must use the original frozen pipeline")
    blocked = read(run / "access-blocked.json")
    call = read(bound(run, blocked["call"]))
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
        row = read(bound(run, entry))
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
        else (read(run / "manifest.json") if (run / "manifest.json").exists() else None)
    )
    if completion is None:
        completions = [
            read(run / name)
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
    receipt = read(bound(run, expected))
    if receipt.get("action") == NATIVE_QUOTA_ACTION:
        return _verify_native_quota(run, receipt, expected, manifest, completions)
    if (
        receipt.get("schema") != SCHEMA
        or receipt.get("action") != "retain-failed-call-without-retry"
    ):
        raise ValueError("Unsupported admission correction")
    for key in ("contract", "precall", "blocked", "call", "implementation"):
        bound(run, receipt[key])
    if (
        bound(run, receipt["implementation"]).read_bytes() != Path(__file__).read_bytes()
        and receipt["implementation"]["sha256"] != LEGACY_OWNER
    ):
        raise ValueError("Admission-correction implementation differs from trusted owner")
    for key, name in (
        ("contract", "contract.json"),
        ("precall", "certification-precall.json"),
        ("blocked", "execution/admission-blocked.json"),
        ("implementation", SOURCE),
    ):
        if receipt[key] != binding(run, name):
            raise ValueError("Admission-correction authority path changed")
    contract = read(run / "contract.json")
    if (
        read(run / "certification-precall.json").get("pipeline_sha256")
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
        or digest(original.encode()) != receipt["original_classifier_sha256"]
        or digest(original.replace(OLD, NEW).encode()) != receipt["corrected_classifier_sha256"]
    ):
        raise ValueError("Admission classifier correction changed")
    for item in completions:
        if (
            "manifest_sha256" in item
            and digest((run / "manifest.json").read_bytes()) != item["manifest_sha256"]
        ):
            raise ValueError("Admission-correction completion manifest changed")
    call = read(bound(run, receipt["call"]))
    blocked = read(bound(run, receipt["blocked"]))
    if (
        blocked.get("call") != receipt["call"]
        or blocked.get("reason") != "quota_or_permission"
        or call.get("access_denial") != "quota_or_permission"
        or call.get("http_status") != 200
        or call.get("compatibility") == "structured_output"
    ):
        raise ValueError("Admission correction does not retain the bound native failure")
    entries = (
        manifest.get("physical_calls", manifest["calls"])
        if manifest
        else [json.loads(line) for line in (run / "calls.journal.jsonl").read_bytes().splitlines()]
    )
    matches = []
    for entry in entries:
        row = read(bound(run, entry))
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
    receipt = read(run / RECEIPT)
    if receipt.get("action") == NATIVE_QUOTA_ACTION:
        return _run_native_quota(run, pipeline, certification, invoke, receipt_binding)
    contract = read(run / "contract.json")
    if digest(Path(pipeline.__file__).read_bytes()) != contract["pipeline_sha256"]:
        raise ValueError("Correction must run the original frozen pipeline")
    classifier, old_hash, new_hash = corrected_classifier(pipeline)
    if (old_hash, new_hash) != (
        receipt["original_classifier_sha256"],
        receipt["corrected_classifier_sha256"],
    ):
        raise ValueError("Admission classifier correction changed")
    original_reason = pipeline.retained_access_reason
    retained = read(bound(run, receipt["call"]))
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


def native_account_reason(row):
    """Recognize the provider's account error, never retrieved page content."""
    if (
        row.get("method") not in {"scrapfly-json", "scrapfly-product"}
        or row.get("http_status") != 429
    ):
        return None
    native = row.get("response")
    if not isinstance(native, dict):
        try:
            native = json.loads(row.get("response_text", ""))
        except (TypeError, ValueError):
            return None
    result = native.get("result") if isinstance(native, dict) else None
    error = result.get("error") if isinstance(result, dict) else None
    if isinstance(error, dict) and error.get("code") == "ERR::SCRAPE::QUOTA_LIMIT_REACHED":
        return "quota_or_permission"
    return None


def prepare_native_quota(run, pipeline, *, reason):
    """Bind unrecognized zero-charge quota refusals without rewriting calls."""
    run = Path(run)
    if not reason.strip() or (run / "inflight.json").exists():
        raise ValueError("Quota correction requires a reason and no unresolved dispatch")
    if any(
        (run / name).exists() for name in ("manifest.json", "measurement.json", "certificate.json")
    ):
        raise ValueError("Quota correction requires an incomplete run")
    contract = read(run / "contract.json")
    if digest(Path(pipeline.__file__).read_bytes()) != contract["pipeline_sha256"]:
        raise ValueError("Quota correction requires the frozen pipeline")
    prefix = [json.loads(line) for line in (run / "calls.journal.jsonl").read_bytes().splitlines()]
    calls = [entry for entry in prefix if native_account_reason(read(bound(run, entry)))]
    if not calls:
        raise ValueError("No explicit native quota refusals to correct")
    pipeline.verify_retry_history(run, {"calls": prefix, "physical_calls": prefix}, contract)
    target = run / SOURCE
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as output:
        output.write(Path(__file__).read_bytes())
    write(
        run / RECEIPT,
        {
            "schema": SCHEMA,
            "action": NATIVE_QUOTA_ACTION,
            "reason": reason,
            "contract": binding(run, "contract.json"),
            "precall": binding(run, "certification-precall.json"),
            "implementation": binding(run, SOURCE),
            "physical_prefix": prefix,
            "calls": calls,
        },
    )
    return verify(run)


def _verify_native_quota(run, receipt, expected, manifest, completions):
    if receipt.get("schema") != SCHEMA:
        raise ValueError("Unsupported native quota correction")
    for key, name in (
        ("contract", "contract.json"),
        ("precall", "certification-precall.json"),
        ("implementation", SOURCE),
    ):
        if receipt[key] != binding(run, name):
            raise ValueError("Quota correction authority changed")
        bound(run, receipt[key])
    if bound(run, receipt["implementation"]).read_bytes() != Path(__file__).read_bytes():
        raise ValueError("Quota correction implementation changed")
    contract = read(run / "contract.json")
    if read(run / "certification-precall.json")["pipeline_sha256"] != contract["pipeline_sha256"]:
        raise ValueError("Quota correction differs from frozen execution")
    bound(run, {"path": contract["pipeline_snapshot"], "sha256": contract["pipeline_sha256"]})
    prefix = receipt["physical_prefix"]
    journal = [json.loads(line) for line in (run / "calls.journal.jsonl").read_bytes().splitlines()]
    if not prefix or journal[: len(prefix)] != prefix:
        raise ValueError("Original quota checkpoint changed")
    candidates = []
    for entry in prefix:
        row = read(bound(run, entry))
        if native_account_reason(row):
            if (
                row.get("access_denial") is not None
                or row.get("compatibility") == "structured_output"
                or row.get("physical_attempt") != 1
                or row.get("provider_usage", {}).get("X-Scrapfly-Api-Cost") != "0"
            ):
                raise ValueError("Quota correction requires an original zero-charge refusal")
            candidates.append(entry)
    if not candidates or receipt["calls"] != candidates:
        raise ValueError("Quota correction scope differs from native refusals")
    if manifest is not None and manifest.get("physical_calls", manifest["calls"]) != journal:
        raise ValueError("Quota correction physical history changed")
    for completion in completions:
        if completion.get("manifest_sha256") != digest((run / "manifest.json").read_bytes()):
            raise ValueError("Quota correction completion changed")
    return expected


def native_retry_scope(run):
    """Expose only explicitly hash-bound access-repair eligibility."""
    run = Path(run)
    if not (run / RECEIPT).exists():
        return {}
    receipt = read(run / RECEIPT)
    if receipt.get("action") != NATIVE_QUOTA_ACTION:
        return {}
    verify(run)
    rows = [read(bound(run, entry)) for entry in receipt["calls"]]
    return {(row["method"], row["case_id"], row["physical_attempt"]): row for row in rows}


def corrected_retained_reason(original, scope):
    def reason(row, contract):
        key = row["method"], row["case_id"], row.get("physical_attempt", 1)
        if key in scope:
            if row != scope[key]:
                raise ValueError("Corrected quota refusal changed")
            return "quota_or_permission"
        return original(row, contract)

    return reason


def _run_native_quota(run, pipeline, certification, invoke, receipt_binding):
    contract = read(run / "contract.json")
    if digest(Path(pipeline.__file__).read_bytes()) != contract["pipeline_sha256"]:
        raise ValueError("Quota correction requires the original frozen pipeline")
    scope = native_retry_scope(run)
    classifier = pipeline.access_blocker
    reason = corrected_retained_reason(pipeline.retained_access_reason, scope)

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

    frozen_owner = importlib.import_module("harness.web_extract.admission_correction")
    with ExitStack() as stack:
        stack.enter_context(patch.object(frozen_owner, "verify", verify))
        stack.enter_context(
            patch.object(
                pipeline,
                "access_blocker",
                lambda row: native_account_reason(row) or classifier(row),
            )
        )
        stack.enter_context(patch.object(pipeline, "retained_access_reason", reason))
        stack.enter_context(patch.object(pipeline, "save_json", writer(pipeline.save_json)))
        stack.enter_context(
            patch.object(certification, "save_json", writer(certification.save_json))
        )
        result = invoke()
    verify(run)
    return result
