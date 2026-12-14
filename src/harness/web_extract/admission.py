"""Current admission corrections, retaining the frozen historical verifier unchanged."""

import importlib
import json
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from harness.web_extract import admission_correction as legacy

SCHEMA = legacy.SCHEMA
RECEIPT = legacy.RECEIPT
SOURCE = legacy.SOURCE
NATIVE_QUOTA_ACTION = "retry-native-quota-denial-after-repair"
# The active frozen cohort binds this earlier native supplement from commit 0acfef0f.
FROZEN_NATIVE_OWNER = "0e376927df5a3825f9c3cb118221fcc56abd3a5568ece4074f8f2ac04306f992"
digest = legacy.digest
read = legacy.read
bound = legacy.bound
binding = legacy.binding
write = legacy.write
legacy_verify = legacy.verify


def verify(run, *, manifest=None, completion=None):
    run = Path(run)
    if not (run / RECEIPT).exists():
        return legacy_verify(run, manifest=manifest, completion=completion)
    receipt = read(run / RECEIPT)
    if receipt.get("action") != NATIVE_QUOTA_ACTION:
        return legacy_verify(run, manifest=manifest, completion=completion)
    expected = binding(run, RECEIPT)
    selected = (
        manifest
        if manifest is not None
        else (read(run / "manifest.json") if (run / "manifest.json").exists() else None)
    )
    completions = (
        [completion]
        if completion is not None
        else [
            read(run / name)
            for name in ("measurement.json", "certificate.json")
            if (run / name).exists()
        ]
    )
    if any(
        item.get("admission_correction") != expected
        for item in [selected, *completions]
        if item is not None
    ):
        raise ValueError("Unbound admission-correction supplement")
    return _verify_native_quota(run, receipt, expected, selected, completions)


def run_with_correction(run, pipeline, certification, invoke):
    run = Path(run)
    receipt_binding = verify(run)
    if receipt_binding is None:
        raise ValueError("An explicit prepared admission correction is required")
    if read(run / RECEIPT).get("action") != NATIVE_QUOTA_ACTION:
        return legacy.run_with_correction(run, pipeline, certification, invoke)
    return _run_native_quota(run, pipeline, certification, invoke, receipt_binding)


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
    if (
        bound(run, receipt["implementation"]).read_bytes() != Path(__file__).read_bytes()
        and receipt["implementation"]["sha256"] != FROZEN_NATIVE_OWNER
    ):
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
