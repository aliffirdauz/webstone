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
