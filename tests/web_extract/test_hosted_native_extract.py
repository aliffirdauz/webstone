"""Native hosted routes preserve questions, schemas and provider answers."""

import gzip
import io
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from harness.http_client import HttpResponse
from harness.web_extract import pipeline


@pytest.fixture
def object_schema():
    return {
        "type": "object",
        "properties": {"value": {"type": "string"}},
        "required": ["value"],
        "additionalProperties": False,
    }


def test_scrapfly_url_question_schema_and_native_fields(monkeypatch, object_schema):
    monkeypatch.setenv("SCRAPFLY_API_KEY", "synthetic")
    calls = []
    fields = {"value": "answer", "extra": {"retained": [False, 0, None]}}
    raw = json.dumps({"result": {"extracted_data": {"data": fields}}}).encode()

    class Response:
        status_code = 200
        headers = {"X-Scrapfly-Api-Cost": "12"}
        raw = SimpleNamespace(read=lambda *args, **kwargs: raw)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    class Session:
        cookies = SimpleNamespace(clear=lambda: None)

        def get(self, url, **kwargs):
            calls.append((url, kwargs))
            return Response()

        def post(self, *args, **kwargs):
            pytest.fail("Native URL extraction must not upload fetched HTML")

    monkeypatch.setattr("requests.Session", Session)
    monkeypatch.setattr(pipeline, "_RAW_SESSIONS", {})
    question = "Copy the requested value, including 中文. " * 20
    row = pipeline.provider_call(
        "scrapfly-json", "", "https://source.example/", "https://source.example/",
        timeout=120, schema=object_schema, task_prompt=question,
        native_options={"render_js": True, "asp": True, "cache": False},
    )
    url, kwargs = calls[0]
    params = parse_qs(urlsplit(url).query)
    assert params["url"] == ["https://source.example/"]
    assert params["render_js"] == ["true"] and params["asp"] == ["true"]
    assert params["cache"] == ["false"]
    assert "timeout" not in params and "retry" not in params
    assert "extraction_model" not in params and "extraction_template" not in params
    assert kwargs["timeout"] == 120 and kwargs["allow_redirects"] is False
    delivered = params["extraction_prompt"][0]
    assert delivered.startswith(question)
    schema = json.loads(delivered.split("JSON Schema:\n", 1)[1])
    assert schema["additionalProperties"] is False
    assert question in schema["properties"]["value"]["description"]
    assert pipeline.normalize("scrapfly-json", row["response"], schema=object_schema) == fields
    assert row["request"]["task_prompt"]["text"] == question
    assert "synthetic" not in json.dumps(row)
    assert len(calls) == 1


@pytest.mark.parametrize("native", ["invalid JSON", [1, 2], None])
def test_scrapfly_does_not_repair_non_object_output(native):
    payload = {"result": {"extracted_data": {"data": native}}}
    assert pipeline.normalize("scrapfly-json", payload, preserve_native_types=True) is None


def test_scrapegraph_native_js_and_question(monkeypatch, object_schema):
    monkeypatch.setenv("SGAI_API_KEY", "synthetic")
    calls = []

    def send(url, **kwargs):
        calls.append((url, kwargs))
        return HttpResponse(200, url, {}, b'{"json":{"value":"answer","extra":1}}')

    monkeypatch.setattr(pipeline, "request", send)
    row = pipeline.provider_call(
        "scrapegraph-extract", "", "https://source.example/", "https://source.example/",
        schema=object_schema, task_prompt="Extract the value.",
        native_options={"input_route": "url", "fetchConfig": {"mode": "js", "stealth": True}},
    )
    url, call = calls[0]
    assert url == "https://v2-api.scrapegraphai.com/api/extract"
    assert call["json_body"]["fetchConfig"] == {"mode": "js", "stealth": True}
    assert call["json_body"]["prompt"] == "Extract the value."
    assert call["json_body"]["url"] == "https://source.example/"
    assert "html" not in call["json_body"]
    assert pipeline.normalize("scrapegraph-extract", row["response"], schema=object_schema) == {
        "value": "answer", "extra": 1,
    }


@pytest.mark.parametrize("method,options", [
    ("scrapegraph-extract", {"fetchConfig": {"mode": "invented"}}),
    ("scrapegraph-extract", {"fetchConfig": {"timeout": 100000}}),
    ("scrapfly-json", {"render_js": "true"}),
    ("scrapfly-json", {"timeout": 100}),
    ("scrapegraph-extract", {"input_route": "url", "fetchConfigByMediaType": {
        "text/html": {"stealth": "true"}
    }}),
])
def test_native_configuration_rejects_unsupported_overrides(method, options):
    with pytest.raises(ValueError):
        pipeline.validate_native_options(method, options)


def test_large_response_retains_answer_after_html(monkeypatch, object_schema):
    monkeypatch.setenv("SCRAPFLY_API_KEY", "synthetic")
    from urllib3.response import HTTPResponse

    body = json.dumps({"result": {
        "content": "a" * 10_000_001,
        "extracted_data": {"data": {"value": "last"}},
    }}).encode()

    class Reply:
        status_code = 200
        headers = {}

        def __init__(self):
            self.raw = HTTPResponse(
                body=io.BytesIO(gzip.compress(body, compresslevel=1)),
                headers={"Content-Encoding": "gzip"}, preload_content=False,
            )

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    session = SimpleNamespace(cookies={}, get=lambda *a, **kw: Reply())
    monkeypatch.setattr(pipeline, "_RAW_SESSIONS", {"scrapfly-json": session})
    row = pipeline.provider_call("scrapfly-json", "", "https://example.org",
                                 "https://example.org", schema=object_schema)
    assert row["response_text"].encode() == body
    assert pipeline.normalize("scrapfly-json", row["response"], schema=object_schema) == {
        "value": "last"
    }

    monkeypatch.setattr(pipeline, "PROVIDER_RESPONSE_BYTES", len(body) - 1)
    row = pipeline._execute_collection_call((
        "scrapfly-json", "", "https://example.org", "https://example.org",
        {"schema": object_schema}, None, {}, False, True, {},
    ))
    assert row["execution_blocked"] and row["state"] == "call_error"
    assert "max_bytes" in row["error"] and "response" not in row


def test_media_routing_uses_public_request_without_answers(tmp_path, monkeypatch, object_schema):
    monkeypatch.setenv("SGAI_API_KEY", "synthetic")
    bodies = []

    def send(url, **kwargs):
        bodies.append(kwargs["json_body"])
        return HttpResponse(200, url, {}, b'{}')

    monkeypatch.setattr(pipeline, "request", send)
    name = "requests/example.json"
    request = {"url": "https://example.org", "query": "Copy the value.", "schema": object_schema}
    path = tmp_path / "dataset" / name
    pipeline.save_json(path, request)
    manifest = {"files": {name: {"sha256": pipeline.digest(path.read_bytes())}}}
    item = pipeline.dispatch_inputs(tmp_path, manifest, ["example"])["example"]
    options = {"input_route": "url", "fetchConfig": {"mode": "js"},
               "fetchConfigByMediaType": {"application/pdf": {}}}
    for media in ("application/pdf", "text/html"):
        row = pipeline.provider_call(
            "scrapegraph-extract", "", item["url"], item["url"], home=tmp_path,
            schema=item["schema"], task_prompt=item["query"], source_media_type=media,
            native_options=options,
        )
        assert row["request"]["source_media_type"] == media
    assert "fetchConfig" not in bodies[0] and bodies[1]["fetchConfig"] == {"mode": "js"}
    assert bodies[0]["prompt"] == request["query"]
    assert options["fetchConfig"] == {"mode": "js"}
    pipeline.save_json(path, {**request, "answer": "secret"})
    with pytest.raises(ValueError, match="changed"):
        pipeline.dispatch_inputs(tmp_path, manifest, ["example"])
    manifest["files"][name]["sha256"] = pipeline.digest(path.read_bytes())
    with pytest.raises(ValueError, match="Unexpected"):
        pipeline.dispatch_inputs(tmp_path, manifest, ["example"])


def test_quota_denial_does_not_match_page_or_answer():
    error = {"code": "ERR::SCRAPE::QUOTA_LIMIT_REACHED"}
    row = {"http_status": 429, "response": {"result": {"error": error}}}
    assert pipeline.access_blocker(row) == "quota_or_permission"
    for key in ("content", "extracted_data"):
        assert pipeline.access_blocker({
            "http_status": 429, "response": {"result": {key: {"error": error}}}
        }) is None
