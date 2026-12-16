"""Bind frozen query evidence and render one case comparison in the report shell."""

import ast
import copy
from html import escape
from pathlib import Path

from bs4 import BeautifulSoup

from harness.record_io import json_bytes, json_dumps, parse_utf8_json
from harness.web_extract import report
from harness.web_extract.pipeline import (
    decoded_response,
    digest,
    instruction_schema,
    native_failure_stage,
    read_json,
    record_instructions,
    redact,
    save_json,
    task_instructions,
)


def case_route(cid):
    return "case-" + digest(cid.encode())[:20]


def method_anchor(method):
    return "method-" + digest(method.encode())[:16]


def read_bound(binding, cache):
    path = Path(binding["path"])
    if path.is_symlink() or any(parent.is_symlink() for parent in path.parents):
        raise ValueError("Symlink query detail evidence")
    key = (str(path), binding["sha256"])
    if key not in cache:
        raw = path.read_bytes()
        if digest(raw) != binding["sha256"]:
            raise ValueError("Query detail evidence changed: " + path.name)
        cache[key] = (
            raw,
            ast.literal_eval(raw.decode())
            if binding.get("format") == "python-literal"
            else parse_utf8_json(raw, preserve_decimal=True),
        )
    raw, value = cache[key]
    for part in binding.get("selector", []):
        value = value[part]
    return raw, value


def input_authorities(model, content):
    binding = model.get("query_details")
    if not binding:
        return ()
    path = content.parent / binding["path"]
    if Path(binding["path"]).is_absolute() or ".." in Path(binding["path"]).parts:
        raise ValueError("Query detail index must be beside the external content")
    _, index = read_bound({"path": str(path), "sha256": binding["sha256"]}, {})
    paths = [path]
    if index.get("published_report"):
        source = index["published_report"]
        _, manifest = read_bound(source, {})
        root = Path(source["path"]).parent
        paths.extend(root / name for name in manifest["files"]
                     if name == "data/query-results.json"
                     or name.startswith("public-evidence/query-details/"))

    def visit(node):
        if isinstance(node, dict):
            if "path" in node and "sha256" in node:
                paths.append(Path(node["path"]))
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    visit(index)
    return tuple(dict.fromkeys(paths))


TASK_VIEWS = "public-evidence/query-tasks/"


def public_tasks(matrix, *, output=None):
    """Project sensitive task fields only after verification of the original measurements."""
    from harness.reporting.publication_privacy import project_evidence_view

    cases, receipts = {}, []
    for cid, original in matrix["cases"].items():
        case = cases[cid] = dict(original)
        for key in ("query", "schema", "reference"):
            if key not in original:
                continue
            raw = json_dumps(original[key], ensure_ascii=False).encode()
            if not report.public_risk(raw):
                continue
            name = TASK_VIEWS + case_route(cid) + "-" + key + ".json"
            view, receipt = project_evidence_view(
                name, raw, role="diagnostic_log", content_format="json",
                host_names=report.publication_host_names(),
            )
            if report.public_risk(view):
                raise ValueError("Unsafe query task field")
            case[key] = parse_utf8_json(view, preserve_decimal=True)
            case.setdefault("task_view_hashes", {})[key] = receipt["original_sha256"]
            receipts.append(receipt)
            if output is not None:
                path = output / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(view)
    return {**matrix, "cases": cases}, receipts


def published_details(index, matrix, output):
    """Reuse a frozen report's public views without reprocessing its private originals."""
    binding = index["published_report"]
    cache = {}
    _, manifest = read_bound(binding, cache)
    if (index.get("schema") != "web-extract-query-details/1"
            or manifest.get("mode") != "query-diagnostic"):
        raise ValueError("Published query details require a frozen query report")
    root = Path(binding["path"]).parent

    def verified(name):
        if Path(name).is_absolute() or ".." in Path(name).parts:
            raise ValueError("Unsafe published query detail path")
        return read_bound({"path": str(root / name), "sha256": manifest["files"][name]}, cache)

    _, previous = verified("data/query-results.json")
    if previous["cases"] != matrix["cases"]:
        # A published projection must still bind the exact original task fields.
        matrix, _ = public_tasks(matrix)
    if any(previous[key] != matrix[key] for key in ("cases", "methods")):
        raise ValueError("Published query detail population or scores differ")
    receipts = {r["path"]: r for r in manifest["public_evidence_views"]
                if r["path"].startswith("public-evidence/query-details/")}
    records, selected = {}, []
    for cid in matrix["cases"]:
        name = "public-evidence/query-details/" + case_route(cid) + ".json"
        raw, record = verified(name)
        receipt = receipts[name]
        if (record["case_id"] != cid or set(record["methods"]) != set(matrix["methods"])
                or receipt["published_sha256"] != digest(raw)
                or any(record["methods"][method]["summary"] != value["results"][cid]
                       for method, value in matrix["methods"].items())):
            raise ValueError("Published query detail identity or verdict differs")
        records[cid] = record
        selected.append(receipt)
        if output is not None:
            path = output / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
    return records, selected


def _source(binding, kind):
    return {"kind": kind, "sha256": binding["sha256"]}


def _scores(spec, cache):
    _, value = read_bound(spec["scores"], cache)
    rows = {row["case_id"]: row for row in value["queries"]}
    if len(rows) != len(value["queries"]):
        raise ValueError("Duplicate saved query scoring rows")
    return rows


def _audit(index, cache):
    if not index.get("audit"):
        return {}
    _, rows = read_bound(index["audit"], cache)
    return {row["case_id"]: row for row in rows}


def _answer(cid, spec, cache):
    binding = spec["calls"][cid]
    _, row = read_bound(binding, cache)
    if row["case_id"] != cid or row["method"] != spec["method"]:
        raise ValueError("Query detail call identity differs")
    if row["input_sha256"] != spec["request_hashes"][cid]:
        raise ValueError("Query detail input binding differs")
    sources = [_source(binding, "original_call")]
    projection = spec.get("answer_projection", "stored")
    if projection in {"native", "native-replay"}:
        from harness.web_extract.queries import scored_prediction

        actual = scored_prediction(row, {})
        if projection == "native-replay" and actual is None:
            actual = _replay_record(row)
            if actual is not None:
                sources.append(_source(binding, "offline_projection"))
    elif projection == "stored":
        actual = row.get("normalized_fields")
    else:
        raise ValueError("Unknown query answer projection")
    return row, actual, sources


def _replay_record(row):
    """Only decode the engine's own output, never a diagnostic or an intermediate model call."""
    from harness.web_extract.pipeline import METHODS
    from harness.web_extract.query_contract import strict_json
    from harness.web_extract.self_hosted import ENGINES

    method = METHODS.get(row["method"])
    if not method.self_hosted or row.get("http_status") != 200:
        return None
    project = ENGINES.get(method.engine).project_record
    if project is None:
        return None
    request = row["request"]
    payload = strict_json(row["response_text"])
    runtime = request["native_options"]["runtime_identity"]
    if (
        payload.get("success") is not False
        or payload.get("data") is not None
        or payload.get("runtime") != runtime
        or runtime.get("engine") != method.engine
    ):
        return None
    raw = (payload.get("native") or {}).get("extracted_content")
    if not isinstance(raw, str):
        return None
    try:
        record = strict_json(raw)
    except ValueError:
        return None
    return project(record, request["schema"])


def revised_measurement(home, truth, previous, spec):
    """Replay a complete hash-bound selection with the retained evaluator before rendering."""
    import runpy

    if set(spec["calls"]) != set(truth):
        raise ValueError("Revised selection must cover the complete query population")
    cache, predictions, results = {}, {}, {}
    for cid in truth:
        row, predictions[cid], _ = _answer(cid, spec, cache)
        request = home / "dataset/requests" / (cid + ".json")
        if row["input_sha256"] != digest(request.read_bytes()):
            raise ValueError("Revised request differs from the frozen input")
        results[cid] = {
            "http_status": row.get("http_status"),
            "elapsed_seconds": row["elapsed_seconds"],
            "structured": row.get("compatibility") == "structured_output",
            "failure_stage": report.failure_stage(row),
        }
    raw, _ = read_bound(spec["scores"], cache)
    saved = parse_utf8_json(raw)
    for key in spec["scores"].get("selector", []):
        saved = saved[key]
    replay = runpy.run_path(str(home / "dataset/evaluate.py"))["score"](truth, predictions)
    if replay != saved:
        raise ValueError("Revised query scores do not reproduce")
    original = previous["results"]
    for item in replay["requests"]:
        results[item["id"]].update(accepted=item["accepted"], schema_valid=item["schema_valid"])
    # Anchor the original inventory in the saved measurement, independently of
    # the revised selection. A replacement must not hide a displaced call or retry.
    measurement = spec.get("original_measurement", {})
    manifest = spec.get("original_manifest", {})
    if not measurement or measurement["sha256"] != previous["measurement_sha256"]:
        raise ValueError("Original measurement binding differs")
    _, receipt = read_bound(measurement, cache)
    if (
        receipt["method"] != spec["method"]
        or not manifest
        or manifest["sha256"] != receipt["manifest_sha256"]
    ):
        raise ValueError("Original call manifest binding differs")
    _, inventory = read_bound(manifest, cache)
    attempts = inventory.get("physical_calls", inventory["calls"])
    required = {item["sha256"] for item in attempts}
    extras = []
    seen = {item["sha256"] for item in spec["calls"].values()}
    if len(seen) != len(results):
        raise ValueError("Duplicate selected call in revised query evidence")
    for binding in spec["prior_calls"]:
        _, row = read_bound(binding, cache)
        cid = row["case_id"]
        if (
            row["method"] != spec["method"]
            or cid not in truth
            or row["input_sha256"] != spec["request_hashes"][cid]
            or binding["sha256"] in seen
        ):
            raise ValueError("Invalid prior call in revised query evidence")
        seen.add(binding["sha256"])
        extras.append(row["elapsed_seconds"])
    if (
        len(required) != len(attempts)
        or len(required) != previous["physical_calls"]
        or not required <= seen
    ):
        raise ValueError("Incomplete original call inventory in revised query evidence")
    return {
        **previous,
        "results": results,
        "page_all_correct": replay["page_all_correct"],
        "measurement_sha256": spec["scores"]["sha256"],
        "physical_calls": len(seen),
        "retry_seconds": sum(extras),
        "revision": {
            "previous_accepted": sum(r["accepted"] for r in original.values()),
            "changed_cases": [
                cid for cid in truth if results[cid]["accepted"] != original[cid]["accepted"]
            ],
        },
    }


def receipt_status(request, case, expected_prompt):
    if not request.get("source_url") or not request.get("schema"):
        return "missing"
    prompts = [
        (request.get("instructions") or {}).get("text"),
        (request.get("task_prompt") or {}).get("text"),
    ]
    if request["source_url"] != case["url"] or any(
        prompt is not None and prompt != expected_prompt for prompt in prompts
    ):
        return "warning"
    # A public schema projection may replace a complete property with text.
    # Only the private task can establish an exact match in that case.
    if "schema" in case.get("task_view_hashes", {}):
        return "redacted"
    expected = instruction_schema(case["schema"], expected_prompt if any(prompts) else None)
    if request["schema"] == expected:
        return "match"
    return "redacted" if request["schema"] == redact(expected) else "warning"


def _call_evidence(cid, spec, case, cache, expected_prompt):
    if not spec["calls"].get(cid):
        return None
    row, actual, sources = _answer(cid, spec, cache)
    request = row.get("request", {})
    request_status = receipt_status(request, case, expected_prompt)
    return {
        "actual_available": True,
        "actual": actual,
        "stored_projection": row.get("normalized_fields"),
        "errors": report.native_error(row),
        "request_receipt_matches_task": {"match": True, "warning": False}.get(request_status),
        "request_status": request_status,
        "raw_response": row.get("response_text", row.get("response")),
        "call": {
            key: row.get(key)
            for key in (
                "case_id",
                "method",
                "physical_attempt",
                "started_at",
                "finished_at",
                "elapsed_seconds",
                "state",
                "http_status",
                "schema_errors",
                "provider_usage",
            )
        },
        "settings": {
            key: request.get(key)
            for key in (
                "native_options",
                "source_media_type",
                "instructions",
                "standalone_prompt",
                "task_prompt",
                "source_url",
                "schema",
            )
            if request.get(key) is not None
        },
        "sources": sources,
    }


def _native_evidence(cid, spec, case, cache, evaluator):
    binding = spec["cases"][cid]
    request_raw, request = read_bound(binding["request"], cache)
    if request != {key: case[key] for key in ("url", "query", "schema")}:
        raise ValueError("Native detail request differs")
    _, completion = read_bound(binding["completion"], cache)
    _, metadata = read_bound(binding["metadata"], cache)
    if metadata["case_id"] != cid or metadata["subagent_id"] != completion["child_id"]:
        raise ValueError("Native detail completion identity differs")
    text = None
    sources = [_source(binding[key], key) for key in ("request", "completion", "metadata")]
    if completion["answer_saved"]:
        if completion["child_turn"]["status"] != "completed":
            raise ValueError("Native detail answer was not a final completion")
        answer = binding["answer"]
        path = Path(answer["path"])
        raw = path.read_bytes()
        if (
            path.is_symlink()
            or any(parent.is_symlink() for parent in path.parents)
            or digest(raw) != answer["sha256"]
            or digest(raw) != completion["answer_sha256"]
        ):
            raise ValueError("Native detail answer changed")
        text = raw.decode()
        sources.append(_source(answer, "original_final_answer"))
    try:
        actual = evaluator["strict_json"](text) if text is not None else None
    except (ValueError, TypeError):
        actual = None
    return {
        "actual_available": True,
        "actual": actual,
        "stored_projection": actual,
        "raw_response": text,
        "errors": completion["child_turn"].get("error"),
        "call": {
            "case_id": cid,
            "method": spec["method"],
            "state": completion["child_turn"]["status"],
            "elapsed_seconds": metadata["extraction_seconds"],
            "call_id": metadata.get("subagent_id"),
            "http_status": None,
        },
        "settings": {"model": metadata["model"], "reasoning_effort": metadata["reasoning_effort"]},
        "sources": sources,
    }


def _review(audit, method, summary):
    case_result = audit.get("results", {}).get(method, {})
    return {
        "coverage": summary,
        "content_assessment": case_result.get("content_assessment"),
        "diagnosis": case_result.get("diagnosis"),
        "native_error_excerpt": case_result.get("native_error_excerpt"),
        "protocol": "known_verdict_evidence_audit"
        if case_result
        else "no_per_result_content_review",
    }


def assemble(matrix, model, content, home, *, output=None):
    """Build evidence views from bound sources without updating any saved score."""
    binding = model.get("query_details")
    if not binding:
        return None, []
    index_path = content.parent / binding["path"]
    if Path(binding["path"]).is_absolute() or ".." in Path(binding["path"]).parts:
        raise ValueError("Unsafe query detail index")
    cache = {}
    _, index = read_bound({"path": str(index_path), "sha256": binding["sha256"]}, cache)
    if index.get("published_report"):
        return published_details(index, matrix, output)
    if index.get("schema") != "web-extract-query-details/1" or set(index["methods"]) != set(
        matrix["methods"]
    ):
        raise ValueError("Query details must bind every report participant")
    scorer_path = Path(index["scorer"]["path"])
    if scorer_path.is_symlink() or any(parent.is_symlink() for parent in scorer_path.parents):
        raise ValueError("Symlink historical detail scorer")
    scorer_raw = scorer_path.read_bytes()
    if (
        digest(scorer_raw) != index["scorer"]["sha256"]
        or scorer_raw != (home / "dataset/evaluate.py").read_bytes()
    ):
        raise ValueError("Historical query detail scorer changed")
    evaluator = {"__name__": "frozen_query_detail_evaluator"}
    exec(compile(scorer_raw, str(scorer_path), "exec"), evaluator)
    truth = read_json(home / "dataset/dataset/ground-truth.json")
    audits = _audit(index, cache)
    score_rows = {method: _scores(spec, cache) for method, spec in index["methods"].items()}
    if any(set(rows) != set(matrix["cases"]) for rows in score_rows.values()):
        raise ValueError("Query detail scoring population differs")
    shared = record_instructions(home)
    records, receipts = {}, []
    for cid, case in matrix["cases"].items():
        expected_prompt = task_instructions(home, case, shared=shared)
        record = {
            "schema": "web-extract-query-detail/1",
            "case_id": cid,
            "methods": {},
            "reference_review": {
                key: audits.get(cid, {}).get("reference_review", {}).get(key)
                for key in ("case_specific_adjudication", "contract_conflict", "boundary_proposal")
            },
            "finding_ids": audits.get(cid, {}).get("finding_ids", []),
        }
        for method, frozen in matrix["methods"].items():
            spec = index["methods"][method]
            request_path = home / "dataset/requests" / (cid + ".json")
            if spec["request_hashes"][cid] != digest(request_path.read_bytes()):
                raise ValueError("Query detail request identity differs from frozen task")
            saved = frozen["results"][cid]
            score = score_rows[method][cid]
            if (
                score["accepted"] != saved["accepted"]
                or score["schema_valid"] != saved["schema_valid"]
            ):
                raise ValueError("Query detail score differs from the published result")
            kind = spec["kind"]
            if kind not in {"calls", "native-subagent", "unavailable"}:
                raise ValueError("Unknown query detail source kind")
            details = None
            if kind == "calls":
                details = _call_evidence(cid, spec, case, cache, expected_prompt)
            elif kind == "native-subagent":
                details = _native_evidence(cid, spec, case, cache, evaluator)
            if details is None:
                if not spec.get("unavailable_reason"):
                    raise ValueError("Missing query detail evidence needs an explicit reason")
                details = {
                    "actual_available": False,
                    "actual": None,
                    "evidence_unavailable": spec["unavailable_reason"],
                    "sources": [],
                }
            if details["actual_available"]:
                for key in ("elapsed_seconds", "http_status"):
                    if details["call"].get(key) != saved.get(key):
                        raise ValueError("Query detail execution receipt differs from saved result")
                replay = evaluator["validate_query"](
                    truth[cid]["task"]["queries"][0], details["actual"]
                )
                details["diagnostic_replay"] = replay
                details["replay_matches_saved"] = all(
                    replay[key] == score[key]
                    for key in ("accepted", "schema_valid", "content_equal")
                )
                details["field_checks"] = field_checks(
                    evaluator, truth[cid]["task"]["queries"][0], details["actual"]
                )
            details.update(
                summary=copy.deepcopy(saved),
                scoring=score,
                equality=truth[cid]["task"]["queries"][0].get("equality", {}),
                scorer_sha256=index["scorer"]["sha256"],
                review=_review(
                    audits.get(cid, {}),
                    spec.get("audit_method", method),
                    model.get("result_reviews", {}).get(method),
                ),
                run_id=spec["run_id"],
            )
            details["sources"].append(_source(spec["scores"], "saved_scoring"))
            if index.get("audit") and spec.get("audit_method", method) in audits.get(cid, {}).get(
                "results", {}
            ):
                details["sources"].append(_source(index["audit"], "saved_review"))
            record["methods"][method] = details
        name = "public-evidence/query-details/" + case_route(cid) + ".json"
        private = json_bytes(record)
        public, receipt = report.project_evidence_view(
            name,
            private,
            role="native_response",
            host_names=report.publication_host_names(),
            content_format="json",
        )
        records[cid] = parse_utf8_json(public, preserve_decimal=True)
        receipts.append(receipt)
        if output is not None:
            path = output / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(public)
            # Preserve the precise pre-projection view outside the distributable tree.
            private_path = content.parent / "private-detail-views" / (case_route(cid) + ".json")
            save_json(private_path, record)
    return records, receipts


def field_checks(evaluator, query, actual):
    expected = query["answer"]
    if not isinstance(expected, dict) or not isinstance(actual, dict):
        return [
            {
                "path": "",
                "state": "equal"
                if evaluator["canonical"](expected, query.get("equality"))
                == evaluator["canonical"](actual, query.get("equality"))
                else "different",
                "expected": expected,
                "actual": actual,
            }
        ]
    result = []
    for key in dict.fromkeys([*expected, *actual]):
        path = "/" + key.replace("~", "~0").replace("/", "~1")
        state = (
            "missing"
            if key not in actual
            else "extra"
            if key not in expected
            else "equal"
            if evaluator["canonical"](expected[key], query.get("equality"), path)
            == evaluator["canonical"](actual[key], query.get("equality"), path)
            else "different"
        )
        result.append(
            {"path": path, "state": state, "expected": expected.get(key), "actual": actual.get(key)}
        )
    return result


def _json(value):
    return "<pre>" + escape(json_dumps(value, ensure_ascii=False, indent=2)) + "</pre>"


def _disclosure(label, body, *, attrs=""):
    return "<details " + attrs + "><summary>" + escape(label) + "</summary>" + body + "</details>"


def diagnostic_stage(value):
    """Explain a saved failure without replacing its score or historical stage."""
    summary = value["summary"]
    if summary["accepted"]:
        return ""
    if not value["actual_available"]:
        return "unspecified"
    if value["actual"] is not None:
        if not value["scoring"]["schema_valid"]:
            return "invalid_structure"
        if isinstance(value["actual"], dict) and all(
            item in (None, "", [], {}) for item in value["actual"].values()
        ):
            return "empty_values"
        if any(check["state"] == "equal" for check in value.get("field_checks", [])):
            return "partial_fields"
        return "fields"
    raw = value.get("raw_response")
    payload = decoded_response(raw) if isinstance(raw, str) else raw
    reason = native_failure_stage({"response": payload})
    if reason:
        return reason
    if isinstance(payload, dict) and payload.get("raw") and payload.get("json") is None:
        return "invalid_json"
    return summary.get("failure_stage") or "unspecified"


def case_body(cid, case, detail, labels, *, instructions=None):
    """Use native disclosures for long evidence while keeping one result summary."""
    from harness.web_extract.messages import message

    def text(key, **values):
        return message("query_detail_" + key, "zh", **values)

    task = (
        "<section data-query-task><h2>"
        + text("task")
        + "</h2><p><code>"
        + escape(cid)
        + "</code> · "
        + escape(case["query_id"])
        + '</p><p><a href="'
        + escape(case["url"], quote=True)
        + '">'
        + escape(case["url"])
        + "</a></p><p data-task-query>"
        + escape(case["query"])
        + "</p>"
        + _disclosure(text("schema"), _json(case["schema"]), attrs="data-task-schema")
        + _disclosure(text("reference"), _json(case["reference"]), attrs="data-task-reference")
        + "</section>"
    )
    reference_review = detail.get("reference_review") or {}
    task += _disclosure(
        text("reference_review"),
        _json(reference_review)
        if any(item is not None for item in reference_review.values())
        else "<p>" + text("reference_review_empty") + "</p>",
        attrs="data-query-reference-review",
    )
    summary_rows = []
    for method, label in labels.items():
        value = detail["methods"][method]
        result = value["summary"]
        summary_rows.append(
            [
                '<a href="'
                + case_route(cid)
                + ".html#"
                + method_anchor(method)
                + '">'
                + escape(label)
                + "</a>",
                text("pass" if result["accepted"] else "fail"),
                "—" if result["elapsed_seconds"] is None else f"{result['elapsed_seconds']:.3f}",
                text("available" if value["actual_available"] else "unavailable"),
            ]
        )
    summary = (
        "<section data-query-detail-summary><h2>"
        + text("comparison")
        + "</h2>"
        + report.table(text("summary_headers"), summary_rows)
        + "</section>"
    )
    sections = []
    opening = next(
        (
            method
            for method in labels
            if not detail["methods"][method]["summary"]["accepted"]
            and detail["methods"][method]["actual_available"]
        ),
        next(iter(labels)),
    )
    for method, label in labels.items():
        value = detail["methods"][method]
        body = (
            "<p data-query-run>"
            + text("run")
            + ": <code>"
            + escape(value["run_id"])
            + "</code></p>"
        )
        score = value["scoring"]
        body += (
            "<p data-query-verdict-explanation>"
            + text(
                "score_explanation",
                schema=text("valid" if score["schema_valid"] else "invalid"),
                content=text("equal" if score["content_equal"] else "different"),
            )
            + "</p>"
        )
        if not value["summary"]["accepted"]:
            stage = diagnostic_stage(value)
            stage_label = (
                report.STAGES[stage][0]
                if stage in report.STAGES
                else text(
                    "stage_" + stage
                    if stage
                    in {"content_or_runtime", "content_or_schema", "invalid_json", "timeout",
                        "challenge", "extraction", "generation", "unsupported_media", "quota",
                        "fetch_configuration", "partial_fields", "invalid_structure",
                        "empty_values", "target_restricted"}
                    else "stage_unspecified"
                )
            )
            body += "<p data-failure-diagnosis>" + escape(stage_label) + "</p>"
            logs = (
                '<pre data-kind="error">'
                + escape(json_dumps(value["errors"], ensure_ascii=False, indent=2))
                + "</pre>"
                if value.get("errors")
                else "<p data-log-unavailable>" + text("logs_unavailable") + "</p>"
            )
            body += _disclosure(text("errors"), logs, attrs="data-result-logs")
        if value["actual_available"] and value["actual"] is None:
            body += "<p data-query-null-answer>" + text("null_answer") + "</p>"
        if value["actual_available"]:
            body += (
                "<h3>"
                + text("actual")
                + "</h3><div data-query-actual>"
                + _json(value["actual"])
                + "</div>"
            )
            checks = value["field_checks"]
            different_rows = []
            equal_rows = []
            for row in checks:
                cells = [
                    escape(row["path"] or "/"),
                    text(row["state"]),
                    _disclosure(text("reference"), _json(row["expected"])),
                    _disclosure(text("actual"), _json(row["actual"])),
                ]
                (equal_rows if row["state"] == "equal" else different_rows).append(cells)
            body += "<h3>" + text("field_comparison") + "</h3>"
            if different_rows:
                body += report.table(
                    text("field_headers"), different_rows, attrs="data-query-field-checks"
                )
            else:
                body += "<p>" + text("fields_match") + "</p>"
            if equal_rows:
                body += _disclosure(
                    text("equal_fields", count=len(equal_rows)),
                    report.table(
                        text("field_headers"), equal_rows, attrs="data-query-field-checks"
                    ),
                    attrs="data-query-equal-fields",
                )
            status = value.get("request_status")
            if status is None and instructions and (value.get("settings") or {}).get("schema"):
                expected = task_instructions(None, case, shared=instructions)
                status = receipt_status(value["settings"], case, expected)
                if status == "match" and value.get("request_receipt_matches_task") is False:
                    body += "<p data-query-receipt-verified>" + text("receipt_verified") + "</p>"
            if status and status != "match":
                body += "<p data-query-request-warning>" + text("request_" + status) + "</p>"
            if value.get("stored_projection") != value["actual"]:
                body += _disclosure(
                    text("stored_projection"), _json(value.get("stored_projection"))
                )
            body += _disclosure(
                text("call_settings"),
                _json(value.get("settings", {})) + _json(value.get("call", {})),
                attrs="data-query-call",
            )
            raw_response = value.get("raw_response")
            raw_html = (
                "<pre>" + escape(raw_response) + "</pre>"
                if isinstance(raw_response, str)
                else _json(raw_response)
            )
            body += _disclosure(text("raw_response"), raw_html, attrs="data-query-response")
            if not value["replay_matches_saved"]:
                body += "<p data-query-replay-warning>" + text("replay_warning") + "</p>"
        else:
            body += (
                "<p data-query-evidence-unavailable>"
                + text("missing_response")
                + "</p><p>"
                + escape(value["evidence_unavailable"])
                + "</p>"
            )
        body += _disclosure(
            text("scoring"),
            _json(value["scoring"])
            + "<h3>"
            + text("equality")
            + "</h3>"
            + _json(value["equality"])
            + (
                "<p data-query-replay-summary>"
                + text("replay_matches")
                + "</p>"
                + _disclosure(text("replay_record"), _json(value["diagnostic_replay"]))
                if value.get("diagnostic_replay") and value["replay_matches_saved"]
                else _json(value["diagnostic_replay"])
                if value.get("diagnostic_replay")
                else ""
            ),
            attrs="data-query-scoring",
        )
        review = value["review"]
        coverage = review.get("coverage") or {}
        if review["protocol"] == "no_per_result_content_review":
            review_body = "<p>" + text("content_review_unavailable") + "</p>"
        else:
            review_body = "<p>" + escape(coverage.get("status", text("unavailable"))) + "</p>"
            for key in ("scope", "remaining"):
                if coverage.get(key):
                    review_body += "<p>" + escape(coverage[key]) + "</p>"
            review_body += _json(
                {
                    key: item
                    for key, item in review.items()
                    if key != "coverage" and item is not None
                }
            )
        body += _disclosure(text("review"), review_body, attrs="data-query-review")
        body += _disclosure(
            text("sources"),
            _json(value["sources"])
            + "<p>"
            + text("scorer")
            + ": <code>"
            + value["scorer_sha256"]
            + "</code></p>",
            attrs="data-query-provenance",
        )
        sections.append(
            '<details data-result-panel data-query-method data-report-detail="'
            + ("passed" if value["summary"]["accepted"] else "failed")
            + '" id="'
            + method_anchor(method)
            + '" data-method="'
            + escape(method, quote=True)
            + '"'
            + (" open" if method == opening else "")
            + "><summary data-result-summary>"
            + escape(label)
            + " · "
            + text("pass" if value["summary"]["accepted"] else "fail")
            + "</summary>"
            + body
            + "</details>"
        )
    return (
        '<article data-query-detail data-case="'
        + escape(cid, quote=True)
        + '"><p><a href="results.html">'
        + text("back")
        + "</a></p>"
        + task
        + summary
        + "".join(sections)
        + '<p><a data-query-evidence-download href="../public-evidence/query-details/'
        + case_route(cid)
        + '.json">'
        + text("download")
        + "</a></p>"
        + '<p class="query-detail-note">'
        + text("privacy")
        + "</p></article>"
    )


def check_pages(output, matrix, labels):
    """Compare evidence-bearing content, not only route counts and file hashes."""
    from harness.web_extract.messages import message

    for cid, case in matrix["cases"].items():
        data_path = output / ("public-evidence/query-details/" + case_route(cid) + ".json")
        value = read_json(data_path)
        if value["case_id"] != cid or set(value["methods"]) != set(labels):
            raise ValueError("Query detail case or method population differs")
        for method in labels:
            if value["methods"][method]["summary"] != matrix["methods"][method]["results"][cid]:
                raise ValueError("Query detail saved result changed")
            item = value["methods"][method]
            if not item["actual_available"] and not item.get("evidence_unavailable"):
                raise ValueError("Query detail missing evidence is unlabeled")
        page = BeautifulSoup(
            (output / "zh" / (case_route(cid) + ".html")).read_text(encoding="utf-8"), "html.parser"
        )
        expected = BeautifulSoup(
            report.page(
                "zh",
                "results",
                message("query_detail_title", "zh", query=case["query_id"]),
                case_body(cid, case, value, labels, instructions=matrix.get("instructions")),
                detail=True,
                state="query-diagnostic",
            ),
            "html.parser",
        )
        from harness.reporting.presentation import check_presentation

        check_presentation(page)
        # The shared shell rewrites anchors relative to the logical route.
        if page.select("[data-query-detail]") != expected.select("[data-query-detail]"):
            raise ValueError("Query detail evidence, verdict or target differs")
