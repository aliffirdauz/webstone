
import copy
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest
from bs4 import BeautifulSoup

from harness.reporting.presentation import check_presentation
from harness.web_extract.example import create
from harness.web_extract.pipeline import (
    digest,
    evaluate_predictions,
    load_run,
    normalize,
    probe_cases,
    read_json,
)
from harness.web_extract.report import _check_rendered_report, check, image_width

pytestmark = pytest.mark.usefixtures("stubbed_serial_collection")


@pytest.mark.parametrize("outer_timeout,server_timeout_ms", [(30, 30_000), (120, 60_000)])
def test_lexmount_jev_gateway_sends_native_task_and_extracts_result(
        monkeypatch, outer_timeout, server_timeout_ms):
    from harness.http_client import HttpResponse
    from harness.web_extract import pipeline

    monkeypatch.setenv("LEXMOUNT_API_KEY", "test-key")
    monkeypatch.setenv("LEXMOUNT_PROJECT_ID", "test-project")
    schema = {
        "type": "object",
        "properties": {"records": {"type": "array", "items": {"type": "string"}}},
        "required": ["records"],
    }
    fields = {"records": ["A"]}
    query = "List the names on the page."
    input_url = "https://snapshot.example/page"
    endpoint = "https://api.lexmount.com/v1/extract"

    def request(url, *, method, headers, timeout, allow_redirects, json_body, max_bytes):
        assert max_bytes == 64 * 1024 * 1024
        assert url == endpoint
        assert method == "POST"
        assert headers == {"X-API-Key": "test-key", "X-Project-Id": "test-project"}
        assert timeout == outer_timeout
        assert not allow_redirects
        assert json_body == {"extract": {
            "url": input_url,
            "format": "json",
            "options": {
                "engine_preference": "auto",
                "timeout_ms": server_timeout_ms,
                "schema": pipeline.instruction_schema(schema, query),
                "instruction": query,
            },
        }}
        return HttpResponse(200, endpoint, {}, json.dumps({
            "metadata": {"server_elapsed_ms": 700},
            "result": fields,
        }).encode())

    monkeypatch.setattr(pipeline, "request", request)
    response = pipeline.provider_call(
        "lexmount-jev-json", "", "https://original.example/page", input_url,
        schema=schema, task_prompt=query, timeout=outer_timeout,
    )
    assert response["request"]["task_prompt"] == {
        "text": query, "location": "extract.options.instruction",
    }
    assert response["request"]["format"] == "json"
    assert response["request"]["engine_preference"] == "auto"
    assert normalize("lexmount-jev-json", response["response"], schema=schema) == fields


@pytest.mark.parametrize("raw", [
    '{"password":"private-value","x":1,"x":2}',
    '{"password":123privateSuffix}',
    '{"password":trueprivateSuffix}',
    '{"password":nullprivateSuffix}',
])
def test_invalid_native_json_keeps_private_bytes_and_redacts_public_views(monkeypatch, raw):
    from harness.http_client import HttpResponse
    from harness.web_extract import pipeline, queries

    monkeypatch.setenv("BROWSERBASE_API_KEY", "synthetic")
    monkeypatch.setattr(
        pipeline, "request", lambda *a, **kw: HttpResponse(200, "url", {}, raw.encode())
    )
    row = pipeline.provider_call("browserbase-json", "input", "https://source", "https://snapshot")
    assert row["response_text"] == raw
    public = pipeline.redact(row)
    assert "private" not in json.dumps(public)
    assert queries.scored_prediction(row, {}) is None


@pytest.mark.parametrize(
    "encoded", [r'\u0073upersecret', r'super\u0073ecret', r'\u0073\u0075persecret']
)
def test_escaped_credentials_keep_private_bytes_and_redact_public_views(monkeypatch, encoded):
    from harness.http_client import HttpResponse
    from harness.web_extract import pipeline

    monkeypatch.setenv("BROWSERBASE_API_KEY", "synthetic")
    monkeypatch.setenv("API_TOKEN", "supersecret")
    raw = '{"message":"' + encoded + '","value":0.1234567890123456789}'
    monkeypatch.setattr(
        pipeline, "request", lambda *a, **kw: HttpResponse(200, "url", {}, raw.encode())
    )
    row = pipeline.provider_call("browserbase-json", "input", "https://source", "https://snapshot")
    assert row["response_text"] == raw
    public = pipeline.redact(row)
    assert "supersecret" not in json.dumps(json.loads(public["response_text"]))
    assert "supersecret" not in json.dumps(public["response"])
    assert "0.1234567890123456789" in row["response_text"]


@pytest.mark.parametrize("prompt", [None, "Extract the requested value."])
def test_native_instruction_delivery_preserves_boolean_property_semantics(monkeypatch, prompt):
    from jsonschema import Draft202012Validator

    from harness.http_client import HttpResponse
    from harness.web_extract import pipeline

    monkeypatch.setenv("BROWSERBASE_API_KEY", "synthetic")
    captured = []

    def send(url, **kwargs):
        captured.append(kwargs["json_body"]["schema"])
        return HttpResponse(200, url, {}, b'{}')

    monkeypatch.setattr(pipeline, "request", send)
    schema = {
        "type":"object", "properties":{"value":True,"blocked":False},
        "required":["value"], "additionalProperties":False,
    }
    pipeline.provider_call(
        "browserbase-json", "input", "https://source", "https://snapshot",
        schema=schema, prompt=prompt,
    )
    validator = Draft202012Validator(captured[0])
    assert validator.is_valid({"value":123})
    assert not validator.is_valid({"value":123,"blocked":"invented"})
    assert schema["properties"] == {"value":True,"blocked":False}


def test_browserbase_omits_compatible_2020_dialect_without_mutating_schema(monkeypatch):
    from harness.http_client import HttpResponse
    from harness.web_extract import pipeline

    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "properties": {"value": {"type": "string"}},
        "required": ["value"],
        "additionalProperties": False,
    }
    original = copy.deepcopy(schema)
    monkeypatch.setenv("BROWSERBASE_API_KEY", "synthetic")
    monkeypatch.setattr(
        pipeline, "request", lambda *a, **kw: HttpResponse(200, "url", {}, b"{}")
    )
    with patch("harness.web_extract.pipeline.request", wraps=pipeline.request) as send:
        pipeline.provider_call(
            "browserbase-json", "input", "https://source", "https://snapshot",
            schema=schema,
        )
    sent = send.call_args.kwargs["json_body"]["schema"]
    assert "$schema" not in sent
    assert sent == {key: value for key, value in original.items() if key != "$schema"}
    assert schema == original


def test_browserbase_rejects_2020_only_keywords_before_network(monkeypatch):
    from harness.web_extract import pipeline

    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "array",
        "prefixItems": [{"type": "string"}],
    }
    monkeypatch.setenv("BROWSERBASE_API_KEY", "synthetic")
    with (
        patch("harness.web_extract.pipeline.request") as send,
        pytest.raises(ValueError, match="cannot preserve schema keywords: prefixItems"),
    ):
        pipeline.provider_call(
            "browserbase-json", "input", "https://source", "https://snapshot",
            schema=schema,
        )
    send.assert_not_called()


def test_browserbase_does_not_treat_property_or_literal_names_as_keywords(monkeypatch):
    from harness.http_client import HttpResponse
    from harness.web_extract import pipeline

    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "properties": {
            "minContains": {
                "type": "object",
                "const": {"prefixItems": "literal data"},
            },
        },
    }
    monkeypatch.setenv("BROWSERBASE_API_KEY", "synthetic")
    monkeypatch.setattr(
        pipeline, "request", lambda *a, **kw: HttpResponse(200, "url", {}, b"{}")
    )
    pipeline.provider_call(
        "browserbase-json", "input", "https://source", "https://snapshot",
        schema=schema,
    )


def test_browserbase_rejects_ref_sibling_constraints_before_network(monkeypatch):
    from harness.web_extract import pipeline

    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "properties": {
            "base": {"type": "integer"},
            "value": {"$ref": "#/properties/base", "minimum": 0},
        },
    }
    monkeypatch.setenv("BROWSERBASE_API_KEY", "synthetic")
    with (
        patch("harness.web_extract.pipeline.request") as send,
        pytest.raises(ValueError, match=r"schema keywords: \$ref"),
    ):
        pipeline.provider_call(
            "browserbase-json", "input", "https://source", "https://snapshot",
            schema=schema,
        )
    send.assert_not_called()


@pytest.mark.parametrize(
    "schema, error",
    [
        (
            {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "type": "object",
                "dependencies": {"a": ["b"]},
            },
            "dependencies",
        ),
        (
            {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "$id": "child/",
                "$ref": "target.json",
            },
            r"\$id",
        ),
    ],
)
def test_browserbase_rejects_dialect_semantic_changes_before_network(
    monkeypatch, schema, error,
):
    from harness.web_extract import pipeline

    monkeypatch.setenv("BROWSERBASE_API_KEY", "synthetic")
    with (
        patch("harness.web_extract.pipeline.request") as send,
        pytest.raises(ValueError, match=error),
    ):
        pipeline.provider_call(
            "browserbase-json", "input", "https://source", "https://snapshot",
            schema=schema,
        )
    send.assert_not_called()


def test_schema_dialect_adaptation_is_browserbase_only(monkeypatch):
    from harness.http_client import HttpResponse
    from harness.web_extract import pipeline

    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "properties": {"value": {"type": "string"}},
    }
    monkeypatch.setenv("FIRECRAWL_API_KEY", "synthetic")
    monkeypatch.setattr(
        pipeline, "request", lambda *a, **kw: HttpResponse(200, "url", {}, b"{}")
    )
    with patch("harness.web_extract.pipeline.request", wraps=pipeline.request) as send:
        pipeline.provider_call(
            "firecrawl-json", "input", "https://source", "https://snapshot",
            schema=schema,
        )
    sent = send.call_args.kwargs["json_body"]["formats"][0]["schema"]
    assert sent["$schema"] == schema["$schema"]


class PipelineScenarios(unittest.TestCase):
    def test_native_response_redacts_returned_credentials_without_rounding_numbers(self):
        from harness.http_client import HttpResponse
        from harness.web_extract.pipeline import provider_call

        raw = (
            r'{"result":{"price":1234567890.123456789,"sku":"0007"},'
            r'"access\u005ftoken":{"value":"generated-secret"},'
            r'"items":[{"password":"new-password","promptTokens":12}],'
            r'"message":"not a key: \"token\": 1"}'
        )
        response = HttpResponse(200, "https://api.browserbase.com/v1/fetch", {}, raw.encode())
        with (
            patch.dict(os.environ, {"BROWSERBASE_API_KEY": "synthetic"}),
            patch("harness.web_extract.pipeline.request", return_value=response),
        ):
            row = provider_call("browserbase-json", "input", "https://source.example", "https://snapshot.example")
        self.assertEqual(row["response_text"], raw)
        from harness.web_extract.pipeline import redact

        public = redact(row)
        self.assertNotIn("generated-secret", json.dumps(public))
        self.assertNotIn("new-password", json.dumps(public))
        self.assertIn("1234567890.123456789", row["response_text"])
        self.assertEqual(json.loads(row["response_text"])["result"]["sku"], "0007")
        self.assertEqual(json.loads(row["response_text"])["items"][0]["promptTokens"], 12)
        self.assertEqual(json.loads(row["response_text"])["message"], 'not a key: "token": 1')

    def test_browserbase_native_json_extracts_fields_without_external_model(self):
        from harness.http_client import HttpResponse
        from harness.web_extract.pipeline import SCHEMA, provider_call

        payload = {
            "statusCode": 200,
            "content": {"price": 0, "sku": "0007", "availability": "OutOfStock"},
        }
        response = HttpResponse(
            200, "https://api.browserbase.com/v1/fetch", {}, json.dumps(payload).encode()
        )
        with (
            patch.dict(os.environ, {"BROWSERBASE_API_KEY": "synthetic"}),
            patch("harness.web_extract.pipeline.request", return_value=response) as call,
        ):
            result = provider_call(
                "browserbase-json",
                "<html>frozen</html>",
                "https://original.example/product",
                "https://snapshot.example/hash.html",
            )
        self.assertEqual(
            call.call_args.kwargs["json_body"],
            {
                "url": "https://snapshot.example/hash.html",
                "format": "json",
                "schema": SCHEMA,
                "proxies": False,
                "allowRedirects": True,
            },
        )
        self.assertEqual(normalize("browserbase-json", result["response"])["sku"], "0007")
        self.assertEqual(normalize("browserbase-json", payload)["price"], "0")
        for invalid in (
            {"statusCode": 200, "content": "raw HTML"},
        ):
            self.assertIsNone(normalize("browserbase-json", invalid))
        self.assertEqual(
            provider_call("browserbase-json", "HTML", "https://original.example")["state"],
            "input_blocked",
        )

    def test_access_pause_and_resume_preserve_failed_physical_calls(self):
        from harness.web_extract.pipeline import probe, save_json

        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            truth = {str(i): {"url": "https://example.org/" + str(i)} for i in range(3)}
            save_json(home / "dataset/dataset/ground-truth.json", truth)
            save_json(
                home / "dataset/manifest.json",
                {
                    "synthetic": True,
                    "files": {
                        "html/" + key + ".html": {
                            "sha256": hashlib.sha256(b"<html>input</html>").hexdigest()
                        }
                        for key in truth
                    },
                },
            )
            (home / "dataset/html").mkdir()
            for key in truth:
                (home / "dataset/html" / (key + ".html")).write_text(
                    "<html>input</html>", encoding="utf-8"
                )
            run = home / "runs/resumable"
            denied = {
                "state": "response_received",
                "http_status": 402,
                "response": {"error": "Insufficient credits"},
            }
            accepted = {
                "state": "response_received",
                "http_status": 200,
                "response": {"result": {"sku": "present"}},
            }
            with (
                patch("harness.web_extract.pipeline.validate_dataset"),
                patch("harness.web_extract.pipeline.load_runtime_env"),
                patch.dict(
                    os.environ,
                    {"CLOUDFLARE_ACCOUNT_ID": "synthetic", "CLOUDFLARE_API_TOKEN": "synthetic"},
                ),
                patch(
                    "harness.web_extract.pipeline.provider_call",
                    side_effect=[denied, accepted, accepted, accepted],
                ) as call,
            ):
                with self.assertRaises(PermissionError):
                    probe(home, ["cloudflare-json"], full=True, run_dir=run)
                self.assertFalse((run / "manifest.json").exists())
                probe(home, ["cloudflare-json"], full=True, run_dir=run)
                self.assertEqual(call.call_count, 4)
                probe(home, ["cloudflare-json"], full=True, run_dir=run)
                self.assertEqual(call.call_count, 4)
            _, rows = load_run(run)
            self.assertEqual(len(rows), 3)
            manifest = read_json(run / "manifest.json")
            self.assertEqual(len(manifest["physical_calls"]), 4)
            first = run / manifest["physical_calls"][0]["path"]
            self.assertEqual(read_json(first)["http_status"], 402)
            first.write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Physical call"):
                load_run(run)

    def test_browser_capture_png_and_jpeg_dimensions(self):
        import struct

        png = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", 1440, 900)
        jpeg = (
            b"\xff\xd8\xff\xe0\x00\x04AB\xff\xc0\x00\x11\x08"
            + struct.pack(">HH", 844, 390)
            + b"\x03"
            + b"\x01\x11\x00" * 3
            + b"\xff\xd9"
        )
        self.assertEqual(image_width(png), 1440)
        self.assertEqual(image_width(jpeg), 390)
        with self.assertRaises(ValueError):
            image_width(b"not an image")

    def test_missing_value_is_not_zero_or_instock(self):
        self.assertEqual(
            normalize(
                "cloudflare-json", {"result": {"price": None, "sku": None, "availability": None}}
            ),
            {},
        )
        self.assertEqual(
            normalize(
                "firecrawl-json",
                {"data": {"json": {"price": 0, "sku": "0007", "availability": "OutOfStock"}}},
            ),
            {"price": "0", "sku": "0007", "availability": "OutOfStock", "OutOfStock": "OutOfStock"},
        )
        self.assertIsNone(normalize("firecrawl-json", {"error": "quota exhausted"}))

    def test_native_product_boolean_and_price_amount(self):
        payload = {
            "objects": [
                {
                    "offerPrice": "$7.99",
                    "offerPriceDetails": {"amount": 7.99},
                    "sku": "007",
                    "availability": False,
                }
            ]
        }
        self.assertEqual(
            normalize("diffbot-product", payload),
            {
                "price": "7.99",
                "sku": "007",
                "availability": "OutOfStock",
                "OutOfStock": "OutOfStock",
            },
        )
        self.assertIsNone(normalize("diffbot-product", {"objects": [{}, {}]}))

    def test_native_offer_order_and_url_api_envelope(self):
        payload = {
            "data": {
                "identifiers": {"sku": "007"},
                "offers": [
                    {"price": {"amount": 9.5}, "availability": "unavailable"},
                    {"price": 1, "availability": "available"},
                ],
            }
        }
        self.assertEqual(
            normalize("scrapfly-product", payload),
            {
                "price": "9.5",
                "sku": "007",
                "availability": "OutOfStock",
                "OutOfStock": "OutOfStock",
            },
        )
        self.assertEqual(
            normalize(
                "oxylabs-json",
                {"results": [{"json": {"sku": "0008", "price": None, "availability": None}}]},
            ),
            {"sku": "0008"},
        )
        self.assertIsNone(normalize("oxylabs-json", {"results": [{"json": {}}, {"json": {}}]}))

    def test_cases_cover_disjoint_predeclared_strata(self):
        truth = {
            "c": {"price": []},
            "b": {"OutOfStock": ["OutOfStock"]},
            "a": {"InStock": ["InStock"], "price": ["3"]},
        }
        self.assertEqual(probe_cases(truth), ["a", "b", "c"])
        with self.assertRaises(ValueError):
            probe_cases({"a": {}})

    def test_no_population_filtering(self):
        with self.assertRaisesRegex(ValueError, "exact declared population"):
            evaluate_predictions({"a": {}, "b": {}}, {"a": {}}, {})

    def test_secret_projection(self):
        from harness.web_extract.pipeline import redact

        with patch.dict(
            os.environ,
            {
                "SGAI_API_KEY": "sgai-private-example",
                "CLOUDFLARE_ACCOUNT_ID": "account-private-example",
            },
        ):
            self.assertNotIn(
                "private-example",
                json.dumps(
                    redact(
                        {
                            "message": "sgai-private-example account-private-example",
                            "Authorization": "Bearer abc",
                            "SGAI-APIKEY": "sgai-private-example",
                        }
                    )
                ),
            )
        self.assertEqual(
            redact(
                {
                    "promptTokens": 100,
                    "completionTokens": 20,
                    "api_key": "secret",
                    "access_token": "credential",
                }
            ),
            {
                "promptTokens": 100,
                "completionTokens": 20,
                "api_key": "[REDACTED]",
                "access_token": "[REDACTED]",
            },
        )

    def test_symlinked_ancestor_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "real").mkdir()
            (root / "real/a.json").write_text("{}", encoding="utf-8")
            (root / "link").symlink_to(root / "real", target_is_directory=True)
            with self.assertRaises(ValueError):
                read_json(root / "link/a.json")

    def test_full_execution_keeps_failed_and_unselected_probe_cases(self):
        from harness.web_extract.pipeline import probe, save_json

        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            truth = {str(i): {"url": "https://example.org/" + str(i)} for i in range(4)}
            save_json(home / "dataset/dataset/ground-truth.json", truth)
            save_json(
                home / "dataset/manifest.json",
                {
                    "synthetic": True,
                    "files": {
                        "html/" + key + ".html": {
                            "sha256": hashlib.sha256(b"<html>synthetic</html>").hexdigest()
                        }
                        for key in truth
                    },
                },
            )
            (home / "dataset/html").mkdir()
            for key in truth:
                (home / "dataset/html" / (key + ".html")).write_text(
                    "<html>synthetic</html>", encoding="utf-8"
                )

            def call(method, html, url, fixture, **kwargs):
                return {
                    "state": "response_received",
                    "http_status": 500 if url.endswith("/1") else 200,
                    "response": {"result": {"price": None, "sku": None, "availability": None}},
                    "elapsed_seconds": 1.0,
                }

            with (
                patch("harness.web_extract.pipeline.validate_dataset"),
                patch("harness.web_extract.pipeline.load_runtime_env"),
                patch("harness.web_extract.pipeline.provider_call", side_effect=call) as mocked,
                patch.dict(
                    os.environ,
                    {"CLOUDFLARE_ACCOUNT_ID": "example", "CLOUDFLARE_API_TOKEN": "example"},
                ),
            ):
                run = probe(home, ["cloudflare-json"], full=True)
            contract, rows = load_run(run)
            self.assertEqual(contract["kind"], "full_archived_extraction")
            self.assertEqual({r["case_id"] for r in rows}, set(truth))
            self.assertEqual(mocked.call_count, 4)
            self.assertEqual(sum(r["http_status"] == 500 for r in rows), 1)

    def test_declared_pacing_spaces_requests_without_retrying_failures(self):
        from harness.web_extract.pipeline import probe, save_json

        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            truth = {str(i): {"url": "https://example.org/" + str(i)} for i in range(3)}
            save_json(home / "dataset/dataset/ground-truth.json", truth)
            save_json(
                home / "dataset/manifest.json",
                {
                    "synthetic": True,
                    "files": {
                        "html/" + key + ".html": {
                            "sha256": hashlib.sha256(b"<html>input</html>").hexdigest()
                        }
                        for key in truth
                    },
                },
            )
            (home / "dataset/html").mkdir()
            for key in truth:
                (home / "dataset/html" / (key + ".html")).write_text(
                    "<html>input</html>", encoding="utf-8"
                )
            clock = [0.0]
            starts = []

            def sleep(seconds):
                clock[0] += seconds

            def call(method, html, url, fixture, **kwargs):
                starts.append(clock[0])
                clock[0] += 5
                return {
                    "state": "response_received",
                    "http_status": 429,
                    "response": {"message": "Rate limit"},
                    "elapsed_seconds": 5,
                }

            with (
                patch("harness.web_extract.pipeline.validate_dataset"),
                patch("harness.web_extract.pipeline.load_runtime_env"),
                patch("harness.web_extract.pipeline.provider_call", side_effect=call),
                patch("harness.web_extract.pipeline.time.monotonic", side_effect=lambda: clock[0]),
                patch("harness.web_extract.pipeline.time.sleep", side_effect=sleep),
                patch("harness.benchmark_execution.threading.Event.wait", side_effect=sleep),
                patch.dict(os.environ, {"DIFFBOT_API_TOKEN": "synthetic"}),
            ):
                run = probe(home, ["diffbot-product"], full=True, min_call_interval=60)
            contract, rows = load_run(run)
            self.assertEqual(starts, [0, 60, 120])
            self.assertEqual(contract["minimum_call_interval_seconds"], 60)
            self.assertEqual(len(rows), 3)
            self.assertTrue(all(r["http_status"] == 429 for r in rows))


class ReportScenarios(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name) / "report"
        self.home = create(self.output, language="en")

    def test_success_failure_evidence_and_language_parity(self):
        result = _check_rendered_report(self.output)
        self.assertEqual(result["observations"], 6)
        self.assertEqual(result["pages_per_language"], 15)
        for lang in ("en", "zh"):
            soup = BeautifulSoup(
                (self.output / lang / "results.html").read_text(encoding="utf-8"), "html.parser"
            )
            self.assertEqual(len(soup.select("tr[data-status]")), 6)
            control = soup.select_one('[data-result-filter="status"] option')
            self.assertEqual(control["value"], "fail")
            detail = next((self.output / lang).glob("case-*.html")).read_text(
                encoding="utf-8"
            )
            self.assertIn("Synthetic route rejects archived HTML", detail)
            check_presentation(detail)

    def test_default_navigation_groups_resources_on_every_product_route(self):
        for lang in ("en", "zh"):
            for path in (self.output / lang).glob("*.html"):
                soup = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
                primary = soup.select(".shell-links > a")
                self.assertEqual(len(primary), 5, path.name)
                self.assertEqual(
                    [a["href"] for a in primary],
                    [
                        f"{lang}/{route}.html"
                        for route in ("index", "results", "dataset", "protocol", "interpretation")
                    ],
                )
                resources = soup.select_one("details.shell-more")
                self.assertIsNotNone(resources, path.name)
                self.assertEqual(len(resources.select("a")), 4)
                self.assertEqual(len(soup.select(".shell-controls [data-shell-theme]")), 1)
                self.assertEqual(len(soup.select(".shell-controls a")), 1)

    def test_release_rejects_flat_navigation_even_with_valid_file_hashes(self):
        path = self.output / "en/index.html"
        soup = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
        for link in list(soup.select(".shell-more a")):
            soup.select_one(".shell-links").append(link.extract())
        path.write_text(str(soup), encoding="utf-8")
        manifest_path = self.output / "report-manifest.json"
        manifest = read_json(manifest_path)
        manifest["files"]["en/index.html"] = digest(path.read_bytes())
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "[Nn]avigation"):
            _check_rendered_report(self.output)

    def test_chinese_only_build_keeps_an_actionable_english_notice(self):
        output = self.output.parent / "chinese-only"
        create(output, language="zh")
        manifest = read_json(output / "report-manifest.json")
        self.assertEqual(manifest["languages"], ["zh"])
        self.assertEqual({p.name for p in (output / "en").glob("*.html")}, {"index.html"})
        notice = BeautifulSoup(
            (output / "en/index.html").read_text(encoding="utf-8"), "html.parser"
        )
        self.assertTrue(notice.select_one("[data-language-notice] a[href='zh/index.html']"))
        page = BeautifulSoup(
            (output / "zh/accounts.html").read_text(encoding="utf-8"), "html.parser"
        )
        self.assertEqual(page.find("a", string="English")["href"], "en/index.html")
        _check_rendered_report(output)
        (output / "en/stale.html").write_text("old English", encoding="utf-8")
        with self.assertRaises(ValueError):
            _check_rendered_report(output)

    def test_hosted_root_base_preserves_assets_navigation_and_evidence(self):
        from urllib.parse import urljoin, urlsplit

        root = "https://example.org/api/preview/signed-site/"
        for lang in ("en", "zh"):
            other = "zh" if lang == "en" else "en"
            for path in (self.output / lang).glob("*.html"):
                soup = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
                self.assertEqual(soup.select_one('link[rel="stylesheet"]')["href"], "style.css")
                self.assertEqual(soup.select_one("script[src]")["src"], "app.js")
                pages = [a["href"] for a in soup.select(".shell-links a, .shell-more a")]
                self.assertIn(f"{lang}/index.html", pages)
                self.assertTrue(
                    any(a["href"].startswith(other + "/") for a in soup.select(".shell-controls a"))
                )
                for el in soup.select("a[href],link[href],script[src],img[src],[data-src]"):
                    value = el.get("href") or el.get("src") or el.get("data-src")
                    if urlsplit(value).scheme or urlsplit(value).netloc:
                        continue
                    hosted = urljoin(root, value)
                    local = urljoin((self.output / lang / path.name).as_uri(), "../" + value)
                    self.assertTrue(hosted.startswith(root), hosted)
                    self.assertTrue(Path(urlsplit(local).path).is_file(), local)
            detail = BeautifulSoup(
                next((self.output / lang).glob("case-*.html")).read_text(encoding="utf-8"),
                "html.parser",
            )
            self.assertTrue(
                detail.select_one("[data-src]")["data-src"].startswith("public-evidence/")
            )
        self.assertIsNotNone(
            BeautifulSoup(
                (self.output / "index.html").read_text(encoding="utf-8"), "html.parser"
            ).head
        )

    def test_release_rejects_page_relative_hosted_references(self):
        path = self.output / "en/index.html"
        path.write_text(
            path.read_text(encoding="utf-8").replace('href="style.css"', 'href="../style.css"'),
            encoding="utf-8",
        )
        manifest_path = self.output / "report-manifest.json"
        manifest = read_json(manifest_path)
        manifest["files"]["en/index.html"] = digest(path.read_bytes())
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "hosted site root"):
            _check_rendered_report(self.output)

    def test_tampered_output_rejected(self):
        p = self.output / "en/index.html"
        p.write_text(p.read_text(encoding="utf-8").replace("0.800", "0.900"), encoding="utf-8")
        with self.assertRaises(ValueError):
            _check_rendered_report(self.output)

    def test_release_rejects_missing_visual_evidence(self):
        with self.assertRaisesRegex(ValueError, "actual visual coverage"):
            check(self.output, release=True, profile=self.home / "profile.json", home=self.home)

    def test_release_rejects_desktop_capture_labeled_narrow(self):
        receipt = self.home / "visual.json"
        receipt.write_text(
            json.dumps(
                {
                    "report_manifest_sha256": digest(
                        (self.output / "report-manifest.json").read_bytes()
                    ),
                    "observations": [{"viewport": "narrow", "viewport_width": 1440}],
                }
            ),
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "viewport dimensions"):
            check(
                self.output,
                release=True,
                visual_receipt=receipt,
                profile=self.home / "profile.json",
                home=self.home,
            )

    def test_negative_highlight_summary_error_and_dialog_controls(self):
        good = (self.output / "en/index.html").read_text(encoding="utf-8")
        for bad in [
            good.replace("comparison-winner", "removed"),
            good.replace('data-sort="0.8"', 'data-sort="0.1"'),
        ]:
            with self.assertRaises(ValueError):
                check_presentation(bad)
        detail = next((self.output / "en").glob("case-*.html")).read_text(
            encoding="utf-8"
        )
        for bad in [
            detail.replace("data-result-summary", "missing-summary"),
            detail.replace("data-failure-diagnosis", "missing-diagnosis"),
            detail.replace('data-kind="error"', 'data-kind="other"'),
            detail.replace('id="evidence-synthetic-blocked"', 'id="wrong"'),
        ]:
            with self.assertRaises(ValueError):
                check_presentation(bad)

    def test_changed_or_incomplete_calls_rejected(self):
        run = self.home / "runs/example-v1"
        manifest = read_json(run / "manifest.json")
        manifest["calls"].pop()
        (run / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaises(ValueError):
            load_run(run)


if __name__ == "__main__":
    unittest.main()


def test_oxylabs_native_javascript_option(monkeypatch):
    monkeypatch.setenv("OXYLABS_API_KEY", "synthetic-key")
    import pytest

    from harness.web_extract.pipeline import METHODS, validate_native_options
    spec = METHODS.get("oxylabs-json")
    for enabled in (True, False):
        options = validate_native_options("oxylabs-json", {"run_js": enabled})
        _, _, body = spec.request(spec, "", "https://example.com", "https://example.com",
                                  timeout=120, home=None, native_options=options)
        assert body["run_js"] is enabled
    with pytest.raises(ValueError, match="Boolean"):
        validate_native_options("oxylabs-json", {"run_js": "true"})


@pytest.mark.parametrize("actual,expected", [
    ({"value": "requested text"}, True),
    ({"value": "wrong text"}, False),
    ({"value": "requested text", "extra": "unexpected"}, False),
    ({}, False),
])
def test_lexmount_jev_answer_uses_the_shared_query_scorer(actual, expected):
    from harness.web_extract import queries

    query = {"id": "field", "schema": {
        "type": "object", "properties": {"value": {"type": "string"}},
        "required": ["value"], "additionalProperties": False,
    }, "answer": {"value": "requested text"}}
    row = {"method": "lexmount-jev-json", "response": {
        "result": actual, "metadata": {"origin_status": 403},
    }}
    prediction = queries.scored_prediction(row, {})
    assert prediction == actual
    result = queries.score(
        {"case": {"task": {"unit": "query", "page_id": "page", "queries": [query]}}},
        {"case": prediction},
    )
    assert result["requests"][0]["accepted"] is expected


def test_lexmount_jev_missing_input_url_fails_before_dispatch(monkeypatch):
    from harness.web_extract import pipeline

    monkeypatch.setenv("LEXMOUNT_API_KEY", "synthetic-key")
    monkeypatch.setenv("LEXMOUNT_PROJECT_ID", "synthetic-project")
    with patch.object(pipeline, "request") as request:
        with pytest.raises(ValueError, match="requires a benchmark input URL"):
            pipeline.provider_call("lexmount-jev-json", "", "https://source.example", None)
    request.assert_not_called()
