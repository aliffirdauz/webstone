"""Native hosted routes preserve questions, schemas and provider answers."""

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


@pytest.mark.parametrize("extract_from", ["browserHtml", "httpResponseBody"])
def test_zyte_native_browser_keeps_limits_unset(monkeypatch, object_schema, extract_from):
    monkeypatch.setenv("ZYTE_API_KEY", "synthetic")
    bodies = []

    def send(url, **kwargs):
        bodies.append(kwargs["json_body"])
        return HttpResponse(200, url, {}, b'{}')

    monkeypatch.setattr(pipeline, "request", send)
    pipeline.provider_call(
        "zyte-custom", "", "https://source.example/", "https://source.example/",
        schema=object_schema, task_prompt="Extract the value.",
        native_options={"input_route": "url", "extractFrom": extract_from},
    )
    assert bodies[0]["pageContentOptions"] == {"extractFrom": extract_from}
    assert "customAttributesOptions" not in bodies[0]
    assert "userHtml" not in json.dumps(bodies[0])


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
    ("zyte-custom", {"extractFrom": "invented"}),
    ("scrapegraph-extract", {"fetchConfig": {"mode": "invented"}}),
    ("scrapegraph-extract", {"fetchConfig": {"timeout": 100000}}),
    ("scrapfly-json", {"render_js": "true"}),
    ("scrapfly-json", {"timeout": 100}),
])
def test_native_configuration_rejects_unsupported_overrides(method, options):
    with pytest.raises(ValueError):
        pipeline.validate_native_options(method, options)


def test_zyte_long_questions_stop_before_api(monkeypatch, object_schema):
    monkeypatch.setenv("ZYTE_API_KEY", "synthetic")
    monkeypatch.setattr(pipeline, "request", lambda *a, **kw: pytest.fail("No API call allowed"))
    with pytest.raises(ValueError, match="300-character"):
        pipeline.provider_call(
            "zyte-custom", "", "https://source.example/", "https://source.example/",
            schema=object_schema, task_prompt="Question " * 50,
            native_options={"input_route": "url", "extractFrom": "browserHtml"},
        )
