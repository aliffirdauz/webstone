"""Shared evidence and source boundaries behind the joint extraction audit."""

import base64
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from harness.web_extract import pipeline, queries

REGISTRY = Path(__file__).parents[2] / "src/harness/benchmarks/scoring-regressions.json"
CONTROLS = json.loads(REGISTRY.read_text(encoding="utf-8"))["web_extract"]
GROUPS = (
    "literal-code-whitespace",
    "explicit-output-spans",
    "named-source-records",
    "locale-bound-source",
)


@pytest.mark.parametrize("unit", ["query", "page"])
@pytest.mark.parametrize(
    "control", [c for group in GROUPS for c in CONTROLS[group]], ids=lambda c: c["id"]
)
def test_revision_controls_use_the_public_task_predicate(unit, control):
    query = control["query"]
    prediction = control["prediction"]
    if unit == "page":
        prediction = {query["id"]: prediction}
    truth = {"case": {"task": {"unit": unit, "page_id": "synthetic", "queries": [query]}}}
    result = queries.score(truth, {"case": prediction})
    assert result["requests"][0]["accepted"] is control["expected"]
    assert result["queries"][0]["accepted"] is control["expected"]


@pytest.mark.parametrize("status", [200, 202, 401, 403, 429, 521, None])
@pytest.mark.parametrize("actual", [{"value": "requested text"}, {"value": "wrong text"}])
def test_origin_status_does_not_remove_a_native_answer_or_make_it_pass(status, actual):
    query = {
        "id": "field",
        "schema": {
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "required": ["value"],
            "additionalProperties": False,
        },
        "answer": {"value": "requested text"},
    }
    payload = {"statusCode": status, "content": actual}
    row = {"method": "browserbase-json", "response": payload}
    prediction = queries.scored_prediction(row, {})
    assert prediction == actual
    result = queries.score(
        {"case": {"task": {"unit": "query", "page_id": "page", "queries": [query]}}},
        {"case": prediction},
    )
    assert result["requests"][0]["accepted"] is (actual == query["answer"])
    assert payload["statusCode"] == status


@pytest.mark.parametrize("retain", [False, True])
def test_firecrawl_source_retention_is_explicit_and_does_not_replace_json(monkeypatch, retain):
    from harness.http_client import HttpResponse

    monkeypatch.setenv("FIRECRAWL_API_KEY", "synthetic")
    native = {
        "success": True,
        "data": {
            "json": {"value": "source text"},
            "html": "<main>source text</main>",
            "rawHtml": "<html>source text</html>",
        },
    }
    with patch.object(
        pipeline,
        "request",
        return_value=HttpResponse(200, "https://api.example", {}, json.dumps(native).encode()),
    ) as request:
        row = pipeline.provider_call(
            "firecrawl-json",
            "",
            "https://source.example",
            "https://source.example",
            schema={"type": "object", "properties": {"value": {"type": "string"}}},
            native_options={"retain_source": retain},
        )
    formats = request.call_args.kwargs["json_body"]["formats"]
    assert formats[1:] == (["html", "rawHtml"] if retain else [])
    assert row["response"] == native
    assert queries.scored_prediction({"method": "firecrawl-json", **row}, {}) == {
        "value": "source text"
    }


def test_collector_checkpoints_private_native_answers_without_redaction(
    tmp_path, stubbed_serial_collection
):
    from harness.web_extract.example import create
    from tests.web_extract.test_execution_boundaries import collection_context

    home = create(tmp_path / "example")
    run = home / "runs/private-native"
    from decimal import Decimal

    payload = {
        "precision": {
            "secretValue": "precision-server-secret",
            "trailing": Decimal("1.00"),
            "precise": Decimal("1.0000000000000000001"),
        },
        "result": {
            "price": "1",
            "sku": "public",
            "availability": "InStock",
            "cookie_persistence": "Public documentation value",
        },
        "access_token": "private-transport-value",
        "sessionToken": "opaque-server-issued-value",
        "secretValue": "another-server-issued-value",
    }
    raw = pipeline.json_dumps(payload)
    with (
        collection_context(),
        patch.object(
            pipeline,
            "provider_call",
            return_value={
                "state": "response_received",
                "http_status": 200,
                "response": payload,
                "response_text": raw,
                "request": {
                    "schema": {
                        "type": "object",
                        "properties": {"cookie_persistence": {"type": "string"}},
                    }
                },
            },
        ),
    ):
        pipeline.probe(
            home,
            ["cloudflare-json"],
            full=True,
            run_dir=run,
        )
    _, rows = pipeline.load_run(run)
    assert len(rows) == 3
    for row in rows:
        assert row["response"] == payload
        assert row["response_text"] == raw
        assert row["request"]["schema"]["properties"]["cookie_persistence"] == {"type": "string"}
    assert all(path.stat().st_mode & 0o777 == 0o600 for path in (run / "calls").glob("*.json"))
    from harness.web_extract.report import project_evidence_view

    for path in (run / "calls").glob("*.json"):
        public, _ = project_evidence_view(
            "public-evidence/call.json",
            path.read_bytes(),
            role="native_response",
            content_format="json",
        )
        assert b"opaque-server-issued-value" not in public
        assert b"another-server-issued-value" not in public
        assert b"precision-server-secret" not in public
        from harness.record_io import parse_utf8_json

        precision = parse_utf8_json(public, preserve_decimal=True)["response"]["precision"]
        assert precision["trailing"] == Decimal("1.00")
        assert precision["precise"] == Decimal("1.0000000000000000001")
        assert b"Public documentation value" in public


@pytest.mark.parametrize("mutation", [None, "cause", "controls", "pair", "source", "scope"])
def test_dataset_publisher_rejects_unproven_or_undeclared_query_revisions(tmp_path, mutation):
    import copy

    from harness.benchmarks.publication import DatasetRelease
    from harness.record_io import json_dumps
    from tests.web_extract.test_queries import catalog

    old = pipeline.read_json(catalog(tmp_path))
    proposed = copy.deepcopy(old)
    page = proposed["pages"][0]
    before = copy.deepcopy(page["queries"][0])
    page["queries"][0]["query"] += " Return each field without a label."
    change = {
        "page_id": page["id"],
        "query_id": before["id"],
        "before": before,
        "after": copy.deepcopy(page["queries"][0]),
        "new_url": page["url"],
        "root_cause": "Ambiguous output boundaries",
        "source_authority": {
            "url": page["url"],
            "source": page["source"],
            "leaf_evidence": before["evidence"]["leaves"],
        },
    }
    receipt = {
        "root_cause": "Ambiguous output boundaries",
        "changes": [change],
        "regression_ids": ["literal-code-line-breaks-valid", "literal-code-line-breaks-invalid"],
        "catalog_path": "catalog.json",
        "base_catalog_canonical_sha256": pipeline.digest(
            json_dumps(old, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        ),
    }
    if mutation == "cause":
        receipt.pop("root_cause")
    elif mutation == "controls":
        receipt["regression_ids"] = ["unknown-control"]
    elif mutation == "pair":
        receipt["regression_ids"] = receipt["regression_ids"][:1]
    elif mutation == "source":
        change["source_authority"] = {}
    elif mutation == "scope":
        proposed["pages"][1]["queries"][0]["query"] += " Undeclared modification."
    raw = json_dumps(proposed, ensure_ascii=False).encode()
    receipt["after_catalog_sha256"] = pipeline.digest(raw)
    receipt_bytes = json_dumps(receipt, ensure_ascii=False).encode()
    registry = {
        "datasets": {
            "synthetic": {
                "path": "catalog.json",
                "records_key": "pages",
                "count": 2,
                "sha256": pipeline.digest(raw),
            }
        },
        "revisions": [{"path": "revision.json", "sha256": pipeline.digest(receipt_bytes)}],
    }
    files = {
        "definitions/registry.json": json_dumps(registry).encode(),
        "definitions/catalog.json": raw,
        "definitions/revision.json": receipt_bytes,
        "LICENSE": b"Synthetic fixture",
    }
    release = DatasetRelease("web-extract-queries", "a" * 40, files, card_body="Synthetic fixture")
    output = tmp_path / "release"
    if mutation is None:
        assert release.build(output)["datasets"]["synthetic"]["count"] == 2
    else:
        with pytest.raises(ValueError):
            release.build(output)
        assert not output.exists()


@pytest.mark.parametrize("nested", [False, True])
def test_usage_reader_retains_counters_when_model_request_evidence_is_added(nested):
    from harness.web_extract.report import self_hosted_usage

    response = {"usage": {"prompt_tokens": 12, "completion_tokens": 3}}
    call = (
        {"request": {"usage": {"prompt_tokens": 999}}, "response": response} if nested else response
    )
    actual = self_hosted_usage(
        {"native": {"model_calls": [call, {"request": {"model": "pending"}}]}}
    )
    assert sum(actual["input_tokens"]) == 12
    assert sum(actual["output_tokens"]) == 3


def test_usage_table_reads_native_counters_including_failed_calls():
    from bs4 import BeautifulSoup

    from harness.web_extract.report import usage_table

    rows = [
        {
            "method": "saved-method",
            "provider_usage": {
                "input_tokens": 120,
                "output_tokens": 30,
                "cached_input_tokens": 80,
            },
            "response": {"success": False},
        }
    ]
    soup = BeautifulSoup(usage_table(["saved-method"], rows, "en"), "html.parser")
    cells = [c.get_text(strip=True) for c in soup.select("tbody td")]
    assert cells[:3] == ["saved-method", "1", "1"]
    assert "120 input tokens" in cells[3] and "30 output tokens" in cells[3]
    assert "80 cached input tokens" in cells[3]


@pytest.mark.parametrize(
    "credential_container", [None, "cookies", "authorization", "sessionToken", "secretValue"]
)
def test_report_export_retains_private_echo_and_redacts_after_key_rotation(
    tmp_path, monkeypatch, credential_container
):
    from harness.web_extract.example import create
    from harness.web_extract.report import build, check

    secret = "opaque-credential-not-a-known-prefix-123456789"
    monkeypatch.setenv(
        "FIRECRAWL_API_KEY",
        secret if credential_container is None else "unrelated-active-credential",
    )
    home = create(tmp_path / "example")
    run = home / "runs/example-v1"
    manifest = pipeline.read_json(run / "manifest.json")
    originals = {}
    for entry in manifest["calls"]:
        path = run / entry["path"]
        row = pipeline.read_json(path)
        from decimal import Decimal

        row["response"]["precision"] = {
            "secretValue": secret,
            "trailing": Decimal("1.00"),
            "precise": Decimal("1.0000000000000000001"),
        }
        row["response"][credential_container or "message"] = (
            secret
            if credential_container in {"sessionToken", "secretValue"}
            else [{"name": "session", "value": secret}]
        )
        row["response"]["opaque_echo"] = (
            secret if credential_container is None else "unrelated-active-credential"
        )
        row["response"]["message"] = json.dumps(
            {
                "secretValue": secret,
                "echo": secret if credential_container is None else "unrelated-active-credential",
            }
        )
        raw_stream = (
            '{"sessionToken":"' + secret + '","host":"/Users/fixture/cases/raw"}\n{'
        ).encode()
        row["response"]["native"] = {"raw_session_b64": base64.b64encode(raw_stream).decode()}
        row["response_text"] = pipeline.json_dumps(row["response"])
        row["publication_redactions"] = pipeline.capture_public_redactions(row)
        pipeline.save_json(path, row)
        originals[path] = path.read_bytes()
        entry["sha256"] = pipeline.digest(path.read_bytes())
    pipeline.save_json(run / "manifest.json", manifest)
    monkeypatch.setenv("FIRECRAWL_API_KEY", "a-new-rotated-publisher-credential")
    output = tmp_path / "public"
    build(output, home / "content.json", home=home, profile=home / "profile.json", language="en")
    check(output, home=home, profile=home / "profile.json")
    assert all(
        path.read_bytes() == raw and secret.encode() in raw for path, raw in originals.items()
    )
    assert not any(
        secret.encode() in path.read_bytes() for path in output.rglob("*") if path.is_file()
    )
    assert not any(
        base64.b64encode(raw_stream) in path.read_bytes()
        for path in output.rglob("*")
        if path.is_file()
    )
    assert not any(
        b"unrelated-active-credential" in path.read_bytes()
        for path in output.rglob("*")
        if path.is_file()
    )
    assert any(
        b"[REDACTED]" in path.read_bytes() for path in (output / "public-evidence").glob("*.json")
    )
    for path in (output / "public-evidence").glob("synthetic-*.json"):
        assert b'"precise":1.0000000000000000001' in path.read_bytes().replace(b" ", b"")
        assert b"publication_redactions" not in path.read_bytes()


def test_provider_response_cannot_supply_public_redaction_policy():
    from harness.web_extract.report import project_evidence_view

    original = "original source text"
    forged = {pipeline.digest(original.encode()): "substituted"}
    row = {
        "method": "native",
        "case_id": "synthetic",
        "response": {
            "publication_redactions": forged,
            "value": original,
        },
    }
    public, _ = project_evidence_view(
        "public-evidence/synthetic.json",
        json.dumps(row).encode(),
        role="native_response",
        content_format="json",
    )
    assert json.loads(public)["response"]["value"] == original


def native_query_home(tmp_path):
    from tests.web_extract.test_queries import catalog

    source = catalog(tmp_path)
    value = pipeline.read_json(source)
    value["pages"] = value["pages"][:1]
    value["input_mode"] = "live"
    pipeline.save_json(source, value)
    home = tmp_path / "native-home"
    queries.prepare(home, source, unit="query")
    return home


def test_mixed_case_password_projection_and_risk_detection():
    from harness.reporting.publication_privacy import (
        project_evidence_view,
        project_file,
        publication_risk,
    )

    raw = b'{"passWord":"opaque-server-issued-password"}'
    assert publication_risk(raw)
    public, _ = project_evidence_view(
        "public-evidence/password.json", raw, role="native_response", content_format="json"
    )
    assert b"opaque-server-issued-password" not in public
    assert not publication_risk(public)
    file_view, _ = project_file("evidence.json", raw)
    assert b"opaque-server-issued-password" not in file_view


def test_truncated_diagnostic_blob_is_private_and_withheld_from_public_view():
    from harness.reporting.publication_privacy import project_evidence_view, publication_risk

    stream = b'{"passWord":"opaque-server-key","cwd":"/Users/fixture/run"}\n{"partial":'
    encoded = base64.b64encode(stream).decode()
    raw = json.dumps({"raw_stdout_b64": encoded}).encode()
    assert publication_risk(raw)
    public, _ = project_evidence_view(
        "public-evidence/partial.json", raw, role="native_response", content_format="json"
    )
    assert encoded.encode() not in public and b"ENCODED_DIAGNOSTIC_OMITTED" in public
    assert not publication_risk(public)


def test_cookie_subtree_receipts_remain_private(tmp_path, monkeypatch):
    from harness.web_extract.report import project_evidence_view

    monkeypatch.setenv("FIRECRAWL_API_KEY", "active-credential")
    row = {
        "method": "native",
        "case_id": "synthetic",
        "response": {
            "cookies": [
                {"name": "session", "value": "opaque-server-secret", "note": "active-credential"}
            ]
        },
    }
    row["publication_redactions"] = pipeline.capture_public_redactions(row)
    monkeypatch.setenv("FIRECRAWL_API_KEY", "rotated-credential")
    public, _ = project_evidence_view(
        "public-evidence/cookie.json",
        pipeline.json_dumps(row).encode(),
        role="native_response",
        content_format="json",
    )
    assert b"opaque-server-secret" not in public and b"active-credential" not in public
    assert "publication_redactions" not in json.loads(public)


@pytest.mark.parametrize("ok", [True, False])
def test_generic_process_result_uses_shared_collection_and_scoring(
        tmp_path, monkeypatch, ok, stubbed_serial_collection):
    home = native_query_home(tmp_path)
    truth = pipeline.read_json(home / "dataset/dataset/ground-truth.json")
    monkeypatch.setattr(pipeline.METHODS, "_items", dict(pipeline.METHODS.items()))
    monkeypatch.setattr(pipeline, "load_runtime_env", lambda: None)

    def request(method, html, source_url, fixture_url, *, schema, **kwargs):
        values = next(c["values"] for c in truth.values()
                      if set(c["values"]) == set(schema["properties"]))
        response = {"success": ok, "data": values}
        return {"state": "response_received", "transport": "process", "http_status": None,
                "response": response, "response_text": pipeline.json_dumps(response),
                "elapsed_seconds": 0.01, "request": {"url": fixture_url, "schema": schema}}

    pipeline.register_method("synthetic-process", keys=(), input="url", request=request,
                             custom_schema=True, task_prompt_location="process.prompt",
                             project=lambda response, preserve: response["data"]
                             if response["success"] else None)
    run = home / "runs/process"
    pipeline.probe(home, ["synthetic-process"], full=True, run_dir=run)
    result = pipeline.score_run(home, run)
    assert result["scores"]["synthetic-process"]["query_accuracy"]["rate"] == int(ok)
    assert all(row["transport"] == "process" and row["http_status"] is None
               for row in pipeline.load_run(run)[1])


@pytest.mark.parametrize("unit", ["query", "page"])
@pytest.mark.parametrize("actual", [None, {"value": "wrong text"}, {"value": "requested text"}])
def test_anubis_source_diagnostic_cannot_skip_or_decide_a_query(unit, actual, monkeypatch):
    from harness.web_extract import records

    gate = (
        '<script id="anubis_version" type="application/json">"test"</script>'
        '<script id="anubis_challenge" type="application/json">{}</script>'
        '<script id="anubis_base_prefix" type="application/json">"/anubis"</script>'
        '<script id="anubis_public_url" type="application/json">""</script>'
        '<h1>Access Denied</h1>'
    )
    assert records.access_interstitial(gate)

    def forbidden(*args, **kwargs):
        raise AssertionError("Scoring must not invoke the source gate classifier")

    monkeypatch.setattr(records, "access_interstitial", forbidden)
    task = {
        "unit": unit, "page_id": "page", "queries": [{
            "id": "field",
            "schema": {"type": "object", "properties": {"value": {"type": "string"}},
                       "required": ["value"], "additionalProperties": False},
            "answer": {"value": "requested text"},
        }],
    }
    response = actual if unit == "query" or actual is None else {"field": actual}
    row = {"method": "browserbase-json", "response": {
        "statusCode": 403, "content": response, "html": gate}, "access_interstitial": True}
    blocked_prediction = queries.scored_prediction(row, {})
    correct = {"value": "requested text"}
    if unit == "page":
        correct = {"field": correct}
    truth = {"blocked": {"task": task},
             "accessible": {"task": {**task, "page_id": "another-page"}}}
    result = queries.score(truth, {"blocked": blocked_prediction, "accessible": correct})
    assert result["query_accuracy"]["total"] == 2
    assert result["request_accuracy"]["total"] == 2
    assert result["query_accuracy"]["accepted"] == 1 + (actual == {"value": "requested text"})
    assert result["requests"][1]["accepted"] is (actual == {"value": "requested text"})


@pytest.mark.parametrize("method", ["cloudflare-json", "oxylabs-json"])
def test_transport_timeout_checkpoints_request_identity_and_frozen_deadline(
    tmp_path, monkeypatch, stubbed_serial_collection, method
):
    from harness.web_extract.example import create
    from tests.web_extract.test_execution_boundaries import collection_context

    home = create(tmp_path / "example")
    run = home / "runs/timeout"
    monkeypatch.setenv("OXYLABS_API_KEY", "synthetic")
    bodies = []

    def timeout(url, **kwargs):
        assert kwargs["timeout"] == 180
        bodies.append(pipeline.json_dumps(kwargs["json_body"]).encode("utf-8"))
        raise TimeoutError("synthetic transport timeout")

    with (collection_context(),
          patch.object(pipeline, "qualify_fixture", return_value={}),
          patch("harness.web_extract.snapshots.verify_resources", return_value=[]),
          patch.object(pipeline, "request", side_effect=timeout)):
        pipeline.probe(home, [method], full=True, run_dir=run,
                       fixture_base="https://fixture.example", timeout_seconds=180)
        with pytest.raises(ValueError, match="contract"):
            pipeline.probe(home, [method], full=True, run_dir=run,
                           fixture_base="https://fixture.example", timeout_seconds=120)
    contract, rows = pipeline.load_run(run)
    assert contract["timeout_seconds"] == 180
    assert len(rows) == len(bodies) == 3
    for row, body in zip(rows, bodies, strict=True):
        assert row["state"] == "call_error"
        assert row["request"]["timeout_seconds"] == 180
        assert row["request"]["http_method"] == "POST"
        assert row["request"]["body_sha256"] == pipeline.digest(body)
        assert row["request"]["source_url"]
        assert "Authorization" not in row["request"]
        assert row["normalized_fields"] is None


@pytest.mark.parametrize("method", ["cloudflare-json", "oxylabs-json"])
@pytest.mark.parametrize("value,accepted", [("requested text", True), ("wrong text", False)])
def test_challenge_metadata_does_not_override_answer_acceptance(method, value, accepted):
    query = {"id": "field", "schema": {"type": "object",
        "properties": {"value": {"type": "string"}}, "required": ["value"],
        "additionalProperties": False}, "answer": {"value": "requested text"}}
    answer = {"value": value}
    payload = ({"success": True, "result": answer,
                "meta": {"status": 403, "title": "Making sure you're not a bot!"}}
               if method == "cloudflare-json" else
               {"results": [{"json": answer, "metadata": {"statuses": {
                   "http_request": {"code": 403}}}}]})
    prediction = queries.scored_prediction({"method": method, "response": payload}, {})
    result = queries.score({"case": {"task": {"unit": "query", "page_id": "page",
                            "queries": [query]}}}, {"case": prediction})
    assert prediction == answer
    assert result["requests"][0]["accepted"] is accepted


@pytest.mark.parametrize("method,options", [
    ("cloudflare-json", {"gotoOptions": {"timeout": 60000, "waitUntil": "networkidle2"}}),
    ("oxylabs-json", {"retain_source": True}),
])
def test_unavailable_native_options_fail_before_transport(method, options):
    with patch.object(pipeline, "request") as request:
        with pytest.raises(ValueError, match="Unsupported native extraction option"):
            pipeline.provider_call(method, "", "https://source.example",
                "https://source.example", native_options=options)
    request.assert_not_called()


@pytest.mark.parametrize("method,options", [
    ("cloudflare-json", {"input_route": "url", "setJavaScriptEnabled": True}),
    ("oxylabs-json", {"run_js": True}),
])
def test_native_requests_keep_original_extraction_outputs(monkeypatch, method, options):
    from harness.http_client import HttpResponse

    for key in ("CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN", "OXYLABS_API_KEY"):
        monkeypatch.setenv(key, "synthetic")
    with patch.object(pipeline, "request", return_value=HttpResponse(
        200, "https://api.example", {}, b'{}'
    )) as request:
        pipeline.provider_call(method, "", "https://source.example",
            "https://source.example", schema={"type": "object"}, native_options=options)
    body = request.call_args.kwargs["json_body"]
    assert "gotoOptions" not in body
    if method == "oxylabs-json":
        assert body["output"] == ["json"]
