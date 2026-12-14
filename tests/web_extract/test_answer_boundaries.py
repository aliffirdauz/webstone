"""Native JSON survives collection without changing the benchmark's acceptance rules."""

import copy
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from harness.http_client import HttpResponse
from harness.web_extract import pipeline, queries
from harness.web_extract.self_hosted import extraction_model

REGISTRY = Path(__file__).parents[2] / 'src/harness/benchmarks/scoring-regressions.json'
CONTROLS = json.loads(REGISTRY.read_text(encoding="utf-8"))[
    'web_extract']['native-json-preservation']


@pytest.mark.parametrize('control', CONTROLS, ids=lambda value: value['id'])
@pytest.mark.parametrize('unit', ['query', 'page'])
def test_native_json_controls_keep_the_public_scorer_and_predicate(control, unit):
    query = control['query']
    original = copy.deepcopy(query['schema'])
    model = extraction_model(original)
    assert model.model_json_schema() == original
    try:
        value = model.model_validate(control['prediction']).model_dump(mode='json')
    except ValidationError:
        value = None
    if value is not None:
        assert value == control['prediction']
    assert original == query['schema']
    prediction = {query['id']: value} if unit == 'page' else value
    truth = {'case': {'task': {'unit': unit, 'page_id': 'page', 'queries': [query]}}}
    result = queries.score(truth, {'case': prediction})
    assert result['queries'][0]['accepted'] is control['expected']
    assert result['requests'][0]['accepted'] is control['expected']


@pytest.mark.parametrize('field', ['public_token_label', 'cookie_policy'])
def test_declared_answer_fields_survive_both_redaction_boundaries(field, monkeypatch):
    monkeypatch.setenv('BROWSERBASE_API_KEY', 'active-secret-for-test')
    schema = {'type': 'object', 'properties': {field: {'type': 'string'}},
              'required': [field], 'additionalProperties': False}
    payload = {'statusCode': 200, 'content': {field: 'Public example'},
               'access_token': 'unsolicited-secret', 'precision': 0.1}
    raw = json.dumps(payload).replace('0.1', '0.1234567890123456789')
    with patch.object(pipeline, 'request', return_value=HttpResponse(
            200, 'https://api.example', {}, raw.encode())):
        row = pipeline.provider_call('browserbase-json', 'input', 'https://source.example',
                                     'https://snapshot.example', schema=schema)
    retained = pipeline.redact(row, answer_fields=pipeline.answer_fields(row['request']['schema']))
    assert retained['response']['content'] == {field: 'Public example'}
    assert json.loads(retained['response_text'])['content'] == {field: 'Public example'}
    assert 'unsolicited-secret' not in json.dumps(retained)
    assert '0.1234567890123456789' in retained['response_text']
    query = {'id': 'public-label', 'schema': schema, 'answer': {field: 'Public example'}}
    actual = queries.scored_prediction({'method': 'browserbase-json', **retained}, {})
    result = queries.score({'case': {'task': {'unit': 'query', 'page_id': 'page',
                                            'queries': [query]}}}, {'case': actual})
    assert result['query_accuracy']['rate'] == 1


def test_active_credentials_are_still_redacted_inside_declared_page_data(monkeypatch):
    secret = 'active-credential-example'
    monkeypatch.setenv('BROWSERBASE_API_KEY', secret)
    schema = {'type': 'object', 'properties': {'api_key': {'type': 'string'}}}
    fields = pipeline.answer_fields(schema)
    for value in ({'api_key': secret}, {'nested': [{'api_key': secret}]}):
        assert secret not in json.dumps(pipeline.redact(value, answer_fields=fields))
        assert secret not in pipeline.redact_json_text(json.dumps(value), answer_fields=fields)
    assert pipeline.redact({'api_key': 'unrequested-secret'}) == {'api_key': '[REDACTED]'}


def test_nested_unique_arrays_preserve_order_and_reject_duplicates():
    schema = {'type': 'object', 'properties': {'groups': {'type': 'array', 'uniqueItems': True,
              'items': {'type': 'object', 'properties': {'tags': {'type': 'array',
                         'uniqueItems': True, 'items': {'type': 'string'}}},
                        'required': ['tags'], 'additionalProperties': False}}},
              'required': ['groups'], 'additionalProperties': False}
    value = {'groups': [{'tags': ['z', 'a']}, {'tags': ['c', 'b']}]}
    model = extraction_model(schema)
    assert model.model_validate(value).model_dump(mode='json') == value
    for invalid in ({'groups': [{'tags': ['z', 'z']}]}, {'groups': [value['groups'][0]] * 2}):
        assert model.model_validate(invalid).model_dump(mode='json') == invalid
        from jsonschema import Draft202012Validator
        assert not Draft202012Validator(schema).is_valid(invalid)


def test_lossless_model_resolves_local_references_and_keeps_native_json_types():
    schema = {'type': 'object', '$defs': {'value': {'type': ['number', 'boolean', 'null']}},
              'properties': {'values': {'type': 'array', 'items': {'$ref': '#/$defs/value'}}},
              'required': ['values'], 'additionalProperties': False}
    model = extraction_model(schema)
    value = {'values': [False, 0, None, 1.25]}
    assert model.model_json_schema() == schema
    assert model.model_validate(value).model_dump(mode='json') == value
    invalid = {'values': ['0']}
    assert model.model_validate(invalid).model_dump(mode='json') == invalid
    from jsonschema import Draft202012Validator
    assert not Draft202012Validator(schema).is_valid(invalid)


@pytest.mark.parametrize('field', [
    'api_key', 'access_token', 'password', 'authorization', 'cookies'
])
def test_unknown_credentials_remain_redacted_even_when_schema_declares_them(field):
    fields = pipeline.answer_fields({'type': 'object', 'properties': {field: {'type': 'string'}}})
    value = {field: 'unknown-private-credential'}
    assert pipeline.redact(value, answer_fields=fields)[field] == '[REDACTED]'
    assert 'unknown-private-credential' not in pipeline.redact_json_text(
        json.dumps(value), answer_fields=fields)


# Independent reference copied byte for byte from e8d6c459. Its recursive name
# resolves inside its own namespace, never to the optimized candidate.
LEGACY_REDACT_JSON_TEXT = r'''def redact_json_text(text, *, answer_fields=frozenset()):
    """Redact JSON value spans without reserializing unrelated numeric lexemes."""
    decoder = json.JSONDecoder()
    parts, cursor = [], 0
    for token in re.finditer(r'"(?:\\.|[^"\\])*"', text):
        if token.start() < cursor:
            continue
        colon = re.match(r"\s*:\s*", text[token.end():])
        try:
            key = json.loads(token.group())
        except ValueError:
            continue
        if colon is None or not _sensitive_key(key, answer_fields=answer_fields):
            clean = (redact_json_text(key, answer_fields=answer_fields)
                     if '"' in key else redact(key))
            if clean != key:
                parts.extend((text[cursor:token.start()], json_dumps(clean, ensure_ascii=False)))
                cursor = token.end()
            continue
        start = token.end() + colon.end()
        try:
            _, end = decoder.raw_decode(text, start)
            suffix = text[end:].lstrip()
            if suffix and suffix[0] not in ",}]":
                end = len(text)
        except ValueError:
            # A malformed sensitive value must not fall back to unredacted text.
            end = len(text)
        parts.extend((text[cursor:start], '"[REDACTED]"'))
        cursor = end
    parts.append(text[cursor:])
    return redact("".join(parts))
'''


@pytest.fixture
def legacy_json_redactor(monkeypatch):
    monkeypatch.setattr(
        pipeline.os,
        "environ",
        {
            "BROWSERBASE_API_KEY": "synthetic-active-credential",
            "EXAMPLE_SECRET": 'synthetic-escaped-"\\credential',
        },
    )
    namespace = dict(vars(pipeline))
    exec(compile(LEGACY_REDACT_JSON_TEXT, "frozen-redaction-reference", "exec"), namespace)
    return namespace["redact_json_text"]


@pytest.mark.parametrize(
    "text",
    [
        '{"ordinary":1.2300000000000001,"token":"private","next":1e+03}',
        '{"nested":[{"password":{"inner":[false,null,1]}},{"cookie_policy":"Public example"}]}',
        '{"quoted\\"key":"a\\"b","escaped":"\\u0054oken","authorization":"private"}',
        json.dumps({"payload": json.dumps({"embedded": json.dumps({"token": "private"})})}),
        '{"token":',
        '{"token": [unclosed',
        '{"token": "unterminated',
        '{"token":1e+bad,"remaining":"must also be hidden"}',
        '{"token":false trailing content',
        '{"token":null}',
        '{"token":[]} ',
        '{"not\\qvalid":123,"token":"private"}',
        '{"public_token_label":"Public example","api_key_label":"synthetic-active-credential"}',
        json.dumps({"note": 'synthetic-escaped-"\\credential'}),
        'plain text with "password" but no colon',
        "",
    ],
)
@pytest.mark.parametrize("declared", [False, True])
def test_positional_redaction_matches_independent_legacy_bytes(
    text, declared, legacy_json_redactor
):
    fields = (
        pipeline.answer_fields({"properties": {"public_token_label": {}, "api_key_label": {}}})
        if declared
        else frozenset()
    )
    expected = legacy_json_redactor(text, answer_fields=fields)
    actual = pipeline.redact_json_text(text, answer_fields=fields)
    assert actual.encode("utf-8", "surrogatepass") == expected.encode("utf-8", "surrogatepass")


@pytest.mark.parametrize("ending", [',"keep":1.0000000000000001}', "}", "]", "", "bad suffix"])
def test_positional_redaction_preserves_all_unicode_whitespace_semantics(
    ending, legacy_json_redactor
):
    whitespace = "".join(chr(code) for code in range(0x110000) if chr(code).isspace())
    text = (
        '{"prefix":"unchanged","token"'
        + whitespace
        + ":"
        + whitespace
        + '"private"'
        + whitespace
        + ending
    )
    assert pipeline.redact_json_text(text) == legacy_json_redactor(text)


@pytest.mark.parametrize("value", [None, 7, [], b'{"token":"private"}'])
def test_positional_redaction_preserves_type_errors(value, legacy_json_redactor):
    with pytest.raises(TypeError) as original:
        legacy_json_redactor(value)
    with pytest.raises(TypeError) as current:
        pipeline.redact_json_text(value)
    assert str(current.value) == str(original.value)


def test_large_redaction_and_capture_receipts_match_legacy(legacy_json_redactor):
    text = "{" + ",".join(
        json.dumps("field" + str(index)) + ":" + json.dumps("x" * 4096) for index in range(512)
    )
    text += ',"precision":1.234567890123456789,"token":"private"}'
    expected = legacy_json_redactor(text)
    actual = pipeline.redact_json_text(text)
    assert actual == expected
    assert "1.234567890123456789" in actual
    assert '"private"' not in actual
    row = {
        "request": {"schema": {"properties": {"public_token_label": {}}}},
        "response_text": (
            '{"public_token_label":"Public example",'
            '"password":"synthetic-active-credential"}'
        ),
        "response": {"payload": json.dumps({"token": "private", "value": 1.25})},
    }
    with patch.object(pipeline, "redact_json_text", legacy_json_redactor):
        old_receipt = pipeline.capture_public_redactions(row)
    assert pipeline.capture_public_redactions(row) == old_receipt
