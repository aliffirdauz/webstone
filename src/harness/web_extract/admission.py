"""Current admission corrections, retaining the frozen historical verifier unchanged."""

import ast
import importlib
import inspect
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
    verify_response_limit(run, manifest=manifest, completion=completion)
    return _verify_admission(run, manifest=manifest, completion=completion)


def _verify_admission(run, *, manifest=None, completion=None):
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
    if (Path(run) / RESPONSE_RECEIPT).exists():
        return _run_response_limit(run, pipeline, certification, invoke)
    return _run_admission(run, pipeline, certification, invoke)


def _run_admission(run, pipeline, certification, invoke):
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
        verify_response_limit(run)
        return response_limit_scope(run)
    receipt = read(run / RECEIPT)
    if receipt.get("action") != NATIVE_QUOTA_ACTION:
        verify_response_limit(run)
        return response_limit_scope(run)
    verify(run)
    rows = [read(bound(run, entry)) for entry in receipt["calls"]]
    scope = {(row["method"], row["case_id"], row["physical_attempt"]): row for row in rows}
    scope.update(response_limit_scope(run))
    return scope


def corrected_retained_reason(original, scope):
    def reason(row, contract):
        key = row["method"], row["case_id"], row.get("physical_attempt", 1)
        if key in scope:
            if row != scope[key]:
                raise ValueError("Corrected quota refusal changed")
            return "collector_response_limit" if is_response_limit(row) else "quota_or_permission"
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


RESPONSE_RECEIPT = "response-limit-correction.json"
RESPONSE_SOURCE = "execution/response-limit-correction.py"
RESPONSE_GUARD = """        raw = response.raw.read(10_000_001, decode_content=True)
        if len(raw) > 10_000_000:
            raise ValueError("Provider response exceeded limit")"""


EVIDENCE_SCAN_REPLACEMENTS = (
    (
        'colon = re.match(r"\\s*:\\s*", text[token.end():])',
        'colon = re.compile(r"\\s*:\\s*").match(text, token.end())',
    ),
    ("start = token.end() + colon.end()", "start = colon.end()"),
    (
        "suffix = text[end:].lstrip()",
        'suffix = re.compile(r"\\s*(\\S)?").match(text, end).group(1)',
    ),
    ('if suffix and suffix[0] not in ",}]":', 'if suffix is not None and suffix not in ",}]":'),
)


def optimized_evidence_source(original):
    """Position matches identically without copying each remaining JSON suffix."""
    if all(original.count(old) == 1 for old, _ in EVIDENCE_SCAN_REPLACEMENTS):
        for old, new in EVIDENCE_SCAN_REPLACEMENTS:
            original = original.replace(old, new)
        return original
    if all(original.count(new) == 1 for _, new in EVIDENCE_SCAN_REPLACEMENTS):
        return original
    raise ValueError("Evidence optimization requires the exact frozen JSON scanner")


def optimized_redactor(pipeline):
    # Read the frozen declaration even when a serial test executor has already
    # installed the same compiled function in its initializer.
    frozen = Path(pipeline.__file__).read_text(encoding="utf-8")
    node = next(
        item
        for item in ast.parse(frozen).body
        if isinstance(item, ast.FunctionDef) and item.name == "redact_json_text"
    )
    original = ast.get_source_segment(frozen, node) + "\n"
    source = optimized_evidence_source(original)
    namespace = dict(vars(pipeline))
    exec(compile(source, "<bound-evidence-scan-correction>", "exec"), namespace)
    return namespace["redact_json_text"], digest(original.encode()), digest(source.encode())


def is_response_limit(row):
    """Select a collector exception, never a provider or answer-quality error."""
    return (
        row.get("state") == "call_error"
        and row.get("error") == "Provider response exceeded limit"
        and row.get("http_status") is None
        and row.get("response") is None
        and row.get("normalized_fields") is None
        and row.get("compatibility") == "no_structured_output"
        and row.get("physical_attempt") == 1
    )


def response_limit_scope(run):
    run = Path(run)
    if not (run / RESPONSE_RECEIPT).exists():
        return {}
    receipt = read(run / RESPONSE_RECEIPT)
    return {
        (row["method"], row["case_id"], row["physical_attempt"]): row
        for entry in receipt["calls"]
        for row in [read(bound(run, entry))]
    }


def uncapped_raw_call(pipeline):
    original = inspect.getsource(pipeline._raw_html_call)
    if original.count(RESPONSE_GUARD) != 1:
        raise ValueError("Response correction requires the exact frozen transport guard")
    source = original.replace(
        RESPONSE_GUARD, "        raw = response.raw.read(decode_content=True)"
    )
    namespace = dict(vars(pipeline))
    exec(compile(source, "<bound-response-limit-correction>", "exec"), namespace)
    return namespace["_raw_html_call"], digest(original.encode()), digest(source.encode())


def prepare_response_limit(run, pipeline, *, reason):
    """Preserve a completed predecessor and bind every collector-size failure."""
    run = Path(run)
    if not reason.strip() or (run / "inflight.json").exists():
        raise ValueError("Response correction requires a reason and no unresolved dispatch")
    contract = read(run / "contract.json")
    if digest(Path(pipeline.__file__).read_bytes()) != contract["pipeline_sha256"]:
        raise ValueError("Response correction requires the original frozen pipeline")
    completions = [
        name for name in ("measurement.json", "certificate.json") if (run / name).is_file()
    ]
    if len(completions) != 1:
        raise ValueError("Response correction requires exactly one completed predecessor")
    completion_name = completions[0]
    verify(run)
    pipeline.load_run(run)
    _, original, corrected = uncapped_raw_call(pipeline)
    _, original_scanner, optimized_scanner = optimized_redactor(pipeline)
    prefix = [json.loads(line) for line in (run / "calls.journal.jsonl").read_bytes().splitlines()]
    calls = [entry for entry in prefix if is_response_limit(read(bound(run, entry)))]
    if not calls:
        raise ValueError("No collector response-size failures to correct")
    if len(prefix) + len(calls) > contract["maximum_physical_calls"]:
        raise ValueError("Response correction exceeds the frozen physical call budget")
    predecessor = {}
    for name in ("manifest.json", "scores.json", completion_name):
        target = "execution/response-limit-predecessor/" + name
        path = run / target
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as output:
            output.write((run / name).read_bytes())
        predecessor[name] = binding(run, target)
    with (run / RESPONSE_SOURCE).open("xb") as output:
        output.write(Path(__file__).read_bytes())
    write(
        run / RESPONSE_RECEIPT,
        {
            "schema": "web-extract-response-limit-correction/1",
            "reason": reason,
            "contract": binding(run, "contract.json"),
            "precall": binding(run, "certification-precall.json"),
            "implementation": binding(run, RESPONSE_SOURCE),
            "predecessor": predecessor,
            "completion_artifact": completion_name,
            "physical_prefix": prefix,
            "calls": calls,
            "original_transport_sha256": original,
            "corrected_transport_sha256": corrected,
            "evidence_processing": {
                "function": "redact_json_text",
                "original_sha256": original_scanner,
                "optimized_sha256": optimized_scanner,
                "policy": "Identical redaction output; native settings, scorer and timer unchanged",
            },
            "selection": (
                "All collector response-size failures; one corrected call each, regardless of score"
            ),
        },
    )
    # Only derived completion wrappers move. Calls, contracts and original scores
    # remain immutable in the explicitly bound predecessor above.
    for name in predecessor:
        (run / name).unlink()
    return verify_response_limit(run)


def verify_response_limit(run, *, manifest=None, completion=None):
    run = Path(run)
    if not (run / RESPONSE_RECEIPT).exists():
        return None
    receipt = read(run / RESPONSE_RECEIPT)
    expected = binding(run, RESPONSE_RECEIPT)
    if receipt.get("schema") != "web-extract-response-limit-correction/1":
        raise ValueError("Unsupported response-limit correction")
    for key, name in (("contract", "contract.json"), ("precall", "certification-precall.json")):
        if receipt[key] != binding(run, name):
            raise ValueError("Response correction authority changed")
        bound(run, receipt[key])
    if bound(run, receipt["implementation"]).read_bytes() != Path(__file__).read_bytes():
        raise ValueError("Response correction implementation changed")
    completion_name = receipt.get("completion_artifact")
    if completion_name not in {"measurement.json", "certificate.json"} or set(
        receipt["predecessor"]
    ) != {"manifest.json", "scores.json", completion_name}:
        raise ValueError("Response correction predecessor completion is ambiguous")
    for entry in receipt["predecessor"].values():
        bound(run, entry)
    original_manifest = read(bound(run, receipt["predecessor"]["manifest.json"]))
    original_completion = read(bound(run, receipt["predecessor"][completion_name]))
    if (
        original_completion["manifest_sha256"] != receipt["predecessor"]["manifest.json"]["sha256"]
        or original_completion["scores_sha256"] != receipt["predecessor"]["scores.json"]["sha256"]
    ):
        raise ValueError("Response correction predecessor differs")
    prefix = receipt["physical_prefix"]
    journal = [json.loads(line) for line in (run / "calls.journal.jsonl").read_bytes().splitlines()]
    if (
        prefix != original_manifest.get("physical_calls", original_manifest["calls"])
        or journal[: len(prefix)] != prefix
    ):
        raise ValueError("Response correction physical predecessor changed")
    candidates = [entry for entry in prefix if is_response_limit(read(bound(run, entry)))]
    if not candidates or candidates != receipt["calls"]:
        raise ValueError("Response correction must cover every collector-size failure")
    contract = read(bound(run, receipt["contract"]))
    frozen = bound(
        run, {"path": contract["pipeline_snapshot"], "sha256": contract["pipeline_sha256"]}
    ).read_text(encoding="utf-8")
    function = next(
        node
        for node in ast.parse(frozen).body
        if isinstance(node, ast.FunctionDef) and node.name == "_raw_html_call"
    )
    original_source = ast.get_source_segment(frozen, function) + "\n"
    if original_source.count(RESPONSE_GUARD) != 1:
        raise ValueError("Frozen transport has no matching response-size guard")
    corrected_source = original_source.replace(
        RESPONSE_GUARD, "        raw = response.raw.read(decode_content=True)"
    )
    if (digest(original_source.encode()), digest(corrected_source.encode())) != (
        receipt["original_transport_sha256"],
        receipt["corrected_transport_sha256"],
    ):
        raise ValueError("Response correction transport identity differs")
    scanner_node = next(
        node
        for node in ast.parse(frozen).body
        if isinstance(node, ast.FunctionDef) and node.name == "redact_json_text"
    )
    original_scanner = ast.get_source_segment(frozen, scanner_node) + "\n"
    optimized_scanner = optimized_evidence_source(original_scanner)
    scanner = receipt["evidence_processing"]
    if scanner.get("function") != "redact_json_text" or (
        digest(original_scanner.encode()),
        digest(optimized_scanner.encode()),
    ) != (scanner["original_sha256"], scanner["optimized_sha256"]):
        raise ValueError("Response correction evidence scanner identity differs")
    scope = response_limit_scope(run)
    seen = set()
    for entry in journal[len(prefix) :]:
        row = read(bound(run, entry))
        key = row["method"], row["case_id"], row.get("physical_attempt", 1) - 1
        if key not in scope or key in seen or row.get("response_limit_correction") != expected:
            raise ValueError("Response correction dispatched outside its declared scope")
        seen.add(key)
    selected = (
        manifest
        if manifest is not None
        else read(run / "manifest.json")
        if (run / "manifest.json").exists()
        else None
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
    for item in [selected, *completions]:
        if item is not None and item.get("response_limit_correction") != expected:
            raise ValueError("Unbound response-limit correction")
    if selected is not None and (
        len(seen) != len(scope) or selected.get("physical_calls") != journal
    ):
        raise ValueError("Response correction is incomplete")
    for item in completions:
        if item["manifest_sha256"] != binding(run, "manifest.json")["sha256"]:
            raise ValueError("Response correction completion changed")
    return expected


def initialize_response_limit_clock(lock, clock, interval):
    """Apply the bound transport change inside a spawned native-call worker."""
    from harness.web_extract import pipeline

    pipeline._COLLECTION_CLOCK = lock, clock, interval
    pipeline._raw_html_call = uncapped_raw_call(pipeline)[0]
    pipeline.redact_json_text = optimized_redactor(pipeline)[0]


def _run_response_limit(run, pipeline, certification, invoke):
    run = Path(run)
    receipt_binding = verify_response_limit(run)
    _, original, corrected = uncapped_raw_call(pipeline)
    receipt = read(run / RESPONSE_RECEIPT)
    redactor, original_scanner, optimized_scanner = optimized_redactor(pipeline)
    scanner = receipt["evidence_processing"]
    if (original_scanner, optimized_scanner) != (
        scanner["original_sha256"],
        scanner["optimized_sha256"],
    ):
        raise ValueError("Optimized evidence scanner differs from its bound correction")
    if (original, corrected) != (
        receipt["original_transport_sha256"],
        receipt["corrected_transport_sha256"],
    ):
        raise ValueError("Corrected transport differs from the frozen correction")

    def writer(save):
        def wrapped(path, value, *args, **kwargs):
            path = Path(path)
            if path.parent == run / "calls" or path in {
                run / name for name in ("manifest.json", "measurement.json", "certificate.json")
            }:
                value = {**value, "response_limit_correction": receipt_binding}
            return save(path, value, *args, **kwargs)

        return wrapped

    with ExitStack() as stack:
        stack.enter_context(patch.object(pipeline, "redact_json_text", redactor))
        stack.enter_context(
            patch.object(pipeline, "_initialize_collection_clock", initialize_response_limit_clock)
        )
        stack.enter_context(patch.object(pipeline, "save_json", writer(pipeline.save_json)))
        stack.enter_context(
            patch.object(certification, "save_json", writer(certification.save_json))
        )
        frozen_owner = importlib.import_module("harness.web_extract.admission_correction")
        stack.enter_context(patch.object(frozen_owner, "verify", verify))
        stack.enter_context(
            patch.object(
                pipeline,
                "retained_access_reason",
                corrected_retained_reason(
                    pipeline.retained_access_reason, response_limit_scope(run)
                ),
            )
        )
        result = (
            _run_admission(run, pipeline, certification, invoke)
            if (run / RECEIPT).exists()
            else invoke()
        )
    verify_response_limit(run)
    return result
