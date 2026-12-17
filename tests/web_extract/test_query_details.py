"""Case drill-down preserves frozen verdicts and exposes the bound answer evidence."""

from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from harness.web_extract import query_contract, query_details, report
from harness.web_extract.pipeline import (
    digest,
    instruction_schema,
    read_json,
    save_json,
    task_instructions,
)
from tests.web_extract.test_saved_query_evidence import saved_native


@pytest.mark.parametrize("damage", [None, "summary", "population"])
def test_frozen_public_details_retain_views_and_reject_different_scores(detail_report, damage):
    from copy import deepcopy

    output, _, matrix, _, records, receipts, *_ = detail_report
    save_json(output / "data/query-results.json", matrix)
    cid = next(iter(records))
    name = "public-evidence/query-details/" + query_details.case_route(cid) + ".json"
    record = deepcopy(records[cid])
    if damage == "summary":
        method = next(iter(record["methods"]))
        record["methods"][method]["summary"]["accepted"] = not (
            record["methods"][method]["summary"]["accepted"]
        )
        save_json(output / name, record)
        receipts = deepcopy(receipts)
        receipts[0]["published_sha256"] = digest((output / name).read_bytes())
    manifest = {"mode": "query-diagnostic", "public_evidence_views": receipts,
                "files": {relative: digest((output / relative).read_bytes())
                          for relative in ("data/query-results.json", name)}}
    save_json(output / "report-manifest.json", manifest)
    index = {"schema": "web-extract-query-details/1", "published_report": {
        "path": str(output / "report-manifest.json"),
        "sha256": digest((output / "report-manifest.json").read_bytes())}}
    if damage == "population":
        matrix = deepcopy(matrix)
        matrix["cases"][cid]["reference"] = {"changed": True}
    target = output.parent / "retained-public-views"
    if damage:
        with pytest.raises(ValueError, match="differ"):
            query_details.published_details(index, matrix, target)
    else:
        actual, selected = query_details.published_details(index, matrix, target)
        assert actual == records and selected == receipts
        assert (target / name).read_bytes() == (output / name).read_bytes()


@pytest.fixture
def detail_report(tmp_path):
    source, _, home, truth = saved_native(tmp_path)
    cid = next(iter(truth))
    request_path = source / "cases/0001/request.json"
    request = read_json(request_path)
    actual = read_json(source / "cases/0001/answer.json")
    case = {
        **request,
        "page_id": truth[cid]["task"]["page_id"],
        "query_id": truth[cid]["task"]["queries"][0]["id"],
        "reference": truth[cid]["values"],
        "domain": "example.com",
    }
    actual_score = query_contract.score(truth, {cid: actual})
    empty_score = query_contract.score(truth, {cid: None})
    root = tmp_path / "inputs"
    root.mkdir()

    def binding(path):
        return {"path": str(path), "sha256": digest(path.read_bytes())}

    scores_path = root / "scores.json"
    save_json(scores_path, actual_score)
    empty_scores_path = root / "missing-scores.json"
    save_json(empty_scores_path, empty_score)
    call_path = root / "call.json"
    row = {
        "case_id": cid,
        "method": "api",
        "input_sha256": digest(request_path.read_bytes()),
        "response_text": "saved native response",
        "normalized_fields": actual,
        "request": {
            "source_url": request["url"],
            "schema": request["schema"],
            "native_options": {"javascript": True},
        },
        "http_status": 200,
        "elapsed_seconds": 1.5,
        "state": "response_received",
    }
    save_json(call_path, row)
    native_parts = {
        name: binding(source / "cases/0001" / (name + ".json"))
        for name in ("request", "metadata", "completion", "answer")
    }
    common = {
        "run_id": "synthetic-run",
        "scores": binding(scores_path),
        "request_hashes": {cid: digest(request_path.read_bytes())},
    }
    index = {
        "schema": "web-extract-query-details/1",
        "scorer": binding(home / "dataset/evaluate.py"),
        "methods": {
            "api": {**common, "method": "api", "kind": "calls", "calls": {cid: binding(call_path)}},
            "native": {
                **common,
                "method": "native",
                "kind": "native-subagent",
                "cases": {cid: native_parts},
            },
            "missing": {
                **common,
                "method": "missing",
                "kind": "unavailable",
                "scores": binding(empty_scores_path),
                "unavailable_reason": "Original response file is absent.",
            },
        },
    }
    index_path = root / "detail-inputs.json"
    save_json(index_path, index)
    content = root / "content.json"
    model = {"query_details": {"path": index_path.name, "sha256": digest(index_path.read_bytes())}}
    save_json(content, model)
    methods = {}
    for method in index["methods"]:
        score = empty_score if method == "missing" else actual_score
        methods[method] = {
            "results": {
                cid: {
                    "accepted": score["requests"][0]["accepted"],
                    "schema_valid": score["requests"][0]["schema_valid"],
                    "elapsed_seconds": read_json(source / "cases/0001/metadata.json")[
                        "extraction_seconds"
                    ]
                    if method == "native"
                    else 1.5,
                    "http_status": None if method == "native" else 200,
                    "structured": method != "missing",
                    "failure_stage": "provider_response" if method == "missing" else "",
                }
            }
        }
    matrix = {"cases": {cid: case}, "methods": methods}
    labels = {"api": "API", "native": "Native", "missing": "Missing"}
    output = tmp_path / "report"
    records, receipts = query_details.assemble(matrix, model, content, home, output=output)
    (output / "zh").mkdir()
    path = output / "zh" / (query_details.case_route(cid) + ".html")
    page = report.page(
        "zh",
        "results",
        "Synthetic case",
        query_details.case_body(cid, case, records[cid], labels),
        detail=True,
        state="query-diagnostic",
    )
    path.write_text(page, encoding="utf-8")
    return output, path, matrix, labels, records, receipts, model, content, home, call_path


def test_real_api_native_and_missing_detail_sources_preserve_scores(detail_report):
    output, _, matrix, labels, records, receipts, *_ = detail_report
    query_details.check_pages(output, matrix, labels)
    value = next(iter(records.values()))
    assert value["methods"]["api"]["actual"] == value["methods"]["native"]["actual"]
    assert value["methods"]["api"]["replay_matches_saved"]
    assert value["methods"]["missing"]["actual_available"] is False
    assert "diagnostic_replay" not in value["methods"]["missing"]
    assert all(receipt["provider_calls_added"] == 0 for receipt in receipts)


@pytest.mark.parametrize("damage", ["actual", "verdict", "target", "method", "error", "duplicate"])
def test_detail_gate_rejects_wrong_evidence_and_broken_targets(detail_report, damage):
    output, path, matrix, labels, *_ = detail_report
    page = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
    if damage == "duplicate":
        article = page.select_one("[data-query-detail]")
        article.insert_after(BeautifulSoup(str(article), "html.parser"))
    elif damage == "actual":
        page.select_one("[data-query-actual] pre").string = '{"invented":true}'
    elif damage == "verdict":
        page.select_one("[data-query-detail-summary] tbody tr td:nth-child(2)").string = "Wrong"
    elif damage == "target":
        page.select_one("[data-query-detail-summary] a")["href"] = "#missing-target"
    elif damage == "method":
        page.select_one("[data-query-method]").decompose()
    else:
        page.select_one("[data-result-logs]").decompose()
    path.write_text(str(page), encoding="utf-8")
    with pytest.raises(ValueError, match="Query detail|Failed result"):
        query_details.check_pages(output, matrix, labels)


def test_changed_source_file_is_rejected_before_rendering(detail_report):
    output, _, matrix, _, _, _, model, content, home, call = detail_report
    row = read_json(call)
    row["normalized_fields"] = {"invented": True}
    save_json(call, row)
    with pytest.raises(ValueError, match="evidence changed"):
        query_details.assemble(matrix, model, content, home)


def test_changed_saved_score_cannot_be_patched_in_detail_data(detail_report):
    output, _, matrix, labels, *_ = detail_report
    cid = next(iter(matrix["cases"]))
    path = output / "public-evidence/query-details" / (query_details.case_route(cid) + ".json")
    value = read_json(path)
    value["methods"]["api"]["summary"]["accepted"] = False
    save_json(path, value)
    with pytest.raises(ValueError, match="saved result changed"):
        query_details.check_pages(output, matrix, labels)


def test_field_comparison_uses_frozen_text_and_array_equality():
    query = {
        "answer": {"items": [1, 2], "title": "  A  B "},
        "equality": {"paths": {"/items": {"array": "unordered"}}},
    }
    checks = query_details.field_checks(
        vars(query_contract), query, {"items": [2, 1], "title": "A B", "extra": 1}
    )
    assert [row["state"] for row in checks] == ["equal", "equal", "extra"]


@pytest.mark.parametrize("width,theme", [(390, "dark"), (1280, "light")])
def test_detail_browser_navigation_keyboard_and_usable_layout(detail_report, width, theme):
    playwright = pytest.importorskip("playwright.sync_api")
    from harness.reporting.visual import browser_executable, local_report_server
    from harness.web_extract import query_report

    try:
        binary = browser_executable()
    except ValueError:
        pytest.skip("Install Chromium or set WEBSTONE_TEST_BROWSER_BINARY")
    output, path, matrix, labels, records, *_ = detail_report
    cid = next(iter(matrix["cases"]))
    path.write_text(
        report.page(
            "zh",
            "results",
            "Synthetic case",
            query_details.case_body(cid, matrix["cases"][cid], records[cid], labels),
            detail=True,
            state="query-diagnostic",
            sidebar=query_report.SIDEBAR,
        ),
        encoding="utf-8",
    )
    (output / "style.css").write_text(
        report.CSS + query_report.STYLE.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (output / "app.js").write_text(report.JS, encoding="utf-8")
    with local_report_server(output) as origin, playwright.sync_playwright() as engine:
        browser = engine.chromium.launch(executable_path=binary, headless=True)
        try:
            page = browser.new_page(viewport={"width": width, "height": 900}, color_scheme=theme)
            page.goto(origin + "/zh/" + path.name)
            assert page.evaluate("document.documentElement.scrollWidth") <= width + 1
            main_width = page.locator("main").bounding_box()["width"]
            if width < 700:
                assert main_width >= width - 4
                assert page.locator(".page-head").bounding_box()["width"] >= width - 4
                assert page.locator(".query-sidebar").bounding_box()["width"] >= width - 4
            else:
                assert main_width >= 900
            anchor = query_details.method_anchor("native")
            page.locator('[data-query-detail-summary] a[href$="#' + anchor + '"]').click()
            panel = page.locator("#" + anchor)
            playwright.expect(panel).to_have_attribute("open", "")
            control = panel.locator("[data-query-response] summary")
            control.focus()
            page.keyboard.press("Enter")
            playwright.expect(panel.locator("[data-query-response]")).to_have_attribute("open", "")
            page.keyboard.press("Enter")
            playwright.expect(panel.locator("[data-query-response]")).not_to_have_attribute(
                "open", ""
            )
            missing = query_details.method_anchor("missing")
            page.locator('[data-query-detail-summary] a[href$="#' + missing + '"]').click()
            playwright.expect(
                page.locator("#" + missing + " [data-query-evidence-unavailable]")
            ).to_be_visible()
            assert page.locator("#" + missing + " [data-query-actual]").count() == 0
        finally:
            browser.close()


def _refresh_detail_binding(model, content, index, path, item):
    item["sha256"] = digest(path.read_bytes())
    save_json(content.parent / "detail-inputs.json", index)
    model["query_details"]["sha256"] = digest((content.parent / "detail-inputs.json").read_bytes())


def test_native_completion_cannot_be_borrowed_from_another_child(detail_report):
    _, _, matrix, _, _, _, model, content, home, _ = detail_report
    cid = next(iter(matrix["cases"]))
    index = read_json(content.parent / "detail-inputs.json")
    item = index["methods"]["native"]["cases"][cid]["metadata"]
    path = Path(item["path"])
    metadata = read_json(path)
    metadata["subagent_id"] = "a-different-child"
    save_json(path, metadata)
    _refresh_detail_binding(model, content, index, path, item)
    with pytest.raises(ValueError, match="completion identity differs"):
        query_details.assemble(matrix, model, content, home)


def test_public_projection_keeps_private_response_and_saved_score_unchanged(detail_report):
    _, _, matrix, _, _, _, model, content, home, call = detail_report
    cid = next(iter(matrix["cases"]))
    row = read_json(call)
    row["response_text"] = '{"error":"/Users/example/private-run/trace.log"}'
    save_json(call, row)
    index = read_json(content.parent / "detail-inputs.json")
    _refresh_detail_binding(model, content, index, call, index["methods"]["api"]["calls"][cid])
    records, receipts = query_details.assemble(matrix, model, content, home)
    actual = records[cid]["methods"]["api"]
    assert actual["summary"] == matrix["methods"]["api"]["results"][cid]
    assert actual["replay_matches_saved"]
    assert "/Users/example" not in actual["raw_response"]
    assert "/Users/example" in read_json(call)["response_text"]
    assert receipts[0]["redactions"]["local_path"] > 0


def test_reader_summary_preserves_uniform_review_and_collapses_duplicate_evidence(detail_report):
    _, _, matrix, labels, records, *_ = detail_report
    cid = next(iter(records))
    detail = records[cid]
    detail["reference_review"] = {"case_specific_adjudication": None, "contract_conflict": None}
    api = detail["methods"]["api"]
    api["review"] = {
        "protocol": "no_per_result_content_review",
        "coverage": {"status": "duplicate status", "scope": "duplicate scope"},
    }
    api["field_checks"] = [
        {"path": "/same", "state": "equal", "expected": 1, "actual": 1},
        {"path": "/changed", "state": "different", "expected": 2, "actual": 3},
    ]

    def render():
        return BeautifulSoup(
            query_details.case_body(cid, matrix["cases"][cid], detail, labels), "html.parser"
        )

    page = render()
    review = page.select_one("[data-query-reference-review]")
    assert review is not None and not review.select("pre")
    assert "本题没有专项参考答案审查记录" in review.get_text()
    panel = page.select_one('[data-method="api"]')
    assert panel.select_one("[data-query-replay-summary]") is not None
    assert len(panel.select("[data-query-scoring] > pre")) == 2
    assert panel.select_one("[data-query-scoring] details pre") is not None
    assert len(panel.select("[data-query-review] p")) == 1
    assert not panel.select("[data-query-review] pre")
    assert "duplicate" not in panel.select_one("[data-query-review]").get_text()
    same = panel.select_one("[data-query-equal-fields]")
    assert not same.has_attr("open")
    assert "/same" in same.get_text() and "/changed" not in same.get_text()
    assert "/changed" in panel.select_one("[data-query-field-checks]").get_text()
    detail["reference_review"]["case_specific_adjudication"] = "Retained case-specific finding"
    api["replay_matches_saved"] = False
    api["actual"] = None
    api["summary"]["accepted"] = False
    page = render()
    assert (
        "Retained case-specific finding"
        in page.select_one("[data-query-reference-review]").get_text()
    )
    panel = page.select_one('[data-method="api"]')
    assert not panel.select("[data-query-replay-summary]")
    assert len(panel.select("[data-query-scoring] > pre")) == 3
    nodes = list(panel.descendants)
    assert nodes.index(panel.select_one("[data-failure-diagnosis]")) < nodes.index(
        panel.select_one("[data-query-actual]")
    )
    assert nodes.index(panel.select_one("[data-query-null-answer]")) < nodes.index(
        panel.select_one("[data-query-actual]")
    )


@pytest.mark.parametrize("status", ["match", "missing", "warning", "redacted"])
def test_detail_checks_delivered_schema_without_hiding_input_changes(detail_report, status):
    _, _, matrix, _, _, _, model, content, home, call = detail_report
    cid, case = next(iter(matrix["cases"].items()))
    row = read_json(call)
    prompt = task_instructions(home, case)
    if status == "warning":
        prompt = "Different instructions.\n\n" + case["query"]
    if status == "redacted":
        case["schema"]["properties"]["api_key"] = {"type": "string"}
    request = row["request"]
    request["instructions"] = {"text": prompt}
    request["schema"] = instruction_schema(case["schema"], prompt)
    if status == "missing":
        row.pop("request")
    if status == "redacted":
        request["schema"]["properties"]["api_key"] = "[REDACTED]"
    save_json(call, row)
    index = read_json(content.parent / "detail-inputs.json")
    del index["methods"]["native"], matrix["methods"]["native"]
    _refresh_detail_binding(model, content, index, call, index["methods"]["api"]["calls"][cid])
    records, _ = query_details.assemble(matrix, model, content, home)
    result = records[cid]["methods"]["api"]
    assert result["request_status"] == status
    assert result["request_receipt_matches_task"] is {"match": True, "warning": False}.get(status)
    assert result["replay_matches_saved"]


@pytest.mark.parametrize(
    "damage", [None, "input", "score", "source", "duplicate", "omit", "substitute", "manifest"]
)
def test_reviewed_selection_replays_complete_bound_calls(detail_report, damage):
    _, _, matrix, _, _, _, _, content, home, call = detail_report
    truth = read_json(home / "dataset/dataset/ground-truth.json")
    cid = next(iter(truth))
    index = read_json(content.parent / "detail-inputs.json")
    spec = index["methods"]["api"]
    row = read_json(call)
    import json

    answer = row.pop("normalized_fields")
    runtime = {"engine": "crawl4ai", "version": "test"}
    row["method"] = spec["method"] = "crawl4ai-json"
    spec["answer_projection"] = "native-replay"
    row["request"]["native_options"] = {"runtime_identity": runtime}
    row["response_text"] = json.dumps(
        {
            "success": False,
            "data": None,
            "runtime": {} if damage == "source" else runtime,
            "native": {"extracted_content": json.dumps([{**answer, "error": False}])},
        }
    )
    save_json(call, row)
    binding = spec["calls"][cid]
    binding["sha256"] = digest(call.read_bytes())

    def bind(name, value):
        path = call.parent / name
        save_json(path, value)
        return {"path": str(path), "sha256": digest(path.read_bytes())}

    retry = bind("retry.json", {**row, "elapsed_seconds": 2})
    displaced = bind("old.json", {**row, "elapsed_seconds": 3})
    manifest = bind("manifest.json", {"calls": [displaced], "physical_calls": [retry, displaced]})
    receipt = bind(
        "measurement.json", {"method": row["method"], "manifest_sha256": manifest["sha256"]}
    )
    previous = matrix["methods"]["api"]
    previous.update(physical_calls=2, measurement_sha256=receipt["sha256"])
    spec.update(
        original_measurement=receipt, original_manifest=manifest, prior_calls=[retry, displaced]
    )
    if damage == "omit":
        spec["prior_calls"].pop()
    if damage == "substitute":
        spec["prior_calls"][0] = bind("other.json", {**row, "elapsed_seconds": 4})
    if damage == "manifest":
        spec["original_manifest"] = bind("other-manifest.json", {"calls": [retry, binding]})
    if damage == "duplicate":
        spec["prior_calls"].append(binding)
    if damage == "input":
        spec["request_hashes"][cid] = "wrong"
    if damage == "score":
        spec["scores"] = index["methods"]["missing"]["scores"]
    if damage:
        with pytest.raises(
            ValueError, match="input|reproduce|projection|prior call|original call|manifest"
        ):
            query_details.revised_measurement(home, truth, previous, spec)
        return
    result = query_details.revised_measurement(home, truth, previous, spec)
    assert result["results"][cid]["accepted"]
    assert result["physical_calls"] == 3
    assert result["retry_seconds"] == 5
    assert result["revision"]["changed_cases"] == []


@pytest.mark.parametrize(("response", "expected"), [
    ({"error": {"type": "llm_failed"}}, "generation"),
    ({"error": {"type": "fetch_provider_config"}}, "fetch_configuration"),
    ({"result": {"error": {"code": "ERR::ASP::SHIELD_PROTECTION_FAILED"}}}, "challenge"),
    ({"result": {"error": {"code": "ERR::EXTRACTION::DATA_ERROR"}}}, "extraction"),
    ({"result": {"content": "llm_failed"}}, "provider_response"),
])
def test_saved_failure_explanation_keeps_original_stage(response, expected):
    value = {"summary": {"accepted": False, "failure_stage": "provider_response"},
             "actual_available": True, "actual": None, "raw_response": response}
    assert query_details.diagnostic_stage(value) == expected
    assert value["summary"]["failure_stage"] == "provider_response"
    value["summary"]["accepted"] = True
    assert query_details.diagnostic_stage(value) == ""


def test_prompt_in_task_channel_verifies_enriched_schema():
    case = {"url": "https://example.org", "schema": {"properties": {"name": {"type": "string"}}}}
    settings = {"source_url": case["url"], "task_prompt": {"text": "Find the name"},
                "schema": instruction_schema(case["schema"], "Find the name")}
    assert query_details.receipt_status(settings, case, "Find the name") == "match"
    assert query_details.receipt_status(settings, case, "Another question") == "warning"


def test_redacted_schema_does_not_imply_an_exact_receipt_match():
    case = {"url": "https://example.org", "schema": {"properties": {
        "api_key": {"type": "string"}}}}
    settings = {"source_url": case["url"], "task_prompt": {"text": "Find the key"},
                "schema": instruction_schema(case["schema"], "Find the key")}
    view, receipts = query_details.public_tasks({"cases": {"sample": case}})
    public = view["cases"]["sample"]
    assert len(receipts) == 1
    assert query_details.receipt_status(settings, public, "Find the key") == "redacted"
    assert query_details.receipt_status(settings, public, "Wrong request") == "warning"
