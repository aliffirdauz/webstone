"""Public preparation, native-query delivery and source-specific answer acceptance."""

import copy
import importlib.util
import json
from decimal import Decimal
from pathlib import Path

import pytest

from harness.web_extract import pipeline, queries, query_contract
from harness.web_extract.cli import main

pytestmark = pytest.mark.usefixtures("stubbed_serial_collection")


@pytest.mark.parametrize("unit", ["query", "page"])
def test_registered_source_gates_cannot_qualify_even_matching_facts(tmp_path, unit):
    from pathlib import Path

    registry = Path(__file__).resolve().parents[2] / (
        "src/harness/benchmarks/scoring-regressions.json"
    )
    controls = pipeline.read_json(registry)["web_extract"]["source-access-interstitial"]
    for control in controls:
        folder = tmp_path / control["id"]
        folder.mkdir()
        source = catalog(folder)
        data = pipeline.read_json(source)
        data["pages"] = data["pages"][:1]
        original = (folder / "article.html").read_bytes()
        if control["kind"] == "cerberus":
            marker = (
                '<title>Cerberus Challenge</title>'
                '<script id="challenge-script" x-challenge="synthetic" type="module" '
                'src="/.cerberus/static/assets/main-example.js"></script>'
            )
        else:
            marker = (
                '<h1>环境异常</h1><a id="js_verify">去验证</a>'
                '<script>var PAGE_MID="mmbizwap:secitptpage/verify.html";</script>'
            )
        if control["expected"]:
            import html

            marker = "<aside>Verification technology explained:<pre>" + html.escape(marker) + (
                "</pre></aside>"
            )
        raw = original.replace(b"<main", marker.encode() + b"<main", 1)
        (folder / "article.html").write_bytes(raw)
        data["pages"][0]["source"]["sha256"] = pipeline.digest(raw)
        pipeline.save_json(source, data)
        home = folder / "home"
        if control["expected"]:
            queries.prepare(home, source, unit=unit)
            truth = pipeline.read_json(home / "dataset/dataset/ground-truth.json")
            assert queries.score(truth, {cid: case["values"] for cid, case in truth.items()})[
                "query_accuracy"
            ]["rate"] == 1
        else:
            with pytest.raises(ValueError, match="access.*gate|verification page"):
                queries.prepare(home, source, unit=unit)


def schema(properties):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def source_representation_controls():
    registry = Path(__file__).resolve().parents[2] / (
        'src/harness/benchmarks/scoring-regressions.json')
    return json.loads(registry.read_text(encoding='utf-8'))[
        'web_extract']['source-json-representation']


@pytest.mark.parametrize('unit', ['query', 'page'])
@pytest.mark.parametrize('control', source_representation_controls(), ids=lambda c: c['id'])
def test_json_source_representation_binds_document_identity_and_body(tmp_path, unit, control):
    mutation = control['mutation']
    source = catalog(tmp_path)
    value = pipeline.read_json(source)
    value['pages'] = value['pages'][:1]
    page = value['pages'][0]
    raw = (tmp_path / page['source']['input']).read_bytes()
    response = {'documents': [{'canonical': page['url'], 'html': raw.decode('utf-8')}],
                'metadata': {'capture': 'first'}}
    binding = {'input': 'authority.json', 'sha256': '',
               'identity_path': ['documents', 0, 'canonical'],
               'body_path': ['documents', 0, 'html']}
    original = json.dumps(response).encode('utf-8')
    if mutation == 'metadata_only':
        response['metadata']['capture'] = 'second'
    elif mutation == 'wrong_url':
        response['documents'][0]['canonical'] = 'https://source.example/another'
    elif mutation == 'wrong_body':
        response['documents'][0]['html'] += '<!-- old facts still present -->'
    elif mutation == 'missing_body':
        del response['documents'][0]['html']
    elif mutation == 'invalid_path':
        binding['body_path'] = ['documents', False, 'html']
    encoded = json.dumps(response).encode('utf-8')
    if mutation == 'duplicate_identity':
        encoded = encoded.replace(b'"canonical":', b'"canonical": "ambiguous", "canonical":', 1)
    binding['sha256'] = pipeline.digest(original if mutation == 'stale_response_hash' else encoded)
    if mutation == 'stale_response_hash':
        encoded += b'\n'
    (tmp_path / 'authority.json').write_bytes(encoded)
    page['source']['representation'] = binding
    pipeline.save_json(source, value)
    home = tmp_path / 'home'
    if not control['expected']:
        with pytest.raises(ValueError, match='representation'):
            queries.prepare(home, source, unit=unit)
        return
    queries.prepare(home, source, unit=unit)
    provenance = pipeline.read_json(home / 'dataset/provenance.json')
    truth = pipeline.read_json(home / 'dataset/dataset/ground-truth.json')
    assert queries.score(truth, {cid: row['values'] for cid, row in truth.items()})[
        'query_accuracy']['rate'] == 1
    relocated = tmp_path / 'relocated'
    home.rename(relocated)
    for cid, receipt in provenance.items():
        qualified = copy.deepcopy(page)
        qualified['source'] = receipt['qualification']['source']
        frozen = qualified['source']['representation']
        assert frozen['input'] == f'references/{cid}/representation.json'
        assert (relocated / 'dataset' / frozen['input']).read_bytes() == encoded
        queries.qualify_page(qualified, relocated / 'dataset')


def test_json_source_representation_receipt_is_not_served_as_input(tmp_path, monkeypatch):
    import http.server
    import threading

    from harness.http_client import request

    source = catalog(tmp_path)
    value = pipeline.read_json(source)
    value['pages'] = value['pages'][:1]
    page = value['pages'][0]
    raw = (tmp_path / page['source']['input']).read_bytes()
    response = json.dumps({'url': page['url'], 'html': raw.decode('utf-8')}).encode()
    (tmp_path / 'authority.json').write_bytes(response)
    page['source']['representation'] = {
        'input': 'authority.json', 'sha256': pipeline.digest(response),
        'identity_path': ['url'], 'body_path': ['html'],
    }
    pipeline.save_json(source, value)
    home = tmp_path / 'home'
    queries.prepare(home, source, unit='page')
    server_type = http.server.ThreadingHTTPServer
    servers = []

    def start_server(address, handler):
        server = server_type(('127.0.0.1', 0), handler)
        servers.append(server)
        serve = server.serve_forever
        server.serve_forever = lambda: threading.Thread(target=serve, daemon=True).start()
        return server

    monkeypatch.setattr(http.server, 'ThreadingHTTPServer', start_server)
    pipeline.serve_fixtures(home, port=0)
    server = servers[0]
    try:
        origin = f'http://127.0.0.1:{server.server_port}'
        assert request(origin + '/article.html').body == raw
        assert request(origin + '/references/article/representation.json').status == 404
        assert request(origin + '/dataset/ground-truth.json').status == 404
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize('field,value', [
    ('input', None), ('sha256', 1), ('identity_path', 'url'), ('body_path', []),
])
def test_json_source_representation_rejects_malformed_bindings(tmp_path, field, value):
    source = catalog(tmp_path)
    definition = pipeline.read_json(source)
    page = definition['pages'][0]
    raw = (tmp_path / page['source']['input']).read_bytes()
    response = json.dumps({'url': page['url'], 'html': raw.decode('utf-8')}).encode()
    (tmp_path / 'authority.json').write_bytes(response)
    binding = {'input': 'authority.json', 'sha256': pipeline.digest(response),
               'identity_path': ['url'], 'body_path': ['html']}
    binding[field] = value
    page['source']['representation'] = binding
    pipeline.save_json(source, definition)
    with pytest.raises(ValueError, match='representation'):
        queries.prepare(tmp_path / 'invalid', source)


def catalog(root):
    article = b"""<html><nav>Site navigation: header-only</nav><main id="story">
    <h1>Harbor Research</h1><p id="org">Harbor Lab</p><p id="trials">40</p>
    <section id="contact">No contact is supplied.</section></main></html>"""
    static = b"""<html><header>Catalog</header><section id="products"></section>
    <script>fetch('/api/products').then(renderProducts)</script></html>"""
    rendered = b"""<html><header>Catalog</header><section id="products"><article>
    <h2>Desk Lamp</h2><p class="price">\xc2\xa329.50</p></article></section></html>"""
    sources = {}
    for name, raw in (("article", article), ("static", static), ("rendered", rendered)):
        (root / (name + ".html")).write_bytes(raw)
        sources[name] = pipeline.digest(raw)
    base = {
        "source_versions": {"synthetic": "1" * 40},
        "selection": {"purpose": "synthetic controls"},
        "schema": "web-extract-query-catalog/1",
        "id": "synthetic-query-catalog",
        "name": "Synthetic query contracts",
        "repository": "example/synthetic",
        "source_license": "Synthetic fixture only",
        "input_mode": "snapshot",
    }
    pages = [
        {
            "id": "article",
            "url": "https://source.example/article",
            "content_kind": "article",
            "required_characteristics": ["article_body"],
            "source": {
                "input": "article.html",
                "sha256": sources["article"],
                "annotation_status": "verified",
            },
            "regions": [
                {
                    "id": "body",
                    "primary": True,
                    "selector": "//main[@id='story']",
                    "characteristics": ["article_body"],
                },
                {"id": "nav", "primary": False, "selector": "//nav", "characteristics": []},
            ],
            "queries": [
                {
                    "id": "research",
                    "query": "From the article body extract the organization and trial count.",
                    "schema": schema(
                        {"organization": {"type": "string"}, "trials": {"type": "integer"}}
                    ),
                    "answer": {"organization": "Harbor Lab", "trials": 40},
                    "selection": {
                        "region_id": "body",
                        "rationale": "The study's organization and trial count are article facts.",
                    },
                    "evidence": {
                        "leaves": [
                            {
                                "pointer": "/organization",
                                "selector": ".//p[@id='org']",
                                "raw_value": "Harbor Lab",
                            },
                            {
                                "pointer": "/trials",
                                "selector": ".//p[@id='trials']",
                                "raw_value": "40",
                            },
                        ],
                        "negative_answers": [{"organization": "header-only", "trials": 0}],
                    },
                },
                {
                    "id": "contact",
                    "query": "Extract the article's contact email; null when no email is supplied.",
                    "schema": schema({"email": {"type": ["string", "null"]}}),
                    "answer": {"email": None},
                    "selection": {
                        "region_id": "body",
                        "rationale": "Check an absent contact field inside the article body.",
                    },
                    "evidence": {
                        "absences": [
                            {"pointer": "/email", "selector": ".//a[starts-with(@href, 'mailto:')]"}
                        ],
                        "negative_answers": [{"email": "invented@example.com"}],
                    },
                },
            ],
        },
        {
            "id": "catalog",
            "url": "https://source.example/products",
            "content_kind": "product_catalog",
            "required_characteristics": ["javascript"],
            "source": {
                "input": "static.html",
                "sha256": sources["static"],
                "rendered_input": "rendered.html",
                "rendered_sha256": sources["rendered"],
                "annotation_status": "verified",
            },
            "regions": [
                {
                    "id": "products",
                    "primary": True,
                    "selector": "//section[@id='products']/article",
                    "characteristics": ["javascript", "product_records"],
                }
            ],
            "queries": [
                {
                    "id": "product",
                    "query": "Extract the rendered product name and price in GBP.",
                    "schema": schema({"name": {"type": "string"}, "price_gbp": {"type": "number"}}),
                    "answer": {"name": "Desk Lamp", "price_gbp": 29.5},
                    "selection": {
                        "region_id": "products",
                        "rationale": "The product records appear after asynchronous rendering.",
                    },
                    "evidence": {
                        "leaves": [
                            {"pointer": "/name", "selector": ".//h2", "raw_value": "Desk Lamp"},
                            {
                                "pointer": "/price_gbp",
                                "selector": ".//p[@class='price']",
                                "raw_value": "£29.50",
                            },
                        ],
                        "negative_answers": [{"name": "Catalog", "price_gbp": 0}],
                    },
                }
            ],
        },
    ]
    for page in pages:
        page["source"].update(observed_at="2026-01-01T00:00:00Z", method="Synthetic source fixture")
    path = root / "catalog.json"
    pipeline.save_json(path, {**base, "pages": pages})
    return path


def prepare(tmp_path, unit="query", *, draft=False):
    source = catalog(tmp_path)
    if not draft:
        data = pipeline.read_json(source)
        frozen = data["pages"][1]
        frozen["required_characteristics"] = ["product_records"]
        frozen["source"]["input"] = "rendered.html"
        frozen["source"]["sha256"] = frozen["source"]["rendered_sha256"]
        pipeline.save_json(source, data)
    home = tmp_path / (unit + ("-draft" if draft else ""))
    main(
        [
            "--home",
            str(home),
            "prepare",
            "--benchmark",
            "queries",
            "--source",
            str(source),
            "--unit",
            unit,
            *(["--draft"] if draft else []),
        ]
    )
    return source, home


@pytest.mark.parametrize("unit,count", [("query", 3), ("page", 2)])
def test_prepare_units_keep_url_characteristics_and_answers_bound(tmp_path, unit, count):
    _, home = prepare(tmp_path, unit)
    manifest = pipeline.validate_dataset(home)
    assert manifest["cases"] == count and manifest["task_unit"] == unit
    truth = pipeline.read_json(home / "dataset/dataset/ground-truth.json")
    assert len(truth) == count
    assert sum(len(case["task"]["queries"]) for case in truth.values()) == 3
    for case in truth.values():
        assert case["url"].startswith("https://source.example/")
        assert case["query"] and case["task"]["required_characteristics"]
    assert any(
        name.startswith("references/") and name.endswith("rendered.html")
        for name in manifest["files"]
    )
    assert (
        queries.score(truth, {cid: case["values"] for cid, case in truth.items()})[
            "query_accuracy"
        ]["rate"]
        == 1
    )
    spec = importlib.util.spec_from_file_location(
        "frozen_query_evaluator", home / "dataset/evaluate.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert (
        module.score(truth, {cid: case["values"] for cid, case in truth.items()})[
            "page_all_correct"
        ]["rate"]
        == 1
    )


def test_draft_export_cannot_enter_collection(tmp_path):
    source, home = prepare(tmp_path, "page", draft=True)
    requests = pipeline.read_json(home / "requests.json")
    assert len(requests) == 2
    assert all(set(case["input"]) == {"url", "query", "schema"} for case in requests)
    assert "answer" not in requests[0]["input"]
    with pytest.raises(ValueError, match="Draft query catalogs"):
        pipeline.validate_dataset(home)


@pytest.mark.parametrize(
    "mutation,match",
    [
        ("navigation", "primary content"),
        ("static-characteristic", "characteristics"),
        ("no-render", "Dynamic tasks"),
        ("present-before-js", "Dynamic tasks"),
        ("wrong-evidence", "evidence"),
        ("missing-control", "controls"),
        ("unverified", "annotation verification"),
        ("judge", "model judges"),
    ],
)
def test_characteristic_and_primary_content_admission(tmp_path, mutation, match):
    source = catalog(tmp_path)
    value = pipeline.read_json(source)
    article, dynamic = value["pages"]
    if mutation == "navigation":
        article["queries"][0]["selection"]["region_id"] = "nav"
    elif mutation == "static-characteristic":
        dynamic["regions"][0]["characteristics"] = ["product_records"]
    elif mutation == "no-render":
        del dynamic["source"]["rendered_input"]
    elif mutation == "present-before-js":
        dynamic["source"]["input"] = "rendered.html"
        dynamic["source"]["sha256"] = dynamic["source"]["rendered_sha256"]
    elif mutation == "wrong-evidence":
        article["queries"][0]["evidence"]["leaves"][0]["raw_value"] = "Wrong Organization"
    elif mutation == "missing-control":
        article["queries"][0]["evidence"]["negative_answers"] = []
    elif mutation == "unverified":
        article["source"]["annotation_status"] = "draft"
    elif mutation == "judge":
        article["queries"][0]["judge"] = {"model": "unspecified"}
    pipeline.save_json(source, value)
    with pytest.raises(ValueError, match=match):
        pipeline.prepare(tmp_path / "home", benchmark="queries", source=source)


@pytest.mark.parametrize("unit", ["query", "page"])
def test_query_verdicts_survive_packaging_and_wrong_sibling(tmp_path, unit):
    _, home = prepare(tmp_path, unit)
    truth = pipeline.read_json(home / "dataset/dataset/ground-truth.json")
    predictions = {cid: copy.deepcopy(case["values"]) for cid, case in truth.items()}
    target = next(
        cid for cid, case in truth.items() if case["task"]["queries"][0]["id"] == "research"
    )
    bad = predictions[target] if unit == "query" else predictions[target]["research"]
    bad["trials"] = 0
    result = queries.score(truth, predictions)
    assert result["query_accuracy"] == {"accepted": 2, "total": 3, "rate": 2 / 3}
    assert result["page_all_correct"]["accepted"] == 1
    assert next(row for row in result["queries"] if row["query_id"] == "contact")["accepted"]


@pytest.mark.parametrize("raw", ['{"x": 1, "x": 2}', '{"x": NaN}', "```json\n{}\n```"])
def test_native_invalid_json_cannot_become_valid_after_projection(raw):
    with pytest.raises(ValueError):
        query_contract.strict_json(raw)
    assert "non_json_response" in pipeline.decoded_response(raw)


def test_native_decimal_values_and_types_are_preserved_for_scoring():
    value = queries.scored_prediction(
        {
            "method": "cloudflare-json",
            "response_text": '{"result":{"price":1234567890.123456789,"sku":"0007"}}',
        },
        {},
    )
    assert value == {"price": Decimal("1234567890.123456789"), "sku": "0007"}


def test_record_relationship_order_duplicates_and_empty_selections():
    row_schema = schema({"company": {"type": "string"}, "contact": {"type": "string"}})
    query = {
        "id": "companies",
        "schema": schema({"companies": {"type": "array", "items": row_schema}}),
        "answer": {
            "companies": [{"company": "A", "contact": "Ada"}, {"company": "B", "contact": "Grace"}]
        },
    }
    swapped = {
        "companies": [{"company": "A", "contact": "Grace"}, {"company": "B", "contact": "Ada"}]
    }
    assert not query_contract.validate_query(query, swapped)["accepted"]
    reversed_rows = {"companies": list(reversed(query["answer"]["companies"]))}
    assert not query_contract.validate_query(query, reversed_rows)["accepted"]
    unordered = {**query, "equality": {"paths": {"/companies": {"array": "unordered"}}}}
    assert query_contract.validate_query(unordered, reversed_rows)["accepted"]
    reversed_rows["companies"].append(reversed_rows["companies"][0])
    assert not query_contract.validate_query(unordered, reversed_rows)["accepted"]
    empty = {**query, "answer": {"companies": []}}
    assert query_contract.validate_query(empty, {"companies": []})["accepted"]
    assert not query_contract.validate_query(empty, query["answer"])["accepted"]


@pytest.mark.parametrize("scripts", [
    '<script>var data={"name":"Desk Lamp","price":"£29.50"};</script>',
    '<script>var name={"name":"Desk Lamp"};</script>'
    '<script>var price={"price":"£29.50"};</script>',
    '<script>var name={"name":"Desk Lamp"}; var price={"price":"£29.50"};</script>',
])
def test_javascript_classification_rejects_answers_already_embedded_in_static_script(
    tmp_path, scripts
):
    source = catalog(tmp_path)
    value = pipeline.read_json(source)
    page = value["pages"][1]
    path = tmp_path / page["source"]["input"]
    path.write_bytes(
        path.read_bytes()
        + scripts.encode('utf-8')
    )
    page["source"]["sha256"] = pipeline.digest(path.read_bytes())
    pipeline.save_json(source, value)
    with pytest.raises(ValueError, match="embedded in static source"):
        queries.prepare(tmp_path / "home", source)


@pytest.mark.parametrize(
    "incidental", [b'<meta content="1.0">', b'<script>var config={"version":1};</script>']
)
@pytest.mark.parametrize("count", [1, 9007199254740993])
def test_javascript_numeric_answer_requires_contextual_static_data(tmp_path, incidental, count):
    source = catalog(tmp_path)
    page = pipeline.read_json(source)["pages"][1]
    rawpath = tmp_path / page["source"]["input"]
    rawpath.write_bytes(
        b'<html><body><section id="products"></section>' + incidental + b'</body></html>'
    )
    page["source"]["sha256"] = pipeline.digest(rawpath.read_bytes())
    rendered = tmp_path / page["source"]["rendered_input"]
    rendered.write_bytes(
        (f'<html><body><section id="products"><article><p class="count">{count}</p>'
         '</article></section></body></html>').encode()
    )
    page["source"]["rendered_sha256"] = pipeline.digest(rendered.read_bytes())
    page["queries"] = [{
        "id": "count", "query": "Extract the rendered product count.",
        "schema": schema({"count": {"type": "integer"}}), "answer": {"count": count},
        "selection": page["queries"][0]["selection"],
        "evidence": {
            "leaves": [{
                "pointer": "/count", "selector": ".//p[@class='count']", "raw_value": str(count),
            }],
            "negative_answers": [{"count": 0}],
        },
    }]
    queries.qualify_page(page, tmp_path)
    rawpath.write_bytes(
        rawpath.read_bytes() + f'<script>var data={{"count":{count}.0}};</script>'.encode()
    )
    page["source"]["sha256"] = pipeline.digest(rawpath.read_bytes())
    with pytest.raises(ValueError, match="embedded in static source"):
        queries.qualify_page(page, tmp_path)


@pytest.mark.parametrize("separate_scopes", [False, True])
def test_source_inventory_keeps_unsupported_pages_and_checks_catalog_url_bindings(
    tmp_path, monkeypatch, separate_scopes
):
    from harness.benchmarks import data

    source = catalog(tmp_path)
    authored = pipeline.read_json(source)
    for page in authored["pages"]:
        page["source_task_ids"] = [page["id"]]
    pipeline.save_json(source, authored)
    tasks = {
        "cases": [{"id": p["id"], "url": p["url"], "track": "web"} for p in authored["pages"]]
        + [{"id": "pending", "url": "https://source.example/blocked", "track": "web"}]
    }
    task_path = tmp_path / "tasks.json"
    pipeline.save_json(task_path, tasks)
    selected = {
        "repository": "example/source",
        "revision": "a" * 40,
        "datasets": {
            "pages": {
                "path": "tasks.json",
                "count": 3,
                "sha256": pipeline.digest(task_path.read_bytes()),
            }
        },
    }
    monkeypatch.setattr(data, "binding", lambda _: selected)
    monkeypatch.setattr(data, "definition_path", lambda *args: task_path)
    catalogs = source
    if separate_scopes:
        first, second = copy.deepcopy(authored), copy.deepcopy(authored)
        first["pages"], second["pages"] = authored["pages"][:1], authored["pages"][1:]
        first["input_mode"] = "live"
        first_path, second_path = tmp_path / "live.json", tmp_path / "frozen.json"
        pipeline.save_json(first_path, first)
        pipeline.save_json(second_path, second)
        catalogs = [first_path, second_path]
    output = tmp_path / "inventory.json"
    summary = queries.source_inventory("synthetic", "pages", output, catalog=catalogs)
    assert summary["tasks"] == 3 and summary["authored_queries"] == 3
    rows = pipeline.read_json(output)["cases"]
    assert rows[-1]["state"] == "pending_page_inspection" and rows[-1]["queries"] == []
    if separate_scopes:
        assert len(pipeline.read_json(output)["catalogs"]) == 2
        main([
            "source-inventory", "--dataset", "synthetic", "--population", "pages",
            "--catalog", str(first_path), "--catalog", str(second_path),
            "--output", str(tmp_path / "cli-inventory.json"),
        ])
        assert pipeline.read_json(tmp_path / "cli-inventory.json")["summary"] == summary
        with pytest.raises(ValueError, match="same source page"):
            queries.source_inventory(
                "synthetic", "pages", tmp_path / "duplicate.json", catalog=[first_path, first_path]
            )
        first["pages"][0]["url"] = "https://wrong.example/"
        pipeline.save_json(first_path, first)
        with pytest.raises(ValueError, match="source task URL"):
            queries.source_inventory("synthetic", "pages", tmp_path / "bad.json", catalog=catalogs)
        return
    authored["pages"][0]["url"] = "https://wrong.example/"
    pipeline.save_json(source, authored)
    with pytest.raises(ValueError, match="source task URL"):
        queries.source_inventory("synthetic", "pages", tmp_path / "bad.json", catalog=source)


@pytest.mark.parametrize("static_rows,expected,embedded", [
    ([['A', 'Grace'], ['B', 'Ada']], [['A', 'Ada'], ['B', 'Grace']], False),
    ([['A', 'Ada'], ['B', 'Grace']], [['A', 'Ada'], ['B', 'Grace']], True),
    ([['A', 'Ada']], [['A', 'Ada'], ['A', 'Ada']], False),
    ([['A', 'Ada'], ['A', 'Ada']], [['A', 'Ada'], ['A', 'Ada']], True),
    ([['A', '{"x":1}']], [['A', '{"x":1}']], True),
    ([['A', '[1,2]']], [['A', '[1,2]']], True),
    ([['A', '{"nested":["quoted"]}']], [['A', '{"nested":["quoted"]}']], True),
])
@pytest.mark.parametrize("single_record", [False, True])
@pytest.mark.parametrize("encoding", ["object", "serialized-state", "serialized-rows"])
def test_embedded_record_support_preserves_associations_and_multiplicity(
    tmp_path, static_rows, expected, embedded, single_record, encoding
):
    source = catalog(tmp_path)
    page = pipeline.read_json(source)["pages"][0]
    page["required_characteristics"] = ["javascript"]
    page["regions"][0]["characteristics"] = ["javascript"]
    static = tmp_path / 'article.html'
    data = {'rows': [dict(company=a, contact=b) for a, b in static_rows]}
    if encoding == 'serialized-state':
        data = {'cache': json.dumps(data)}
    elif encoding == 'serialized-rows':
        data = {'rows': json.dumps(data['rows'])}
    static.write_text(
        '<html><main id="story"></main><script>var rows=' + json.dumps(data) + '</script></html>',
        encoding='utf-8',
    )
    rendered = tmp_path / 'rows.html'
    rendered.write_text(
        '<html><main id="story"><table>'
        + ''.join(f'<tr><td>{a}</td><td>{b}</td></tr>' for a, b in expected)
        + '</table></main></html>', encoding='utf-8',
    )
    page['source'].update(
        sha256=pipeline.digest(static.read_bytes()), rendered_input='rows.html',
        rendered_sha256=pipeline.digest(rendered.read_bytes()),
    )
    page['queries'] = [{
        'id':'rows', 'query':'Extract the rendered company and contact rows in order.',
        'schema':schema({'rows':{'type':'array','items':schema({
            'company':{'type':'string'},'contact':{'type':'string'},
        })}}),
        'answer':{'rows':[dict(company=a,contact=b) for a,b in expected]},
        'selection':{'region_id':'body','rationale':'The asynchronously rendered primary table.'},
        'evidence':{
            'record_regions':{f'/rows/{i}':{'target_index':0,'selector':f'.//tr[{i+1}]'}
                              for i in range(len(expected))},
            'leaves':[{'pointer':f'/rows/{i}/{key}','selector':f'./td[{column}]','raw_value':value}
                      for i,row in enumerate(expected)
                      for column,(key,value) in enumerate(
                          zip(['company','contact'],row,strict=True),1)],
            'negative_answers':[{'rows':[]}],
        },
    }]
    if single_record:
        question = page['queries'][0]
        question['query'] = 'Extract company and contact from the first rendered row.'
        question['schema'] = schema({'company':{'type':'string'},'contact':{'type':'string'}})
        question['answer'] = dict(company=expected[0][0],contact=expected[0][1])
        question['evidence'] = {
            'leaves':[{'pointer':'/'+key,'selector':f'.//tr[1]/td[{column}]','raw_value':value}
                      for column,(key,value) in enumerate(question['answer'].items(),1)],
            'negative_answers':[{'company':'Navigation','contact':expected[0][1]}],
        }
        embedded = expected[0] in static_rows
    if embedded:
        with pytest.raises(ValueError, match='embedded in static source'):
            queries.qualify_page(page,tmp_path)
    else:
        queries.qualify_page(page,tmp_path)


@pytest.mark.parametrize("value,raw_value", [('Alice','Alice'), (5,'5'), (5,'$5')])
@pytest.mark.parametrize("markup,selectors,accepted", [
    ('<p id="names"><span>Alice</span></p>', ['.//span', './/span'], False),
    ('<p id="names"><span>Alice</span><span>Alice</span></p>', ['.//span', './/span'], True),
    ('<p id="names">Alice Alice</p>', ['.//p[@id="names"]', './/p[@id="names"]'], True),
    ('<p id="names"><span>Alice</span></p>', ['.//p[@id="names"]', './/span'], False),
    ('<p id="names"><span>Alice</span><span>Alice</span></p>',
     ['.//p[@id="names"]', './/span[1]'], True),
    ('<p id="names">Alice<script>Alice</script></p>', ['.', '.'], False),
])
def test_primitive_array_duplicates_need_distinct_source_occurrences(
    tmp_path, markup, selectors, accepted, value, raw_value
):
    source = catalog(tmp_path)
    page = pipeline.read_json(source)["pages"][0]
    path = tmp_path / 'article.html'
    markup = markup.replace('Alice',raw_value).replace('</span><span>','</span> <span>')
    path.write_text('<main id="story">Names'+markup+'</main>', encoding='utf-8')
    page['source']['sha256'] = pipeline.digest(path.read_bytes())
    page['queries'] = [{
        'id':'names','query':'List the names in their source order, retaining duplicates.',
        'schema':schema({'names':{'type':'array','items':{
            'type':'string' if isinstance(value,str) else 'number'}}}),
        'answer':{'names':[value,value]},
        'selection':{'region_id':'body','rationale':'The primary name list.'},
        'evidence':{
            'leaves':[{'pointer':f'/names/{i}','raw_value':raw_value,'selector':selector}
                      for i,selector in enumerate(selectors)],
            'negative_answers':[{'names':[]}],
        },
    }]
    if accepted:
        queries.qualify_page(page,tmp_path)
    else:
        with pytest.raises(ValueError, match='distinct source occurrences'):
            queries.qualify_page(page,tmp_path)


@pytest.mark.parametrize('tag,accepted', [('script',False),('style',False),('pre',True)])
def test_body_fact_text_node_evidence_uses_the_same_visible_source_contract(
    tmp_path, tag, accepted
):
    source = catalog(tmp_path)
    page = pipeline.read_json(source)['pages'][0]
    path = tmp_path/'article.html'
    path.write_text(f'<main id="story">Body<{tag}>Alice</{tag}></main>',encoding='utf-8')
    page['source']['sha256'] = pipeline.digest(path.read_bytes())
    page['queries'] = [{
        'id':'name','query':'Extract the displayed body name.',
        'schema':schema({'name':{'type':'string'}}),'answer':{'name':'Alice'},
        'selection':{'region_id':'body','rationale':'The primary body example.'},
        'evidence':{'leaves':[{'pointer':'/name','raw_value':'Alice','selector':f'.//{tag}/text()'}],
                    'negative_answers':[{'name':'Other'}]},
    }]
    if accepted:
        queries.qualify_page(page,tmp_path)
    else:
        with pytest.raises(ValueError, match='evidence'):
            queries.qualify_page(page,tmp_path)


def test_reference_record_fields_must_be_grounded_in_the_same_source_row(tmp_path):
    source = catalog(tmp_path)
    page = pipeline.read_json(source)["pages"][0]
    path = tmp_path / "article.html"
    raw = path.read_bytes().replace(
        b"</main>",
        b"""<table>
    <tr><td>A</td><td>Ada</td></tr><tr><td>B</td><td>Grace</td></tr>
    </table></main>""",
    )
    path.write_bytes(raw)
    page["source"]["sha256"] = pipeline.digest(raw)
    row_schema = schema({"company": {"type": "string"}, "contact": {"type": "string"}})
    query = {
        "id": "rows",
        "query": "Extract the table company and contact rows.",
        "schema": schema({"rows": {"type": "array", "items": row_schema}}),
        "answer": {
            "rows": [{"company": "A", "contact": "Ada"}, {"company": "B", "contact": "Grace"}]
        },
        "selection": {"region_id": "body", "rationale": "The article's primary data table."},
        "evidence": {
            "record_regions": {
                "/rows/0": {"target_index": 0, "selector": ".//tr[1]"},
                "/rows/1": {"target_index": 0, "selector": ".//tr[2]"},
            },
            "leaves": [
                {"pointer": "/rows/0/company", "selector": "./td[1]", "raw_value": "A"},
                {"pointer": "/rows/0/contact", "selector": "./td[2]", "raw_value": "Ada"},
                {"pointer": "/rows/1/company", "selector": "./td[1]", "raw_value": "B"},
                {"pointer": "/rows/1/contact", "selector": "./td[2]", "raw_value": "Grace"},
            ],
            "negative_answers": [{"rows": []}],
        },
    }
    page["queries"] = [query]
    queries.qualify_page(page, tmp_path)
    query["answer"]["rows"][0]["contact"] = "Grace"
    query["answer"]["rows"][1]["contact"] = "Ada"
    query["evidence"]["leaves"][1]["raw_value"] = "Grace"
    query["evidence"]["leaves"][3]["raw_value"] = "Ada"
    with pytest.raises(ValueError, match="evidence"):
        queries.qualify_page(page, tmp_path)


def synthetic_request(method, html, source_url, fixture_url, **options):
    from lxml import html as parser

    tree = parser.fromstring(html)
    fact = {
        "organization": tree.xpath("string(//p[@id='org'])"),
        "trials": query_contract.strict_json(tree.xpath("string(//p[@id='trials'])")),
    }
    properties = options["schema"]["properties"]
    if "research" in properties:
        answer = {"research": fact, "contact": {"email": None}}
    elif "organization" in properties:
        answer = fact
    else:
        answer = {"email": None}
    return {
        "state": "response_received",
        "http_status": 200,
        "elapsed_seconds": 0.01,
        "response": {"result": answer},
        "request": {"schema": options["schema"], "source_url": source_url},
    }


@pytest.mark.parametrize("unit", ["query", "page"])
@pytest.mark.parametrize("mode", ["snapshot", "live", "live-recheck"])
@pytest.mark.parametrize("schema_variant", ["regular", "precise", "boolean"])
def test_existing_collector_delivers_task_queries_and_scores_without_new_runner(
    tmp_path, monkeypatch, unit, mode, schema_variant
):
    from types import SimpleNamespace

    source = catalog(tmp_path)
    value = pipeline.read_json(source)
    value["pages"] = value["pages"][:1]
    value["input_mode"] = "snapshot" if mode == "snapshot" else "live"
    pipeline.save_json(source, value)
    exact_decimal = schema_variant == "precise"
    if schema_variant == "boolean":
        properties = value["pages"][0]["queries"][0]["schema"]["properties"]
        properties["trials"] = True
        pipeline.save_json(source, value)
    if exact_decimal:
        exact = "1.0000000000000001"
        page = value["pages"][0]
        path = tmp_path / page["source"]["input"]
        path.write_bytes(path.read_bytes().replace(b">40<", f">{exact}<".encode()))
        page["source"]["sha256"] = pipeline.digest(path.read_bytes())
        question = page["queries"][0]
        question["schema"]["properties"]["trials"] = {
            "type": "number", "minimum": "EXACT_NUMBER", "const": "EXACT_NUMBER",
        }
        question["answer"]["trials"] = "EXACT_NUMBER"
        question["evidence"]["leaves"][1]["raw_value"] = exact
        question["evidence"]["negative_answers"][0]["trials"] = "EXACT_NUMBER"
        source.write_text(
            json.dumps(value).replace('"EXACT_NUMBER"', exact), encoding="utf-8"
        )
    home = tmp_path / "home"
    capture = tmp_path / "article.html"
    raw = capture.read_bytes()
    if mode == "live-recheck":
        capture.unlink()
        main(["--home", str(home), "prepare", "--benchmark", "queries", "--source", str(source),
              "--unit", unit, "--live-recheck"])
        manifest = pipeline.validate_dataset(home)
        requests = [name for name in manifest["files"] if name.startswith("requests/")]
        assert len(requests) == manifest["cases"]
        assert not any(name.startswith(("html/", "references/")) for name in manifest["files"])
        for name in requests:
            assert set(pipeline.read_json(home / "dataset" / name)) == {"url", "query", "schema"}
    else:
        pipeline.prepare(home, benchmark="queries", source=source, unit=unit)
    if mode != "snapshot":
        monkeypatch.setattr(
            "harness.http_client.request",
            lambda url, **kwargs: SimpleNamespace(
                status=200, body=raw, url=url, headers={"content-type": "text/html"}
            ),
        )

    def native_request(method, html, source_url, fixture_url, **options):
        assert "contact email" in options["prompt"] or "trial count" in options["prompt"]
        if mode != "snapshot":
            assert html == "" and fixture_url == value["pages"][0]["url"]
            html = raw.decode()
        return synthetic_request(method, html, source_url, fixture_url, **options)

    pipeline.METHODS.register(
        "query-synthetic",
        pipeline.ExtractMethod(
            name="query-synthetic",
            keys=(),
            input="url" if mode != "snapshot" else "html",
            request=native_request,
            project=lambda payload, preserve: payload.get("result"),
            custom_schema=True,
            task_prompt_location="prompt",
        ),
    )
    try:
        monkeypatch.setattr(pipeline, "load_runtime_env", lambda: None)
        initial = tmp_path / "preflight-plan.json"
        assessment = tmp_path / "assessment.json"
        plan_path = tmp_path / "plan.json"
        main(
            ["--home", str(home), "plan", "--methods", "query-synthetic", "--output", str(initial)]
        )
        main(
            [
                "--home",
                str(home),
                "preflight",
                "--profile",
                str(initial),
                "--method",
                "query-synthetic",
                "--run-dir",
                str(tmp_path / "preflight"),
                "--assessment-output",
                str(assessment),
                "--sample-size",
                "1",
            ]
        )
        main(
            [
                "--home",
                str(home),
                "plan",
                "--methods",
                "query-synthetic",
                "--output",
                str(plan_path),
                "--execution-assessment",
                str(assessment),
            ]
        )
        run = tmp_path / "run"
        main(
            [
                "--home",
                str(home),
                "run",
                "--profile",
                str(plan_path),
                "--method",
                "query-synthetic",
                "--run-dir",
                str(run),
            ]
        )
        main(["--home", str(home), "score", str(run), "--output", str(tmp_path / "rescored.json")])
        result = pipeline.read_json(tmp_path / "rescored.json")
        plan = pipeline.read_json(plan_path)
        assert result["scores"]["query-synthetic"]["query_accuracy"]["rate"] == 1
        if exact_decimal:
            import copy
            import runpy

            frozen = runpy.run_path(str(home / "dataset/evaluate.py"))
            truth = frozen["strict_json"](
                (home / "dataset/dataset/ground-truth.json").read_text(encoding="utf-8")
            )
            predictions = {cid: copy.deepcopy(case["values"]) for cid, case in truth.items()}
            assert frozen["score"](truth, predictions)["query_accuracy"]["rate"] == 1
            for prediction in predictions.values():
                candidate = prediction.get("research", prediction)
                if "trials" in candidate:
                    candidate["trials"] = 1.0
            scored = frozen["score"](truth, predictions)
            assert not next(q for q in scored["queries"] if q["query_id"] == "research")["accepted"]
            assert '"minimum": 1.0000000000000001' in (
                home / "dataset/schemas.json"
            ).read_text(encoding="utf-8")
        for row in pipeline.load_run(run)[1]:
            text = " ".join(
                field.get("description", "")
                for field in row["request"]["schema"]["properties"].values()
            )
            assert "article" in text
            assert "contact email" in text or "trial count" in text
        assert plan["case_count"] == (2 if unit == "query" else 1)
    finally:
        pipeline.METHODS.unregister("query-synthetic")


@pytest.mark.parametrize("keyword", ["const", "enum", "multipleOf", "minimum", "maximum"])
@pytest.mark.parametrize("unit", ["query", "page"])
def test_native_decimal_schema_constraints_match_reference_numbers(tmp_path, keyword, unit):
    source = catalog(tmp_path)
    data = pipeline.read_json(source)
    data["pages"] = data["pages"][:1]
    query = data["pages"][0]["queries"][0]
    data["pages"][0]["queries"] = [query]
    constraint = [0.1] if keyword == "enum" else 0.1
    query.update(
        schema=schema({"amount": {"type": "number", keyword: constraint}}), answer={"amount": 0.1}
    )
    query["schema"]["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    cases = query_contract.compile_cases(data, unit)
    case = cases[0]
    truth = {case["id"]: {"task": {"unit": unit, "page_id": "article", "queries": [query]}}}
    good = '{"amount": 0.1}' if unit == "query" else '{"research": {"amount": 1e-1}}'
    bad_value = 0 if keyword == "minimum" else 0.15
    bad = {"amount": bad_value}
    if unit == "page":
        bad = {"research": bad}
    for text, accepted in [(good, True), (json.dumps(bad), False)]:
        prediction = queries.scored_prediction(
            {"method": "cloudflare-json", "response_text": '{"result":' + text + "}"}, {}
        )
        result = queries.score(truth, {case["id"]: prediction})
        assert bool(result["query_accuracy"]["accepted"]) == accepted
        assert result["requests"][0]["schema_valid"] == accepted


def test_unordered_native_numbers_keep_equivalence_and_duplicate_counts():
    query = {
        "id": "values",
        "schema": schema({"values": {"type": "array", "items": {"type": "number"}}}),
        "answer": {"values": [10, 11, 10]},
        "equality": {"paths": {"/values": {"array": "unordered"}}},
    }
    for raw, accepted in [
        (' {"values": [11, 1e1, 10.0]}', True),
        (' {"values": [11, 1e1, 11]}', False),
    ]:
        assert (
            query_contract.validate_query(query, query_contract.strict_json(raw))["accepted"]
            == accepted
        )


@pytest.mark.parametrize("unit", ["query", "page"])
def test_local_schema_references_work_in_both_request_units(tmp_path, unit):
    source = catalog(tmp_path)
    data = pipeline.read_json(source)
    data["pages"] = data["pages"][:1]
    query = data["pages"][0]["queries"][0]
    query["schema"]["$defs"] = {"count": {"type": "integer", "minimum": 1}}
    query["schema"]["properties"]["trials"] = {"$ref": "#/$defs/count"}
    query["evidence"]["negative_answers"] = [{"organization": "Navigation", "trials": 1}]
    pipeline.save_json(source, data)
    home = tmp_path / "home"
    pipeline.prepare(home, benchmark="queries", source=source, unit=unit)
    truth = pipeline.read_json(home / "dataset/dataset/ground-truth.json")
    predictions = {cid: case["values"] for cid, case in truth.items()}
    assert queries.score(truth, predictions)["query_accuracy"]["rate"] == 1
    cid = next(iter(truth))
    bad = copy.deepcopy(predictions)
    if unit == "page":
        bad[cid]["research"]["trials"] = 0
    else:
        bad[cid]["trials"] = 0
    assert queries.score(truth, bad)["query_accuracy"]["rate"] < 1


def test_one_source_record_cannot_qualify_two_sibling_answer_records(tmp_path):
    source = catalog(tmp_path)
    page = pipeline.read_json(source)["pages"][0]
    query = page["queries"][0]
    query.update(
        schema=schema({"rows": {"type": "array", "items": schema({"name": {"type": "string"}})}}),
        answer={"rows": [{"name": "Harbor Lab"}, {"name": "Harbor Lab"}]},
    )
    query["evidence"] = {
        "record_regions": {
            f"/rows/{i}": {"target_index": 0, "selector": ".//p[@id='org']"} for i in range(2)
        },
        "leaves": [
            {"pointer": f"/rows/{i}/name", "raw_value": "Harbor Lab", "selector": "."}
            for i in range(2)
        ],
        "negative_answers": [{"rows": []}],
    }
    with pytest.raises(ValueError, match="distinct source records"):
        queries.qualify_page(page, tmp_path)
    query["answer"]["rows"].pop()
    del query["evidence"]["record_regions"]["/rows/1"]
    query["evidence"]["leaves"].pop()
    queries.qualify_page(page, tmp_path)
    path = tmp_path / "article.html"
    raw = path.read_bytes().replace(b"</main>", b'<p id="other">Harbor Lab</p></main>')
    path.write_bytes(raw)
    page["source"]["sha256"] = pipeline.digest(raw)
    query["answer"]["rows"].append({"name": "Harbor Lab"})
    query["evidence"]["record_regions"]["/rows/1"] = {
        "target_index": 0,
        "selector": ".//p[@id='other']",
    }
    query["evidence"]["leaves"].append(
        {"pointer": "/rows/1/name", "raw_value": "Harbor Lab", "selector": "."}
    )
    queries.qualify_page(page, tmp_path)


@pytest.mark.parametrize("claimed", [4, 0])
def test_partial_numeric_lexemes_cannot_qualify_reference_counts(tmp_path, claimed):
    source = catalog(tmp_path)
    page = pipeline.read_json(source)["pages"][0]
    query = page["queries"][0]
    query["answer"]["trials"] = claimed
    query["evidence"]["leaves"][1]["raw_value"] = str(claimed)
    with pytest.raises(ValueError, match="evidence"):
        queries.qualify_page(page, tmp_path)
    query["answer"]["trials"] = 40
    query["evidence"]["leaves"][1]["raw_value"] = "40"
    queries.qualify_page(page, tmp_path)


def test_snapshot_cannot_serve_a_shell_whose_answers_only_exist_after_rendering(tmp_path):
    source = catalog(tmp_path)
    with pytest.raises(ValueError, match="Snapshot input does not contain"):
        pipeline.prepare(tmp_path / "home", benchmark="queries", source=source)
    assert not (tmp_path / "home/dataset").exists()


def test_inline_markup_preserves_literal_identifiers_during_source_qualification(tmp_path):
    source = catalog(tmp_path)
    page = pipeline.read_json(source)["pages"][0]
    path = tmp_path / "article.html"
    raw = path.read_bytes().replace(b"Harbor Lab", b"<span>api.</span><span>fetch</span>")
    path.write_bytes(raw)
    page["source"]["sha256"] = pipeline.digest(raw)
    query = page["queries"][0]
    query.update(schema=schema({"name": {"type": "string"}}), answer={"name": "api.fetch"})
    query["evidence"] = {
        "leaves": [{"pointer": "/name", "raw_value": "api.fetch", "selector": ".//p[@id='org']"}],
        "negative_answers": [{"name": "Navigation"}],
    }
    page["queries"] = [query]
    queries.qualify_page(page, tmp_path)
    query["answer"]["name"] = "api. fetch"
    query["evidence"]["leaves"][0]["raw_value"] = "api. fetch"
    with pytest.raises(ValueError, match="evidence"):
        queries.qualify_page(page, tmp_path)


@pytest.mark.parametrize("suffix", [b".", b", followed by discussion"])
def test_sentence_punctuation_is_not_part_of_numeric_evidence(tmp_path, suffix):
    source = catalog(tmp_path)
    page = pipeline.read_json(source)["pages"][0]
    path = tmp_path / "article.html"
    raw = path.read_bytes().replace(b">40<", b">40" + suffix + b"<")
    path.write_bytes(raw)
    page["source"]["sha256"] = pipeline.digest(raw)
    queries.qualify_page(page, tmp_path)


def test_tail_text_outside_the_primary_region_cannot_support_an_answer(tmp_path):
    source = catalog(tmp_path)
    page = pipeline.read_json(source)["pages"][0]
    path = tmp_path / "article.html"
    raw = path.read_bytes().replace(b"</main>", b"</main>Outside")
    path.write_bytes(raw)
    page["source"]["sha256"] = pipeline.digest(raw)
    query = page["queries"][0]
    query.update(schema=schema({"name": {"type": "string"}}), answer={"name": "Outside"})
    query["evidence"] = {
        "leaves": [
            {"pointer": "/name", "raw_value": "Outside", "selector": "following-sibling::text()[1]"}
        ],
        "negative_answers": [{"name": "Navigation"}],
    }
    page["queries"] = [query]
    with pytest.raises(ValueError, match="escapes"):
        queries.qualify_page(page, tmp_path)
    query["answer"]["name"] = "Harbor Lab"
    query["evidence"]["leaves"][0].update(raw_value="Harbor Lab", selector=".//p[@id='org']/text()")
    queries.qualify_page(page, tmp_path)


def test_nested_answer_records_must_belong_to_their_bound_parent(tmp_path):
    source = catalog(tmp_path)
    page = pipeline.read_json(source)["pages"][0]
    path = tmp_path / "article.html"
    raw = path.read_bytes().replace(
        b"</main>",
        b'<section id="a"><b>A</b><i>Alpha</i></section>'
        b'<section id="b"><b>B</b><i>Beta</i></section></main>',
    )
    path.write_bytes(raw)
    page["source"]["sha256"] = pipeline.digest(raw)
    query = page["queries"][0]
    query.update(
        schema=schema(
            {
                "groups": {
                    "type": "array",
                    "items": schema(
                        {
                            "name": {"type": "string"},
                            "items": {
                                "type": "array",
                                "items": schema({"label": {"type": "string"}}),
                            },
                        }
                    ),
                }
            }
        ),
        answer={"groups": [{"name": "A", "items": [{"label": "Beta"}]}]},
    )
    query["evidence"] = {
        "record_regions": {
            "/groups/0": {"target_index": 0, "selector": ".//section[@id='a']"},
            "/groups/0/items/0": {"target_index": 0, "selector": ".//section[@id='b']/i"},
        },
        "leaves": [
            {"pointer": "/groups/0/name", "raw_value": "A", "selector": "./b"},
            {"pointer": "/groups/0/items/0/label", "raw_value": "Beta", "selector": "."},
        ],
        "negative_answers": [{"groups": []}],
    }
    page["queries"] = [query]
    with pytest.raises(ValueError, match="bound parent"):
        queries.qualify_page(page, tmp_path)
    query["answer"]["groups"][0]["items"][0]["label"] = "Alpha"
    query["evidence"]["record_regions"]["/groups/0/items/0"]["selector"] = ".//section[@id='a']/i"
    query["evidence"]["leaves"][1]["raw_value"] = "Alpha"
    queries.qualify_page(page, tmp_path)


@pytest.mark.parametrize("location", ["allOf", "$defs"])
@pytest.mark.parametrize("unit", ["query", "page"])
def test_boolean_subschemas_can_compile_in_both_units(tmp_path, location, unit):
    source = catalog(tmp_path)
    data = pipeline.read_json(source)
    data["pages"] = data["pages"][:1]
    contract = data["pages"][0]["queries"][0]["schema"]
    contract[location] = [True] if location == "allOf" else {"permitted": True}
    query_contract.compile_cases(data, unit)


@pytest.mark.parametrize(
    "location",
    [
        "prefixItems",
        "contains",
        "not",
        "if",
        "then",
        "else",
        "dependentSchemas",
        "patternProperties",
        "propertyNames",
        "additionalProperties",
        "unevaluatedProperties",
        "unevaluatedItems",
        "contentSchema",
    ],
)
@pytest.mark.parametrize("reference_keyword", ["$ref", "$dynamicRef"])
def test_external_schema_references_are_rejected_in_every_schema_location(
    tmp_path, location, reference_keyword
):
    source = catalog(tmp_path)
    data = pipeline.read_json(source)
    contract = data["pages"][0]["queries"][0]["schema"]
    child = {reference_keyword: "https://untrusted.invalid/schema"}
    nested = (
        [child]
        if location == "prefixItems"
        else {"unused": child}
        if location in {"dependentSchemas", "patternProperties"}
        else child
    )
    # Admit a valid reference answer without reaching this branch, then verify
    # admission still rejects the external lookup before predictions can reach it.
    contract["if"] = False
    contract["then"] = {location: nested}
    with pytest.raises(ValueError, match="external references"):
        query_contract.compile_cases(data)
    child[reference_keyword] = "#/$defs/unused"
    contract["$defs"] = {"unused": True}
    query_contract.compile_cases(data)


@pytest.mark.parametrize("unit", ["query", "page"])
def test_nested_dialect_keeps_exact_native_decimal_validation(tmp_path, unit):
    source = catalog(tmp_path)
    data = pipeline.read_json(source)
    data["pages"] = data["pages"][:1]
    query = data["pages"][0]["queries"][0]
    query.update(
        schema=schema(
            {
                "amount": {
                    "$schema": "https://json-schema.org/draft/2020-12/schema",
                    "type": "number",
                    "const": 0.1,
                }
            }
        ),
        answer={"amount": 0.1},
    )
    data["pages"][0]["queries"] = [query]
    case = query_contract.compile_cases(data, unit)[0]
    value = query_contract.strict_json('{"amount": 0.1}')
    if unit == "page":
        value = {"research": value}
    truth = {case["id"]: {"task": {"unit": unit, "page_id": "article", "queries": [query]}}}
    result = queries.score(truth, {case["id"]: value})
    assert result["request_accuracy"]["rate"] == 1


def test_local_references_cannot_reach_unadmitted_schema_locations(tmp_path):
    source = catalog(tmp_path)
    data = pipeline.read_json(source)
    contract = data["pages"][0]["queries"][0]["schema"]
    contract["properties"]["trials"] = {
        "anyOf": [
            {"type": "integer"},
            {"$ref": "#/hidden"},
        ]
    }
    contract["hidden"] = {"$ref": "https://untrusted.invalid/schema"}
    with pytest.raises(ValueError, match="declared schema locations"):
        query_contract.compile_cases(data)
    del contract["hidden"]
    contract["$defs"] = {"count": {"type": "integer"}}
    contract["properties"]["trials"]["anyOf"][1]["$ref"] = "#/$defs/count"
    query_contract.compile_cases(data)


@pytest.mark.parametrize("index", ["-1", "00"])
def test_local_schema_pointer_requires_a_valid_array_index(tmp_path, index):
    source = catalog(tmp_path)
    data = pipeline.read_json(source)
    contract = data["pages"][0]["queries"][0]["schema"]
    contract["prefixItems"] = [{"type": "integer"}]
    branch = {"$ref": "#/prefixItems/" + index}
    contract["properties"]["trials"] = {"anyOf": [{"type": "integer"}, branch]}
    with pytest.raises(ValueError, match="declared schema locations"):
        query_contract.compile_cases(data)
    branch["$ref"] = "#/prefixItems/0"
    query_contract.compile_cases(data)


def test_unsigned_suffix_of_a_signed_number_cannot_support_an_answer(tmp_path):
    source = catalog(tmp_path)
    page = pipeline.read_json(source)["pages"][0]
    path = tmp_path / "article.html"
    raw = path.read_bytes().replace(b">40<", b">USD-12<")
    path.write_bytes(raw)
    page["source"]["sha256"] = pipeline.digest(raw)
    query = page["queries"][0]
    query["answer"]["trials"] = 12
    query["evidence"]["leaves"][1]["raw_value"] = "12"
    with pytest.raises(ValueError, match="evidence"):
        queries.qualify_page(page, tmp_path)
    raw = raw.replace(b"USD-12", b"USD -12")
    path.write_bytes(raw)
    page["source"]["sha256"] = pipeline.digest(raw)
    query["answer"]["trials"] = -12
    query["evidence"]["leaves"][1]["raw_value"] = "-12"
    queries.qualify_page(page, tmp_path)


@pytest.mark.parametrize("value,source_word", [(True, "untrue"), (False, "falsehood")])
def test_boolean_evidence_requires_the_complete_word(tmp_path, value, source_word):
    source = catalog(tmp_path)
    page = pipeline.read_json(source)["pages"][0]
    path = tmp_path / "article.html"
    original = path.read_bytes()
    raw = original.replace(b">40<", b">" + source_word.encode() + b"<")
    path.write_bytes(raw)
    page["source"]["sha256"] = pipeline.digest(raw)
    query = page["queries"][0]
    query.update(schema=schema({"flag": {"type": "boolean"}}), answer={"flag": value})
    query["evidence"] = {
        "leaves": [
            {"pointer": "/flag", "raw_value": str(value).lower(), "selector": ".//p[@id='trials']"}
        ],
        "negative_answers": [{"flag": not value}],
    }
    page["queries"] = [query]
    with pytest.raises(ValueError, match="evidence"):
        queries.qualify_page(page, tmp_path)
    raw = original.replace(b">40<", b">" + str(value).lower().encode() + b"<")
    path.write_bytes(raw)
    page["source"]["sha256"] = pipeline.digest(raw)
    queries.qualify_page(page, tmp_path)


@pytest.mark.parametrize(
    "source_text,negative_lexeme",
    [
        ("-$5", "-$5"),
        ("-£5", "-£5"),
        ("USD-$5", "-$5"),
        ("US$-5", "$-5"),
    ],
)
def test_currency_decoration_cannot_hide_a_negative_sign(tmp_path, source_text, negative_lexeme):
    source = catalog(tmp_path)
    page = pipeline.read_json(source)["pages"][0]
    path = tmp_path / "article.html"
    raw = path.read_bytes().replace(b">40<", b">" + source_text.encode() + b"<")
    path.write_bytes(raw)
    page["source"]["encoding"] = "utf-8"
    page["source"]["sha256"] = pipeline.digest(raw)
    query = page["queries"][0]
    query["answer"]["trials"] = 5
    query["evidence"]["leaves"][1]["raw_value"] = "£5" if "£" in source_text else "$5"
    with pytest.raises(ValueError, match="evidence"):
        queries.qualify_page(page, tmp_path)
    query["answer"]["trials"] = -5
    query["evidence"]["leaves"][1]["raw_value"] = negative_lexeme
    queries.qualify_page(page, tmp_path)


def test_empty_object_requests_are_not_admitted(tmp_path):
    source = catalog(tmp_path)
    data = pipeline.read_json(source)
    query = data["pages"][0]["queries"][0]
    query.update(schema={"type": "object"}, answer={})
    with pytest.raises(ValueError, match="Every requested object field"):
        query_contract.compile_cases(data)


@pytest.mark.parametrize("raw", ["{", '{"success":false,"result":{}}', '{"result":null}'])
def test_invalid_native_replies_remain_distinct_from_json_objects(raw):
    row = {"method": "cloudflare-json", "response_text": raw}
    assert queries.scored_prediction(row, {}) is None
    row["response_text"] = '{"result":{}}'
    assert queries.scored_prediction(row, {}) == {}


def test_explicit_empty_attribute_is_distinct_from_missing_or_nonempty_attribute(tmp_path):
    source = catalog(tmp_path)
    page = pipeline.read_json(source)["pages"][0]
    path = tmp_path / "article.html"
    original = path.read_bytes()
    raw = original.replace(b'id="org"', b'id="org" data-value=""')
    path.write_bytes(raw)
    page["source"]["sha256"] = pipeline.digest(raw)
    query = page["queries"][0]
    query.update(schema=schema({"value": {"type": "string"}}), answer={"value": ""})
    query["evidence"] = {
        "leaves": [
            {"pointer": "/value", "raw_value": "", "selector": ".//p[@id='org']/@data-value"}
        ],
        "negative_answers": [{"value": "Navigation"}],
    }
    page["queries"] = [query]
    queries.qualify_page(page, tmp_path)
    empty_raw = raw
    for replacement in [b"", b'data-value="not empty"']:
        raw = empty_raw.replace(b'data-value=""', replacement)
        path.write_bytes(raw)
        page["source"]["sha256"] = pipeline.digest(raw)
        with pytest.raises(ValueError, match="evidence"):
            queries.qualify_page(page, tmp_path)


def test_http_failures_remain_invalid_at_the_registered_json_boundary(tmp_path):
    from harness.web_extract.benchmark_adapter import ExtractBenchmarkAdapter
    from harness.web_extract.dataset import benchmark_config

    _, home = prepare(tmp_path)
    adapter = ExtractBenchmarkAdapter(benchmark_config(home)["benchmark"], home)
    truth = adapter.truth()
    predictions = {
        cid: adapter.prediction(
            {
                "method": "cloudflare-json",
                "http_status": 500,
                "response": {"result": case["values"]},
            },
            case,
        )
        for cid, case in truth.items()
    }
    assert all(value is None for value in predictions.values())
    assert adapter.score(truth, predictions)["query_accuracy"]["accepted"] == 0


@pytest.mark.parametrize("unit", ["query", "page"])
def test_live_query_source_checks_typed_values_and_scoped_absence(tmp_path, monkeypatch, unit):
    from types import SimpleNamespace

    source = catalog(tmp_path)
    value = pipeline.read_json(source)
    value.update(input_mode="live", pages=value["pages"][:1])
    pipeline.save_json(source, value)
    home = tmp_path / "live"
    queries.prepare(home, source, unit=unit)
    truth = pipeline.read_json(home / "dataset/dataset/ground-truth.json")
    raw = (tmp_path / "article.html").read_bytes()
    current = [raw]
    calls = []

    def source_request(url, **kwargs):
        calls.append(url)
        return SimpleNamespace(
            status=200, body=current[0], url=url, headers={"content-type": "text/html"}
        )

    monkeypatch.setattr("harness.http_client.request", source_request)
    checked = queries.qualify_live(home, list(truth))
    assert {row["case_id"] for row in checked} == set(truth)
    assert all(row["observed_html_sha256"] == pipeline.digest(raw) for row in checked)
    assert calls == [next(iter(truth.values()))["url"]]
    current[0] = raw.replace(b">40<", b">41<")
    with pytest.raises(ValueError, match="Live reference no longer supported"):
        queries.qualify_live(home, list(truth))
    current[0] = raw.replace(
        b"No contact is supplied.", b'<a href="mailto:now@example.com">Email</a>'
    )
    with pytest.raises(ValueError, match="Live reference no longer supported"):
        queries.qualify_live(home, list(truth))


@pytest.mark.parametrize("live_recheck", [False, True])
def test_live_dynamic_queries_require_current_rendered_evidence(
    tmp_path, monkeypatch, live_recheck
):
    from types import SimpleNamespace

    from harness.web_extract import records

    source = catalog(tmp_path)
    value = pipeline.read_json(source)
    page = value["pages"][1]
    value.update(input_mode="live", pages=[page])
    page["live_observation"] = {"selector": "#products article", "minimum": 1}
    pipeline.save_json(source, value)
    home = tmp_path / "live-dynamic"
    raw_path, rendered_path = tmp_path / "static.html", tmp_path / "rendered.html"
    raw = raw_path.read_bytes()
    rendered = [rendered_path.read_text(encoding="utf-8")]
    if live_recheck:
        raw_path.unlink()
        rendered_path.unlink()
    queries.prepare(home, source, live_recheck=live_recheck)
    truth = pipeline.read_json(home / "dataset/dataset/ground-truth.json")
    monkeypatch.setattr(
        "harness.http_client.request",
        lambda url, **kwargs: SimpleNamespace(
            status=200,
            body=raw,
            url=url,
            headers={"content-type": "text/html"},
        ),
    )
    captures = []

    def observe(cases, **kwargs):
        captures.append(cases)
        return {
            c["id"]: {
                "status": "success",
                "independent": True,
                "url": c["url"],
                "outer_html": rendered[0],
                "completion": {"satisfied": True},
            }
            for c in cases
        }

    monkeypatch.setattr("harness.web_extract.queries._observe_live", observe)
    checked = queries.qualify_live(home, list(truth))
    assert len(captures) == 1 and len(captures[0]) == 1
    assert checked[0]["rendered_html_sha256"] == pipeline.digest(rendered[0].encode())
    rendered[0] = rendered[0].replace("29.50", "39.50")
    with pytest.raises(ValueError, match="Live reference no longer supported"):
        queries.qualify_live(home, list(truth))
    monkeypatch.setattr(
        "harness.web_extract.queries._observe_live",
        lambda cases, **kwargs: {c["id"]: {"status": "failure"} for c in cases},
    )
    with pytest.raises(records.LiveSourceAccessError):
        queries.qualify_live(home, list(truth))


@pytest.mark.parametrize("fresh,live_recheck", [(True, False), (False, False), (True, True)])
def test_live_query_access_failure_obeys_frozen_reference_age(
    tmp_path, monkeypatch, fresh, live_recheck
):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from harness.web_extract import records

    source = catalog(tmp_path)
    value = pipeline.read_json(source)
    value.update(
        input_mode="live",
        pages=value["pages"][:1],
        live_reference_policy={"maximum_observation_age_seconds": 60},
    )
    value["pages"][0]["source"]["observed_at"] = (
        datetime.now(UTC).isoformat() if fresh else "2000-01-01T00:00:00Z"
    )
    pipeline.save_json(source, value)
    home = tmp_path / "live"
    queries.prepare(home, source, live_recheck=live_recheck)
    truth = pipeline.read_json(home / "dataset/dataset/ground-truth.json")
    monkeypatch.setattr(
        "harness.http_client.request",
        lambda url, **kwargs: SimpleNamespace(status=403, body=b"Forbidden", url=url, headers={}),
    )
    if not fresh or live_recheck:
        with pytest.raises(records.LiveSourceAccessError):
            queries.qualify_live(home, list(truth))
        return
    rows = queries.qualify_live(home, list(truth))
    assert all(row["verification_mode"] == "independent_captured_reference" for row in rows)
    assert all(row["http_status"] == 403 for row in rows)
    assert sorted(row["reference_values_verified"] for row in rows) == [1, 2]



def test_live_recheck_freezes_explicit_page_selection(tmp_path):
    source = catalog(tmp_path)
    value = pipeline.read_json(source)
    value["input_mode"] = "live"
    pipeline.save_json(source, value)
    page = value["pages"][0]["id"]
    home = tmp_path / "selected"
    main(["--home", str(home), "prepare", "--benchmark", "queries", "--source", str(source),
          "--unit", "page", "--live-recheck", "--page-id", page])
    manifest = pipeline.validate_dataset(home)
    assert manifest["cases"] == 1
    assert manifest["selection"]["page_ids"] == [page]
    versions = pipeline.read_json(home / "dataset/source-versions.json")
    assert versions["query_catalog_sha256"] == pipeline.digest(source.read_bytes())

    with pytest.raises(ValueError, match="Select distinct page IDs"):
        queries.prepare(tmp_path / "unknown", source, live_recheck=True, page_ids=["unknown"])


def test_live_recheck_does_not_prepare_a_snapshot(tmp_path):
    source = catalog(tmp_path)
    with pytest.raises(ValueError, match="requires a live query catalog"):
        pipeline.prepare(
            tmp_path / "snapshot", benchmark="queries", source=source, live_recheck=True
        )


@pytest.mark.parametrize("requested", [None, "a" * 40])
def test_live_query_cli_records_locked_edition(tmp_path, monkeypatch, requested):
    from harness.benchmarks import data

    source = catalog(tmp_path)
    value = pipeline.read_json(source)
    value.update(input_mode="live", pages=value["pages"][:1])
    pipeline.save_json(source, value)
    source_hash = pipeline.digest(source.read_bytes())
    revision = requested or "b" * 40
    default = "live" if requested else "live-reassessment"

    def binding(track, selected_revision):
        assert (track, selected_revision) == ("web-extract-queries", requested)
        return {
            "repository": "Lexmount/LexBench-Web-Extract",
            "revision": revision,
            "archive": {"sha256": "c" * 64},
            "default_dataset": default,
            "datasets": {default: {"path": f"{default}.json", "sha256": source_hash}},
        }

    def definition_path(track, relative, selected_revision):
        assert (track, relative, selected_revision) == (
            "web-extract-queries", f"{default}.json", revision
        )
        return source

    monkeypatch.setattr(data, "binding", binding)
    monkeypatch.setattr(data, "definition_path", definition_path)
    home = tmp_path / "prepared"
    arguments = ["--home", str(home), "prepare", "--benchmark", "queries", "--live-recheck"]
    if requested:
        arguments.extend(["--revision", requested])
    main(arguments)

    manifest = pipeline.validate_dataset(home)
    assert manifest["cases"] == sum(len(page["queries"]) for page in value["pages"])
    assert manifest["task_unit"] == "query"
    view = pipeline.read_json(home / "profile.json")["source_distribution"]
    assert view["revision"] == revision
    assert view["definition_sha256"] == source_hash


def test_live_dynamic_catalog_requires_a_completion_condition(tmp_path):
    source = catalog(tmp_path)
    value = pipeline.read_json(source)
    value.update(input_mode="live", pages=value["pages"][1:])
    pipeline.save_json(source, value)
    with pytest.raises(ValueError, match="explicit selector and minimum"):
        queries.prepare(tmp_path / "live", source)


def test_dynamic_data_can_fill_existing_empty_record_elements(tmp_path):
    source = catalog(tmp_path)
    page = pipeline.read_json(source)["pages"][1]
    raw = (
        b'<html><section id="products"><article><h2></h2>'
        b'<p class="price">Loading...</p></article></section>'
        b'<script>fetch("/products").then(render)</script></html>'
    )
    (tmp_path / "static.html").write_bytes(raw)
    page["source"]["sha256"] = pipeline.digest(raw)
    queries.qualify_page(page, tmp_path)
    raw = (tmp_path / "rendered.html").read_bytes()
    (tmp_path / "static.html").write_bytes(raw)
    page["source"]["sha256"] = pipeline.digest(raw)
    with pytest.raises(ValueError, match="Dynamic tasks"):
        queries.qualify_page(page, tmp_path)


@pytest.mark.parametrize(
    "markup",
    [
        b"<table><tr><td>1</td><td>2</td></tr></table>",
        b'<svg><text x="0">1</text><text x="50">2</text></svg>',
    ],
)
def test_adjacent_numeric_cells_do_not_manufacture_a_reference_value(tmp_path, markup):
    page = pipeline.read_json(catalog(tmp_path))["pages"][0]
    path = tmp_path / "article.html"
    path.write_bytes(
        path.read_bytes().replace(
            b'<p id="trials">40</p>',
            b'<div id="trials">' + markup + b"</div>",
        )
    )
    page["source"]["sha256"] = pipeline.digest(path.read_bytes())
    question = page["queries"][0]
    question["answer"]["trials"] = 12
    question["evidence"]["leaves"][1].update(selector=".//*[@id='trials']", raw_value="12")
    with pytest.raises(ValueError, match="Answer evidence"):
        queries.qualify_page(page, tmp_path)


@pytest.mark.parametrize("tag,accepted", [("script", False), ("pre", True)])
def test_visible_code_examples_and_hidden_implementation_data_are_distinct(tmp_path, tag, accepted):
    page = pipeline.read_json(catalog(tmp_path))["pages"][0]
    path = tmp_path / "article.html"
    path.write_bytes(
        path.read_bytes().replace(
            b'<p id="trials">40</p>',
            f'<div id="trials"><{tag}>var count = 40;</{tag}></div>'.encode(),
        )
    )
    page["source"]["sha256"] = pipeline.digest(path.read_bytes())
    page["queries"][0]["evidence"]["leaves"][1]["selector"] = ".//*[@id='trials']"
    if accepted:
        queries.qualify_page(page, tmp_path)
    else:
        with pytest.raises(ValueError, match="Answer evidence"):
            queries.qualify_page(page, tmp_path)


@pytest.mark.parametrize("markup", [b"<p>New</p><p>York</p>", b"New<br>York"])
def test_block_boundaries_preserve_multiword_reference_text(tmp_path, markup):
    page = pipeline.read_json(catalog(tmp_path))["pages"][0]
    path = tmp_path / "article.html"
    path.write_bytes(
        path.read_bytes().replace(
            b'<p id="org">Harbor Lab</p>', b'<div id="org">' + markup + b"</div>"
        )
    )
    page["source"]["sha256"] = pipeline.digest(path.read_bytes())
    question = page["queries"][0]
    question["answer"]["organization"] = "New York"
    question["evidence"]["leaves"][0].update(selector=".//*[@id='org']", raw_value="New York")
    queries.qualify_page(page, tmp_path)


@pytest.mark.parametrize("source_text", ["−5", "− 5", "﹣5", "－ 5", "⁻5", "₋ 5", "−$5"])
def test_unicode_negative_signs_cannot_qualify_positive_reference_values(tmp_path, source_text):
    page = pipeline.read_json(catalog(tmp_path))["pages"][0]
    path = tmp_path / "article.html"
    path.write_bytes(path.read_bytes().replace(b">40<", b">" + source_text.encode() + b"<"))
    page["source"]["sha256"] = pipeline.digest(path.read_bytes())
    page["source"]["encoding"] = "utf-8"
    question = page["queries"][0]
    question["answer"]["trials"] = 5
    proof = question["evidence"]["leaves"][1]
    proof["raw_value"] = "5"
    with pytest.raises(ValueError, match="Answer evidence"):
        queries.qualify_page(page, tmp_path)
    question["answer"]["trials"] = -5
    proof["raw_value"] = source_text
    queries.qualify_page(page, tmp_path)


@pytest.mark.parametrize(
    "source_text,value",
    [
        ("1,234", 1234),
        ("−1,234", -1234),
        ("$1,234.50", 1234.5),
        ("1,234e-3", 1.234),
    ],
)
def test_grouped_source_numbers_preserve_their_complete_typed_value(tmp_path, source_text, value):
    page = pipeline.read_json(catalog(tmp_path))["pages"][0]
    path = tmp_path / "article.html"
    path.write_bytes(path.read_bytes().replace(b">40<", b">" + source_text.encode() + b"<"))
    page["source"].update(sha256=pipeline.digest(path.read_bytes()), encoding="utf-8")
    question = page["queries"][0]
    question["schema"]["properties"]["trials"] = {"type": "number"}
    question["answer"]["trials"] = value
    question["evidence"]["leaves"][1]["raw_value"] = source_text
    queries.qualify_page(page, tmp_path)
    question["answer"]["trials"] = 234
    question["evidence"]["leaves"][1]["raw_value"] = "234"
    with pytest.raises(ValueError, match="Answer evidence"):
        queries.qualify_page(page, tmp_path)


@pytest.mark.parametrize(
    "method",
    [
        "firecrawl-json",
        "firecrawl-parse-json",
        "scrapegraph-extract",
        "cloudflare-json",
        "crawl4ai-json",
        "scrapegraph-oss-json",
        "stagehand-local-json",
        "firecrawl-oss-json",
        "webextract-jev-json",
        "browserbase-json",
    ],
)
def test_task_queries_reach_available_native_prompt_channels(monkeypatch, method):
    from email.parser import BytesParser
    from email.policy import default
    from types import SimpleNamespace

    spec = pipeline.METHODS.get(method)
    for key in spec.keys:
        monkeypatch.setenv(key, "synthetic")
    captured = []

    def send(url, **kwargs):
        if "body" in kwargs:
            envelope = BytesParser(policy=default).parsebytes(
                ("Content-Type: " + kwargs["headers"]["Content-Type"] + "\r\n\r\n").encode()
                + kwargs["body"]
            )
            options = next(
                part
                for part in envelope.iter_parts()
                if part.get_param("name", header="content-disposition") == "options"
            )
            body = json.loads(options.get_payload(decode=True))
        else:
            body = kwargs["json_body"]
        captured.append(body)
        return SimpleNamespace(status=200, headers={}, text=lambda: "{}")

    monkeypatch.setattr(pipeline, "request", send)
    native = {}
    if spec.self_hosted:
        native = {
            "endpoint": "https://extractor.example",
            "runtime_identity": {
                "engine": spec.engine,
                "version": "fixture",
                "model": "fixture",
                "model_base": "https://model.example",
                "implementation_sha256": "a" * 64,
                "environment_sha256": "b" * 64,
            },
        }
    for author in ["Ada", "Grace"]:
        instruction = f"Extract only quote records authored by {author}, in source order."
        row = pipeline.provider_call(
            method,
            "<main>Source content</main>",
            "https://source.example/",
            "https://snapshot.example/page",
            schema=schema({"quotes": {"type": "array", "items": {"type": "string"}}}),
            prompt=instruction,
            task_prompt=instruction,
            native_options=native,
        )
        body = captured[-1]
        if method.startswith("firecrawl-") and not spec.self_hosted:
            delivered = body["formats"][0]["prompt"]
        elif spec.self_hosted:
            delivered = body["instruction"]
        elif method in {"cloudflare-json", "scrapegraph-extract"}:
            delivered = body["prompt"]
        else:
            assert instruction in body["schema"]["properties"]["quotes"]["description"]
            assert "task_prompt" not in row["request"]
            continue
        assert delivered == instruction
        assert row["request"]["standalone_prompt"] == instruction
        assert row["request"]["task_prompt"]["text"] == instruction
        assert row["request"]["task_prompt"]["location"] == spec.task_prompt_location


def test_multipart_schema_keeps_exact_decimal_number_lexemes(monkeypatch):
    from email.parser import BytesParser
    from email.policy import default
    from types import SimpleNamespace

    monkeypatch.setenv("FIRECRAWL_API_KEY", "synthetic")
    captured = []

    def send(url, **kwargs):
        envelope = BytesParser(policy=default).parsebytes(
            ("Content-Type: " + kwargs["headers"]["Content-Type"] + "\r\n\r\n").encode()
            + kwargs["body"]
        )
        options = next(
            part for part in envelope.iter_parts()
            if part.get_param("name", header="content-disposition") == "options"
        )
        captured.append(query_contract.strict_json(options.get_payload(decode=True)))
        return SimpleNamespace(status=200, headers={}, text=lambda: '{}')

    monkeypatch.setattr(pipeline, "request", send)
    exact = Decimal('1.0000000000000001')
    pipeline.provider_call(
        "firecrawl-parse-json", "<main>1.0000000000000001</main>", "https://source.example",
        schema=schema({"amount": {"type": "number", "minimum": exact}}),
        task_prompt="Extract the amount as a number.",
    )
    assert captured[0]["formats"][0]["schema"]["properties"]["amount"]["minimum"] == exact


@pytest.mark.parametrize("fresh,http_status", [(True, 200), (True, 403), (False, 200)])
def test_rendered_live_reference_fallback_binds_both_stored_captures(
    tmp_path, monkeypatch, fresh, http_status
):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from harness.web_extract import records

    source = catalog(tmp_path)
    value = pipeline.read_json(source)
    value.update(
        input_mode="live",
        pages=value["pages"][1:],
        live_reference_policy={"maximum_observation_age_seconds": 60},
    )
    page = value["pages"][0]
    page["live_observation"] = {"selector": "#products article", "minimum": 1}
    page["source"]["observed_at"] = (
        datetime.now(UTC).isoformat() if fresh else "2000-01-01T00:00:00Z"
    )
    pipeline.save_json(source, value)
    home = tmp_path / "live"
    queries.prepare(home, source)
    truth = pipeline.read_json(home / "dataset/dataset/ground-truth.json")
    monkeypatch.setattr(
        "harness.http_client.request",
        lambda url, **kwargs: SimpleNamespace(
            status=http_status,
            body=(tmp_path / "static.html").read_bytes(),
            url=url,
            headers={"content-type": "text/html"},
        ),
    )
    monkeypatch.setattr(
        queries,
        "_observe_live",
        lambda cases, **kwargs: {c["id"]: {"status": "failure"} for c in cases},
    )
    if not fresh:
        with pytest.raises(records.LiveSourceAccessError):
            queries.qualify_live(home, list(truth))
        return
    row = queries.qualify_live(home, list(truth))[0]
    assert row["verification_mode"] == "independent_captured_reference"
    assert row["rendered_html_sha256"] == page["source"]["rendered_sha256"]
    assert row["observed_html_sha256"] == page["source"]["sha256"]
    if http_status == 403:
        # A valid current DOM is a separate observation from the historical pair.
        current = "<!-- fresh -->" + (tmp_path / "rendered.html").read_text(encoding="utf-8")
        monkeypatch.setattr(
            queries,
            "_observe_live",
            lambda cases, **kwargs: {
                c["id"]: {
                    "status": "success",
                    "independent": True,
                    "url": c["url"],
                    "outer_html": current,
                    "completion": {"satisfied": True},
                }
                for c in cases
            },
        )
        row = queries.qualify_live(home, list(truth))[0]
        assert row["rendered_html_sha256"] != pipeline.digest(current.encode())
        assert row["current_browser_observation"]["outer_html"] == current
        changed = current.replace("29.50", "39.50")
        monkeypatch.setattr(
            queries,
            "_observe_live",
            lambda cases, **kwargs: {
                c["id"]: {
                    "status": "success",
                    "independent": True,
                    "url": c["url"],
                    "outer_html": changed,
                    "completion": {"satisfied": True},
                }
                for c in cases
            },
        )
        with pytest.raises(ValueError, match="Live reference no longer supported"):
            queries.qualify_live(home, list(truth))
        monkeypatch.setattr(
            queries,
            "_observe_live",
            lambda cases, **kwargs: {c["id"]: {"status": "failure"} for c in cases},
        )
    cid = next(iter(truth))
    retained = home / "dataset/references" / cid / "rendered.html"
    retained.write_bytes(retained.read_bytes().replace(b"29.50", b"39.50"))
    with pytest.raises(records.LiveSourceAccessError):
        queries.qualify_live(home, list(truth))


def test_rendered_source_observation_uses_the_registered_artifact_stage(tmp_path, monkeypatch):
    from pathlib import Path

    seen = []

    def stage(args):
        assert args[:2] == ["webfetch", "headless-observations"]
        assert args[args.index("--attempts") + 1] == "2"
        cases = pipeline.read_json(Path(args[args.index("--dataset") + 1]))["cases"]
        seen.extend(cases)
        output = Path(args[args.index("--output") + 1])
        pipeline.save_json(output, {c["id"]: {"status": "failure"} for c in cases})
        raise SystemExit(1)

    monkeypatch.setattr("harness.cli.main", stage)
    cases = [{"id": "one", "url": "https://example.com/"}]
    assert queries._observe_live(cases, timeout=5) == {"one": {"status": "failure"}}
    assert seen == cases


@pytest.mark.parametrize("initial_content", [
    "shell", "visible", "embedded", "encoded", "encoded-unrelated", "encoded-split",
])
def test_javascript_required_documentation_qualifies_by_acquisition_not_content_genre(
    tmp_path, initial_content
):
    source = catalog(tmp_path)
    value = pipeline.read_json(source)
    page = value['pages'][1]
    rendered = (
        '<html><main id="guide"><p>Supported language: Rust</p>'
        '<pre>cargo install lab-client</pre></main></html>'
    )
    initial = '<html><main id="guide"></main><script src="/guide.js"></script></html>'
    if initial_content == 'visible':
        initial = rendered
    elif initial_content == 'embedded':
        initial += '<script type="application/json">{"language":"Rust",' \
                   '"install":"cargo install lab-client"}</script>'
    elif initial_content.startswith('encoded'):
        import json

        records = [{'language': 'Rust', 'install': 'cargo install lab-client'}]
        if initial_content == 'encoded-unrelated':
            records = [{'language': 'Go', 'install': 'go install lab-client'}]
        elif initial_content == 'encoded-split':
            records = [{'language': 'Rust', 'install': 'another command'},
                       {'language': 'Go', 'install': 'cargo install lab-client'}]
        initial += '<script type="application/json">' + json.dumps({
            'cache': json.dumps({'records': records}),
        }) + '</script>'
    for name, text in [('static.html', initial), ('rendered.html', rendered)]:
        (tmp_path / name).write_text(text, encoding='utf-8')
    page.update(content_kind='technical_documentation', url='https://source.example/guide')
    page['source'].update(
        sha256=pipeline.digest(initial.encode()),
        rendered_sha256=pipeline.digest(rendered.encode()),
    )
    page['regions'] = [dict(id='guide', primary=True, selector='//main[@id="guide"]',
                           characteristics=['javascript', 'documentation_body'])]
    page['queries'] = [dict(
        id='installation',
        query='From the installation guide, copy its supported language and install command.',
        schema=schema({'language': {'type': 'string'}, 'install': {'type': 'string'}}),
        answer={'language': 'Rust', 'install': 'cargo install lab-client'},
        selection=dict(region_id='guide', rationale='The guide body loads through JavaScript.'),
        evidence=dict(leaves=[
            dict(pointer='/language', selector='.//p', raw_value='Rust'),
            dict(pointer='/install', selector='.//pre', raw_value='cargo install lab-client'),
        ], negative_answers=[{'language': 'Guide', 'install': 'Loading'}]),
    )]
    pipeline.save_json(source, value)
    if initial_content in {'shell', 'encoded-unrelated', 'encoded-split'}:
        queries.qualify_page(page, tmp_path)
    else:
        with pytest.raises(ValueError, match='absent before JavaScript|embedded in static source'):
            queries.qualify_page(page, tmp_path)


def navigation_catalog(tmp_path):
    import base64

    source = catalog(tmp_path)
    value = pipeline.read_json(source)
    page = value['pages'][1]
    value['pages'] = [page]
    value['input_mode'] = 'live'
    page['live_observation'] = {'selector': '#products article', 'minimum': 1}
    raw = (tmp_path / 'static.html').read_bytes()
    rendered = (tmp_path / 'rendered.html').read_text(encoding='utf-8')
    receipt = dict(
        case_id=page['id'], url=page['url'], final_url=page['url'], status='success',
        independent=True, checked_at=page['source']['observed_at'], outer_html=rendered,
        capture_policy={'retain_initial_document': True}, completion={'satisfied': True},
        initial_document=dict(url=page['url'], status=200, content_type='text/html',
                              body_base64=base64.b64encode(raw).decode(), bytes=len(raw),
                              sha256=pipeline.digest(raw), rendered_sha256=pipeline.digest(
                                  rendered.encode()), same_document_url=True,
                              same_navigation=True, encoding='utf-8', request_id='request-1',
                              frame_id='frame-1', loader_id='loader-1',
                              rendered_frame_id='frame-1', rendered_loader_id='loader-1'),
    )
    pipeline.save_json(tmp_path / 'navigation.json', receipt)
    page['source']['navigation_capture'] = {
        'input': 'navigation.json',
        'sha256': pipeline.digest((tmp_path / 'navigation.json').read_bytes()),
    }
    pipeline.save_json(source, value)
    return source, value, receipt


def executable_catalog(tmp_path, *, extra_script=""):
    import base64

    source, value, receipt = navigation_catalog(tmp_path)
    value["input_mode"] = "snapshot"
    page = value["pages"][0]
    page["snapshot_execution"] = "javascript"
    page["source"]["input_url"] = "https://frozen.example/version/catalog.html"
    raw = (
        '<html><section id="products"></section><script>'
        'const name=String.fromCharCode(68,101,115,107,32,76,97,109,112);'
        'document.getElementById("products").innerHTML='
        '\'<article><h2>\'+name+\'</h2><p class="price">£\'+(17+12.5).toFixed(2)+'
        '\'</p></article>\';'
        + extra_script + '</script></html>'
    ).encode()
    (tmp_path / "static.html").write_bytes(raw)
    page["source"]["sha256"] = pipeline.digest(raw)
    receipt["url"] = receipt["final_url"] = page["source"]["input_url"]
    receipt["initial_document"].update(
        url=page["source"]["input_url"], body_base64=base64.b64encode(raw).decode(),
        bytes=len(raw), sha256=pipeline.digest(raw),
    )
    pipeline.save_json(tmp_path / "navigation.json", receipt)
    page["source"]["navigation_capture"]["sha256"] = pipeline.digest(
        (tmp_path / "navigation.json").read_bytes()
    )
    pipeline.save_json(source, value)
    return source, value


def executable_resource_controls():
    registry = Path(__file__).resolve().parents[2] / (
        "src/harness/benchmarks/scoring-regressions.json"
    )
    return pipeline.read_json(registry)["web_extract"]["executable-snapshot-resources"]


def bundled_executable_catalog(tmp_path, *, execution="javascript"):
    import base64

    from lxml import html

    source, value = executable_catalog(tmp_path)
    page = value["pages"][0]
    tree = html.fromstring(
        (tmp_path / "static.html").read_bytes(), parser=html.HTMLParser(encoding="utf-8")
    )
    script = tree.xpath("//script")[0]
    program = script.text
    if execution == "javascript-eval":
        program = "Function(" + json.dumps(program) + ")();"
    script.text = None
    script.set("src", "assets/products/app.js")
    style = html.Element("link", rel="stylesheet", href="assets/products/app.css")
    tree.insert(0, style)
    raw = html.tostring(tree, encoding="utf-8")
    (tmp_path / "static.html").write_bytes(raw)
    page.update(snapshot_execution=execution, asset_scope="products", assets=[])
    for name, body in [("app.js", program.encode()), ("app.css", b"#products{color:navy}")]:
        (tmp_path / name).write_bytes(body)
        page["assets"].append({"name": name, "input": name, "sha256": pipeline.digest(body)})
    page["source"]["sha256"] = pipeline.digest(raw)
    receipt = pipeline.read_json(tmp_path / "navigation.json")
    receipt["initial_document"].update(
        body_base64=base64.b64encode(raw).decode(), bytes=len(raw), sha256=pipeline.digest(raw)
    )
    pipeline.save_json(tmp_path / "navigation.json", receipt)
    page["source"]["navigation_capture"]["sha256"] = pipeline.digest(
        (tmp_path / "navigation.json").read_bytes()
    )
    pipeline.save_json(source, value)
    return source, value


@pytest.mark.parametrize("unit", ["query", "page"])
@pytest.mark.parametrize("literal", ['{"x":1}', '[1,2]', '{"nested":["quoted"]}'])
@pytest.mark.parametrize("embedded", [False, True])
def test_literal_json_strings_in_frozen_resources_keep_their_scalar_identity(
    tmp_path, unit, literal, embedded
):
    from lxml import html

    source, value = bundled_executable_catalog(tmp_path)
    page = value["pages"][0]
    query = page["queries"][0]
    query.update(query="Return the literal text of the rendered value paragraph.",
                 schema=schema({"value": {"type": "string"}}), answer={"value": literal},
                 evidence={"leaves": [{"pointer": "/value", "selector": ".//p[@class='literal']",
                                      "raw_value": literal}],
                           "negative_answers": [{"value": "Other value"}]})
    page["queries"] = [query]
    tree = html.fromstring((tmp_path / "rendered.html").read_bytes())
    paragraph = html.Element("p", {"class": "literal"})
    paragraph.text = literal
    tree.xpath("//*[@id='products']/article")[0].append(paragraph)
    rendered = html.tostring(tree, encoding="utf-8")
    (tmp_path / "rendered.html").write_bytes(rendered)
    page["source"]["rendered_sha256"] = pipeline.digest(rendered)
    program = (tmp_path / "app.js").read_bytes() + (
        "\nconst paragraph=document.createElement('p');paragraph.className='literal';"
        "paragraph.textContent=String.fromCharCode(" + ",".join(map(str, map(ord, literal)))
        + ");document.querySelector('#products article').append(paragraph);"
    ).encode()
    if embedded:
        program += ("\nwindow.cache=" + json.dumps({"value": literal}) + ";").encode()
    (tmp_path / "app.js").write_bytes(program)
    page["assets"][0]["sha256"] = pipeline.digest(program)
    receipt = pipeline.read_json(tmp_path / "navigation.json")
    receipt["outer_html"] = rendered.decode()
    receipt["initial_document"]["rendered_sha256"] = pipeline.digest(rendered)
    pipeline.save_json(tmp_path / "navigation.json", receipt)
    page["source"]["navigation_capture"]["sha256"] = pipeline.digest(
        (tmp_path / "navigation.json").read_bytes())
    pipeline.save_json(source, value)
    if embedded:
        with pytest.raises(ValueError, match="embedded"):
            queries.prepare(tmp_path / "home", source, unit=unit)
    else:
        queries.prepare(tmp_path / "home", source, unit=unit)


@pytest.mark.parametrize("unit", ["query", "page"])
@pytest.mark.parametrize("execution", [
    c["mutation"] for c in executable_resource_controls() if c["expected"]
])
def test_frozen_application_resources_are_shared_across_request_units(tmp_path, unit, execution):
    from harness.web_extract import snapshots

    source, value = bundled_executable_catalog(tmp_path, execution=execution)
    home = tmp_path / "home"
    queries.prepare(home, source, unit=unit)
    truth = pipeline.read_json(home / "dataset/dataset/ground-truth.json")
    assert all(ref["asset_scope"] == "products" for ref in truth.values())
    assert snapshots.resource_inventory(home) == {
        "assets/products/" + a["name"]: a["sha256"] for a in value["pages"][0]["assets"]
    }
    assert queries.score(truth, {cid: r["values"] for cid, r in truth.items()})[
        "query_accuracy"
    ]["rate"] == 1
    built = snapshots.build({"synthetic": home}, tmp_path / "site", huggingface={
        "repository": "example/data", "revision": "a" * 40,
    })
    item = built["datasets"]["synthetic"]
    for name in item["resources"]:
        assert (tmp_path / "site" / item["path"] / name).read_bytes() == (
            home / "dataset" / name
        ).read_bytes()
    policy = (tmp_path / "site/_headers").read_text(encoding="utf-8")
    assert "connect-src 'self'" in policy
    assert ("unsafe-eval" in policy) is (execution == "javascript-eval")


@pytest.mark.parametrize("mutation", [
    c["mutation"] for c in executable_resource_controls() if not c["expected"]
])
def test_frozen_application_rejects_unbound_resources(tmp_path, mutation):
    source, value = bundled_executable_catalog(tmp_path)
    page = value["pages"][0]
    if mutation == "missing":
        page["assets"].pop(0)
    elif mutation == "hash":
        (tmp_path / "app.js").write_bytes(b"changed application")
    elif mutation == "unsafe-name":
        page["assets"][0]["name"] = "../app.js"
    elif mutation == "payload":
        body = (tmp_path / "app.js").read_bytes() + (
            "\nwindow.answer=" + json.dumps(page["queries"][0]["answer"]) + ";"
        ).encode()
        (tmp_path / "app.js").write_bytes(body)
        page["assets"][0]["sha256"] = pipeline.digest(body)
    elif mutation == "json-payload":
        body = json.dumps(page["queries"][0]["answer"]).encode()
        (tmp_path / "answer.json").write_bytes(body)
        page["assets"].append({
            "name": "answer.json", "input": "answer.json", "sha256": pipeline.digest(body)
        })
    else:
        page["asset_scope"] = "../other"
    pipeline.save_json(source, value)
    with pytest.raises(ValueError):
        queries.prepare(tmp_path / "home", source)


def test_shared_application_resource_cannot_be_overwritten_by_another_page(tmp_path):
    import copy

    source, value = bundled_executable_catalog(tmp_path)
    second = copy.deepcopy(value["pages"][0])
    second.update(id="second", source_task_ids=["second"])
    changed = (tmp_path / "app.js").read_bytes() + b"\n// same output, different source"
    (tmp_path / "second.js").write_bytes(changed)
    second["assets"][0].update(input="second.js", sha256=pipeline.digest(changed))
    value["pages"].append(second)
    pipeline.save_json(source, value)
    with pytest.raises(ValueError, match="resource"):
        queries.prepare(tmp_path / "home", source)


@pytest.mark.parametrize("embedded", [c["embedded"] for c in pipeline.read_json(
    Path(__file__).resolve().parents[2] / "src/harness/benchmarks/scoring-regressions.json"
)["web_extract"]["embedded-state-decoder"]])
def test_large_application_source_is_qualified_within_a_bounded_budget(tmp_path, embedded):
    import subprocess
    import sys

    source, value = bundled_executable_catalog(tmp_path)
    program = b"//" + b"x" * 4_000_000 + b"\n" + b"void {notJson:1};" * 50_000
    program += (tmp_path / "app.js").read_bytes()
    if embedded:
        payload = {**value["pages"][0]["queries"][0]["answer"], "padding": "x" * 2_000_000}
        program += ("\nwindow.answer=" + json.dumps(payload) + ";").encode()
    (tmp_path / "app.js").write_bytes(program)
    value["pages"][0]["assets"][0]["sha256"] = pipeline.digest(program)
    pipeline.save_json(source, value)
    code = """
import sys
from pathlib import Path
from harness.web_extract import queries
from harness.web_extract.pipeline import read_json
try:
    queries.prepare(Path(sys.argv[2]), Path(sys.argv[1]))
    truth = read_json(Path(sys.argv[2]) / 'dataset/dataset/ground-truth.json')
    gold = {cid:r['values'] for cid,r in truth.items()}
    assert queries.score(truth, gold)['query_accuracy']['rate'] == 1
except ValueError as error:
    assert sys.argv[3] == 'True' and 'embedded' in str(error), str(error)
else:
    assert sys.argv[3] == 'False', 'Complete answer payload was accepted'
"""
    subprocess.run(
        [sys.executable, "-c", code, str(source), str(tmp_path / "home"), str(embedded)],
        check=True, capture_output=True, timeout=15,
    )


@pytest.mark.parametrize("unit", ["query", "page"])
@pytest.mark.parametrize("execution", [
    c["mutation"] for c in executable_resource_controls() if c["expected"]
])
def test_local_server_runs_only_frozen_application_resources(
    tmp_path, monkeypatch, unit, execution
):
    import http.server
    import os
    import threading

    engine = pytest.importorskip("playwright.sync_api")
    from harness.reporting.visual import browser_executable

    try:
        binary = os.environ.get("WEBSTONE_TEST_BROWSER_BINARY") or browser_executable()
    except ValueError:
        pytest.skip("Install Chromium or set WEBSTONE_TEST_BROWSER_BINARY")
    source, value = bundled_executable_catalog(tmp_path, execution=execution)
    program = (tmp_path / "app.js").read_bytes() + (
        b'fetch("https://remote.example/current").catch(()=>'
        b'document.documentElement.dataset.remoteBlocked="yes");'
    )
    (tmp_path / "app.js").write_bytes(program)
    value["pages"][0]["assets"][0]["sha256"] = pipeline.digest(program)
    pipeline.save_json(source, value)
    home = tmp_path / "home"
    queries.prepare(home, source, unit=unit)
    cid = next(iter(pipeline.read_json(home / "dataset/dataset/ground-truth.json")))
    server_type = http.server.ThreadingHTTPServer
    servers = []

    def start_server(address, handler):
        server = server_type(("127.0.0.1", 0), handler)
        servers.append(server)
        serve = server.serve_forever
        server.serve_forever = lambda: threading.Thread(target=serve, daemon=True).start()
        return server

    monkeypatch.setattr(http.server, "ThreadingHTTPServer", start_server)
    pipeline.serve_fixtures(home, port=0)
    server = servers[0]
    try:
        with engine.sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=binary, headless=True)
            try:
                page = browser.new_page()
                attempted = []
                page.route("https://remote.example/**", lambda route: (
                    attempted.append(route.request.url), route.abort()
                ))
                response = page.goto(f"http://127.0.0.1:{server.server_port}/{cid}.html")
                assert ("unsafe-eval" in response.headers["content-security-policy"]) is (
                    execution == "javascript-eval"
                )
                assert page.locator("#products h2").inner_text() == "Desk Lamp"
                assert page.locator("#products .price").inner_text() == "£29.50"
                assert page.locator("#products").evaluate(
                    "e=>getComputedStyle(e).color"
                ) == "rgb(0, 0, 128)"
                page.wait_for_function("document.documentElement.dataset.remoteBlocked==='yes'")
                assert attempted == []
                assert page.request.get(
                    f"http://127.0.0.1:{server.server_port}/assets/products/undeclared.js"
                ).status == 404
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("unit", ["query", "page"])
def test_executable_snapshot_keeps_original_url_and_native_json_contract(tmp_path, unit):
    from harness.web_extract import snapshots

    registry = Path(__file__).resolve().parents[2] / (
        "src/harness/benchmarks/scoring-regressions.json"
    )
    controls = pipeline.read_json(registry)["web_extract"]["executable-snapshot-input"]
    assert any(c["mutation"] == "none" and c["expected"] for c in controls)

    source, value = executable_catalog(tmp_path)
    home = tmp_path / "home"
    queries.prepare(home, source, unit=unit)
    manifest = pipeline.validate_dataset(home)
    truth = pipeline.read_json(home / "dataset/dataset/ground-truth.json")
    assert manifest["snapshot_execution"] == {cid: "javascript" for cid in truth}
    assert all(ref["url"] == value["pages"][0]["url"] for ref in truth.values())
    assert queries.score(truth, {cid: ref["values"] for cid, ref in truth.items()})[
        "query_accuracy"
    ]["rate"] == 1
    root = tmp_path / "site"
    result = snapshots.build(
        {"synthetic": home}, root,
        huggingface={"repository": "example/data", "revision": "a" * 40},
    )
    item = result["datasets"]["synthetic"]
    assert item["execution"] == manifest["snapshot_execution"]
    assert "! Content-Security-Policy" in (root / "_headers").read_text(encoding="utf-8")
    assert "script-src 'unsafe-inline'" in (root / "_headers").read_text(encoding="utf-8")
    assert "unsafe-eval" not in (root / "_headers").read_text(encoding="utf-8")
    for cid in truth:
        assert (root / item["path"] / (cid + ".html")).read_bytes() == (
            tmp_path / "static.html"
        ).read_bytes()


@pytest.mark.parametrize("mutation", [
    c["mutation"] for c in pipeline.read_json(
        Path(__file__).resolve().parents[2]
        / "src/harness/benchmarks/scoring-regressions.json"
    )["web_extract"]["executable-snapshot-input"] if not c["expected"]
])
def test_executable_snapshot_rejects_unsupported_input_contracts(tmp_path, mutation):
    import base64

    source, value = executable_catalog(tmp_path)
    page = value["pages"][0]
    if mutation == "live":
        value["input_mode"] = "live"
    elif mutation == "unknown":
        page["snapshot_execution"] = "arbitrary-script-policy"
    else:
        raw = (
            b'<html><section id="products"></section><script src="https://remote.example/x.js">'
            b'</script></html>' if mutation == "external" else
            (tmp_path / "rendered.html").read_bytes() + b"<script>void 0;</script>"
        )
        (tmp_path / "static.html").write_bytes(raw)
        page["source"]["sha256"] = pipeline.digest(raw)
        receipt = pipeline.read_json(tmp_path / "navigation.json")
        receipt["initial_document"].update(
            body_base64=base64.b64encode(raw).decode(), bytes=len(raw), sha256=pipeline.digest(raw)
        )
        pipeline.save_json(tmp_path / "navigation.json", receipt)
        page["source"]["navigation_capture"]["sha256"] = pipeline.digest(
            (tmp_path / "navigation.json").read_bytes()
        )
    pipeline.save_json(source, value)
    with pytest.raises(ValueError):
        queries.prepare(tmp_path / "home", source)


def test_local_snapshot_server_executes_declared_inputs_and_blocks_remote_fetch_and_eval(
    tmp_path, monkeypatch
):
    import http.server
    import os
    import threading

    engine = pytest.importorskip("playwright.sync_api")
    from harness.reporting.visual import browser_executable

    try:
        binary = os.environ.get("WEBSTONE_TEST_BROWSER_BINARY") or browser_executable()
    except ValueError:
        pytest.skip("Install Chromium or set WEBSTONE_TEST_BROWSER_BINARY")
    source, value = executable_catalog(tmp_path, extra_script=(
        'fetch("https://remote.example/current-data").catch(()=>'
        'document.documentElement.dataset.remoteBlocked="true");'
        'try{eval("window.evalAllowed=true")}catch(e){'
        'document.documentElement.dataset.evalBlocked="true"}'
    ))
    static_root = tmp_path / "static"
    static_root.mkdir()
    static_source = catalog(static_root)
    article = pipeline.read_json(static_source)["pages"][0]
    raw = (static_root / "article.html").read_bytes() + b'<script>window.marker=true</script>'
    (static_root / "article.html").write_bytes(raw)
    article["source"].update(input=str(static_root / "article.html"), sha256=pipeline.digest(raw))
    value["pages"].append(article)
    pipeline.save_json(source, value)
    home = tmp_path / "home"
    queries.prepare(home, source, unit="page")
    truth = pipeline.read_json(home / "dataset/dataset/ground-truth.json")
    ids = {ref["task"]["page_id"]: cid for cid, ref in truth.items()}
    server_type = http.server.ThreadingHTTPServer
    servers = []

    def start_server(address, handler):
        server = server_type(("127.0.0.1", 0), handler)
        servers.append(server)
        serve = server.serve_forever
        server.serve_forever = lambda: threading.Thread(target=serve, daemon=True).start()
        return server

    monkeypatch.setattr(http.server, "ThreadingHTTPServer", start_server)
    pipeline.serve_fixtures(home, port=0)
    server = servers[0]
    origin = "http://127.0.0.1:" + str(server.server_port)
    try:
        with engine.sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=binary, headless=True)
            try:
                page = browser.new_page()
                attempted = []
                page.route("https://remote.example/**", lambda route: (
                    attempted.append(route.request.url), route.abort()
                ))
                response = page.goto(origin + "/" + ids["catalog"] + ".html")
                assert "script-src 'unsafe-inline'" in response.headers["content-security-policy"]
                assert page.locator("#products h2").inner_text() == "Desk Lamp"
                assert page.locator("#products .price").inner_text() == "£29.50"
                page.wait_for_function("document.documentElement.dataset.remoteBlocked === 'true'")
                assert page.evaluate("document.documentElement.dataset.evalBlocked") == "true"
                assert page.evaluate("window.evalAllowed") is None and attempted == []
                response = page.goto(origin + "/" + ids["article"] + ".html")
                assert "script-src" not in response.headers["content-security-policy"]
                assert page.locator("#org").inner_text() == "Harbor Lab"
                assert page.evaluate("window.marker") is None
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("policy", ["valid", "valid-assets", "missing", "static", "unrestricted"])
def test_executable_remote_input_requires_its_served_execution_policy(
    tmp_path, monkeypatch, policy
):
    from types import SimpleNamespace

    from harness.web_extract import snapshots

    source, _ = executable_catalog(tmp_path)
    home = tmp_path / "home"
    queries.prepare(home, source)
    cid = next(iter(pipeline.read_json(home / "dataset/dataset/ground-truth.json")))
    headers = {} if policy == "missing" else {"content-security-policy": {
        "valid": snapshots.content_security_policy("javascript"),
        "valid-assets": snapshots.content_security_policy("javascript", assets=True),
        "static": snapshots.content_security_policy(),
        "unrestricted": "default-src *; script-src 'unsafe-inline' 'unsafe-eval' *",
    }[policy]}
    monkeypatch.setattr(pipeline, "request", lambda url, **kw: SimpleNamespace(
        status=200, url=url, headers=headers,
        body=(home / "dataset/html" / (cid + ".html")).read_bytes(),
    ))
    if policy in {"valid", "valid-assets"}:
        receipt = pipeline.qualify_fixture(home, "https://frozen.example/version", cid)
        assert receipt["snapshot_execution"] == "javascript"
    else:
        with pytest.raises(ValueError, match="execution policy"):
            pipeline.qualify_fixture(home, "https://frozen.example/version", cid)


def test_remote_executable_input_rejects_a_missing_manifest_execution_entry(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from harness.web_extract import snapshots

    source, _ = executable_catalog(tmp_path)
    home = tmp_path / "home"
    queries.prepare(home, source)
    cid = next(iter(pipeline.read_json(home / "dataset/dataset/ground-truth.json")))
    manifest = pipeline.read_json(home / "dataset/manifest.json")
    del manifest["snapshot_execution"]
    pipeline.save_json(home / "dataset/manifest.json", manifest)
    monkeypatch.setattr(pipeline, "request", lambda url, **kw: SimpleNamespace(
        status=200, url=url,
        headers={"content-security-policy": snapshots.content_security_policy()},
        body=(home / "dataset/html" / (cid + ".html")).read_bytes()))
    with pytest.raises(ValueError, match="Snapshot execution differs"):
        pipeline.qualify_fixture(home, "https://frozen.example/version", cid)


@pytest.mark.parametrize("unit", ["query", "page"])
@pytest.mark.parametrize("assets_allowed", [False, True])
def test_remote_bundled_application_requires_its_asset_execution_policy(
    tmp_path, monkeypatch, unit, assets_allowed
):
    from types import SimpleNamespace

    from harness.web_extract import snapshots

    source, _ = bundled_executable_catalog(tmp_path)
    home = tmp_path / "home"
    queries.prepare(home, source, unit=unit)
    cid = next(iter(pipeline.read_json(home / "dataset/dataset/ground-truth.json")))
    monkeypatch.setattr(pipeline, "request", lambda url, **kw: SimpleNamespace(
        status=200, url=url,
        headers={"content-security-policy": snapshots.content_security_policy(
            "javascript", assets=assets_allowed)},
        body=(home / "dataset/html" / (cid + ".html")).read_bytes()))
    if assets_allowed:
        assert pipeline.qualify_fixture(home, "https://frozen.example/version", cid)[
            "snapshot_execution"] == "javascript"
    else:
        with pytest.raises(ValueError, match="execution policy"):
            pipeline.qualify_fixture(home, "https://frozen.example/version", cid)


@pytest.mark.parametrize("unit", ["query", "page"])
@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize("kind", ["cerberus", "wechat"])
def test_rendered_gate_is_access_failure_even_when_old_answer_facts_remain(
    tmp_path, monkeypatch, unit, fallback, kind
):
    from datetime import UTC, datetime

    from harness import http_client
    from harness.web_extract import records

    source, value, receipt = navigation_catalog(tmp_path)
    if fallback:
        value["live_reference_policy"] = {"maximum_observation_age_seconds": 60}
        value["pages"][0]["source"]["observed_at"] = receipt["checked_at"] = (
            datetime.now(UTC).isoformat()
        )
        pipeline.save_json(tmp_path / "navigation.json", receipt)
        value["pages"][0]["source"]["navigation_capture"]["sha256"] = pipeline.digest(
            (tmp_path / "navigation.json").read_bytes()
        )
    pipeline.save_json(source, value)
    home = tmp_path / "home"
    queries.prepare(home, source, unit=unit)
    observed = copy.deepcopy(receipt)
    marker = (
        '<script id="challenge-script" x-challenge="synthetic" '
        'src="/.cerberus/static/assets/main-example.js"></script>'
        if kind == "cerberus" else
        '<a id="js_verify">Verify</a>'
        '<script>var PAGE_MID="mmbizwap:secitptpage/verify.html";</script>'
    )
    observed["outer_html"] = marker + observed["outer_html"]
    monkeypatch.setattr(queries, "_observe_live", lambda *a, **kw: {"catalog": observed})

    def unrelated_http(*args, **kwargs):
        pytest.fail("A paired gate observation must not trigger another source request")

    monkeypatch.setattr(http_client, "request", unrelated_http)
    truth = pipeline.read_json(home / "dataset/dataset/ground-truth.json")
    if fallback:
        rows = queries.qualify_live(home, list(truth))
        assert all(row["source_state"] == "access_unavailable" for row in rows)
        assert all(row["verification_mode"] == "independent_captured_reference" for row in rows)
    else:
        with pytest.raises(records.LiveSourceAccessError):
            queries.qualify_live(home, list(truth))


@pytest.mark.parametrize('mutation', [
    'raw', 'rendered', 'url', 'missing', 'flag', 'loader', 'frame', 'encoding',
])
def test_navigation_claim_rejects_unpaired_sources_even_when_answer_facts_match(tmp_path, mutation):
    source, value, receipt = navigation_catalog(tmp_path)
    if mutation == 'raw':
        raw = (tmp_path / 'static.html').read_bytes() + b'<!-- another HTTP request -->'
        (tmp_path / 'static.html').write_bytes(raw)
        value['pages'][0]['source']['sha256'] = pipeline.digest(raw)
    elif mutation == 'rendered':
        rendered = (tmp_path / 'rendered.html').read_bytes() + b'<!-- another rendering -->'
        (tmp_path / 'rendered.html').write_bytes(rendered)
        value['pages'][0]['source']['rendered_sha256'] = pipeline.digest(rendered)
    else:
        if mutation == 'url':
            receipt['url'] = 'https://other.example/page'
        elif mutation == 'flag':
            receipt['initial_document']['same_navigation'] = False
        elif mutation in {'loader', 'frame'}:
            receipt['initial_document']['rendered_' + mutation + '_id'] = 'another-document'
        elif mutation == 'encoding':
            receipt['initial_document']['encoding'] = 'guess'
        else:
            del receipt['initial_document']
        pipeline.save_json(tmp_path / 'navigation.json', receipt)
        value['pages'][0]['source']['navigation_capture']['sha256'] = pipeline.digest(
            (tmp_path / 'navigation.json').read_bytes())
    pipeline.save_json(source, value)
    with pytest.raises(ValueError, match='navigation'):
        queries.prepare(tmp_path / 'home', source)


def test_navigation_replay_uses_retained_encoding_instead_of_original_http_charset(tmp_path):
    source, value, receipt = navigation_catalog(tmp_path)
    receipt['initial_document']['content_type'] = 'text/html; charset=iso-8859-1'
    response = queries._navigation_response(value['pages'][0]['url'], receipt)
    assert response.headers['content-type'] == 'text/html; charset=utf-8'


@pytest.mark.parametrize('unit', ['query', 'page'])
@pytest.mark.parametrize('headless', [True, False])
def test_navigation_reference_is_private_and_live_check_reuses_the_same_response(
    tmp_path, monkeypatch, unit, headless
):
    from harness import http_client

    source, value, receipt = navigation_catalog(tmp_path)
    value['pages'][0]['live_observation']['headless'] = headless
    pipeline.save_json(source, value)
    home = tmp_path / 'home'
    queries.prepare(home, source, unit=unit)
    provenance = pipeline.read_json(home / 'dataset/provenance.json')
    case_id = next(iter(provenance))
    bound = provenance[case_id]['qualification']['source']['navigation_capture']
    assert pipeline.digest((home / 'dataset' / bound['input']).read_bytes()) == bound['sha256']
    compiled = query_contract.compile_cases(value, unit=unit)
    assert set(compiled[0]['input']) == {'url', 'query', 'schema'}
    def observe(cases, **kwargs):
        assert cases[0]['source_verification']['browser_observation']['headless'] is headless
        return {'catalog': receipt}

    monkeypatch.setattr(queries, '_observe_live', observe)

    def unrelated_http(*args, **kwargs):
        pytest.fail('A second HTTP request cannot establish same-navigation JavaScript dependence')

    monkeypatch.setattr(http_client, 'request', unrelated_http)
    rows = queries.qualify_live(home, [case_id])
    assert rows[0]['observed_html_sha256'] == receipt['initial_document']['sha256']
    assert rows[0]['source_attempts'][0]['route'] == 'browser_navigation_response'


def test_navigation_capture_allows_static_snapshot_when_raw_body_supports_the_answers(tmp_path):
    import base64

    source, value, receipt = navigation_catalog(tmp_path)
    page = value['pages'][0]
    page['required_characteristics'] = ['primary_body']
    page['regions'][0]['characteristics'] = ['primary_body', 'product_records']
    raw = (tmp_path / 'rendered.html').read_bytes() + b'<!-- initial response framing -->'
    (tmp_path / 'static.html').write_bytes(raw)
    receipt['initial_document'].update(body_base64=base64.b64encode(raw).decode(),
                                       bytes=len(raw), sha256=pipeline.digest(raw))
    pipeline.save_json(tmp_path / 'navigation.json', receipt)
    page['source'].update(sha256=pipeline.digest(raw))
    page['source']['navigation_capture']['sha256'] = pipeline.digest(
        (tmp_path / 'navigation.json').read_bytes())
    value['input_mode'] = 'snapshot'
    pipeline.save_json(source, value)
    queries.prepare(tmp_path / 'home', source)
    assert (tmp_path / 'home/dataset/manifest.json').is_file()


@pytest.mark.parametrize('fresh', [True, False])
def test_navigation_access_failure_uses_only_a_valid_explicit_captured_policy(
    tmp_path, monkeypatch, fresh
):
    from datetime import UTC, datetime

    from harness import http_client
    from harness.web_extract import records

    source, value, receipt = navigation_catalog(tmp_path)
    value['live_reference_policy'] = {'maximum_observation_age_seconds': 60}
    observed = datetime.now(UTC).isoformat() if fresh else '2000-01-01T00:00:00Z'
    value['pages'][0]['source']['observed_at'] = observed
    receipt['checked_at'] = observed
    pipeline.save_json(tmp_path / 'navigation.json', receipt)
    value['pages'][0]['source']['navigation_capture']['sha256'] = pipeline.digest(
        (tmp_path / 'navigation.json').read_bytes())
    pipeline.save_json(source, value)
    home = tmp_path / 'home'
    queries.prepare(home, source)
    truth = pipeline.read_json(home / 'dataset/dataset/ground-truth.json')
    monkeypatch.setattr(
        queries, '_observe_live', lambda *a, **kw: {'catalog': {'status': 'failure'}}
    )

    def unrelated_http(*args, **kwargs):
        pytest.fail('Failed paired observation must not trigger an unrelated replacement request')

    monkeypatch.setattr(http_client, 'request', unrelated_http)
    if fresh:
        row = queries.qualify_live(home, list(truth))[0]
        assert row['verification_mode'] == 'independent_captured_reference'
    else:
        with pytest.raises(records.LiveSourceAccessError):
            queries.qualify_live(home, list(truth))


@pytest.mark.parametrize('unit', ['query', 'page'])
@pytest.mark.parametrize('captured_fallback', [False, True])
def test_navigation_access_failures_retain_browser_diagnostics(
    tmp_path, monkeypatch, unit, captured_fallback
):
    from datetime import UTC, datetime

    from harness import http_client
    from harness.web_extract import records

    source, value, receipt = navigation_catalog(tmp_path)
    if captured_fallback:
        value['live_reference_policy'] = {'maximum_observation_age_seconds': 60}
        observed = datetime.now(UTC).isoformat()
        value['pages'][0]['source']['observed_at'] = receipt['checked_at'] = observed
        pipeline.save_json(tmp_path / 'navigation.json', receipt)
        value['pages'][0]['source']['navigation_capture']['sha256'] = pipeline.digest(
            (tmp_path / 'navigation.json').read_bytes())
    pipeline.save_json(source, value)
    home = tmp_path / 'home'
    queries.prepare(home, source, unit=unit)
    truth = pipeline.read_json(home / 'dataset/dataset/ground-truth.json')
    observation = {
        'status': 'failure', 'independent': True,
        'url': value['pages'][0]['url'], 'attempt_count': 1,
        'attempt_errors': [{'attempt': 1, 'type': 'Error',
                            'message': 'Page.goto: Download is starting'}],
        'completion': {'satisfied': False, 'timeout_ms': 30000},
    }
    monkeypatch.setattr(queries, '_observe_live', lambda *a, **kw: {'catalog': observation})
    monkeypatch.setattr(http_client, 'request', lambda *a, **kw: pytest.fail(
        'A failed browser navigation cannot trigger an unrelated replacement request'))
    if captured_fallback:
        rows = queries.qualify_live(home, list(truth))
        diagnostics = [row['current_browser_observation'] for row in rows]
        assert all(row['source_state'] == 'access_unavailable' for row in rows)
    else:
        with pytest.raises(records.LiveSourceAccessError) as caught:
            queries.qualify_live(home, list(truth))
        assert caught.value.validity == 'unresolved'
        diagnostics = [caught.value.source_attempts[-1]['current_browser_observation']]
    assert all(detail['attempt_errors'] == observation['attempt_errors'] for detail in diagnostics)
    assert all(detail['completion'] == observation['completion'] for detail in diagnostics)


def frame_navigation_catalog(tmp_path):
    import base64
    import copy

    source, value, receipt = navigation_catalog(tmp_path)
    page = value['pages'][0]
    parent = copy.deepcopy(receipt)
    shell = ('<html><body>Parent shell<iframe id="frame" src="/child"></iframe>'
             '<iframe id="other" src="/other"></iframe></body></html>')
    parent['outer_html'] = shell
    parent['initial_document'].update(
        body_base64=base64.b64encode(shell.encode()).decode(), bytes=len(shell.encode()),
        sha256=pipeline.digest(shell.encode()), rendered_sha256=pipeline.digest(shell.encode()),
        frame_id='parent-frame', rendered_frame_id='parent-frame',
    )
    receipt['capture_policy']['frame_selector'] = '#frame'
    receipt['frame_source'] = {'selector': '#frame', 'parent': parent}
    receipt['initial_document'].update(
        url='https://source.example/child', parent_frame_id='parent-frame'
    )
    page['live_observation']['frame_selector'] = '#frame'
    pipeline.save_json(tmp_path / 'navigation.json', receipt)
    page['source']['navigation_capture']['sha256'] = pipeline.digest(
        (tmp_path / 'navigation.json').read_bytes())
    pipeline.save_json(source, value)
    return source, value, receipt


@pytest.mark.parametrize("unit", ["query", "page"])
@pytest.mark.parametrize("status", [200, 429, 503])
@pytest.mark.parametrize("target", ["document", "parent"])
@pytest.mark.parametrize("fallback", ["none", "fresh", "expired"])
def test_retained_http_errors_follow_source_access_policy_and_preserve_status(
    tmp_path, monkeypatch, unit, status, target, fallback
):
    import copy
    from datetime import UTC, datetime

    from harness.web_extract import records

    source, value, receipt = (
        frame_navigation_catalog(tmp_path) if target == "parent" else navigation_catalog(tmp_path)
    )
    observed = datetime.now(UTC).isoformat() if fallback != "expired" else "2000-01-01T00:00:00Z"
    value["pages"][0]["source"]["observed_at"] = receipt["checked_at"] = observed
    if "frame_source" in receipt:
        receipt["frame_source"]["parent"]["checked_at"] = observed
    if fallback != "none":
        value["live_reference_policy"] = {"maximum_observation_age_seconds": 3600}
    pipeline.save_json(tmp_path / "navigation.json", receipt)
    value["pages"][0]["source"]["navigation_capture"]["sha256"] = pipeline.digest(
        (tmp_path / "navigation.json").read_bytes())
    pipeline.save_json(source, value)
    home = tmp_path / "home"
    queries.prepare(home, source, unit=unit)
    truth = pipeline.read_json(home / "dataset/dataset/ground-truth.json")
    current = copy.deepcopy(receipt)
    selected = current if target == "document" else current["frame_source"]["parent"]
    selected["initial_document"]["status"] = status
    monkeypatch.setattr(queries, "_observe_live", lambda *a, **kw: {"catalog": current})
    monkeypatch.setattr("harness.http_client.request", lambda *a, **kw: pytest.fail(
        "A paired HTTP error must not trigger an unrelated source request"))
    if status == 200 or fallback == "fresh":
        rows = queries.qualify_live(home, list(truth))
        if status != 200:
            assert all(row["verification_mode"] == "independent_captured_reference" for row in rows)
            for row in rows:
                retained = row["current_browser_observation"]
                retained = retained if target == "document" else retained["frame_source"]["parent"]
                assert retained["initial_document"]["status"] == status
    else:
        with pytest.raises(records.LiveSourceAccessError) as caught:
            queries.qualify_live(home, list(truth))
        detail = caught.value.source_attempts[-1]["current_browser_observation"]
        assert detail["navigation_http_status"][target] == status


@pytest.mark.parametrize("unit", ["query", "page"])
@pytest.mark.parametrize("policy", ["frame", "locale", "both"])
@pytest.mark.parametrize("fresh", [False, True])
def test_navigation_fallback_preserves_frame_and_locale_source_policy(
    tmp_path, monkeypatch, unit, policy, fresh
):
    from datetime import UTC, datetime

    from harness.web_extract import records

    source, value, receipt = (
        frame_navigation_catalog(tmp_path) if policy != "locale" else navigation_catalog(tmp_path)
    )
    page = value["pages"][0]
    if policy != "frame":
        page["live_observation"]["locale"] = "en-US"
        receipt["capture_policy"]["locale"] = "en-US"
    value["live_reference_policy"] = {"maximum_observation_age_seconds": 3600}
    page["source"]["observed_at"] = (
        datetime.now(UTC).isoformat() if fresh else "2000-01-01T00:00:00Z")
    receipt["checked_at"] = page["source"]["observed_at"]
    if "frame_source" in receipt:
        receipt["frame_source"]["parent"]["checked_at"] = receipt["checked_at"]
    pipeline.save_json(tmp_path / "navigation.json", receipt)
    page["source"]["navigation_capture"]["sha256"] = pipeline.digest(
        (tmp_path / "navigation.json").read_bytes())
    pipeline.save_json(source, value)
    home = tmp_path / "home"
    queries.prepare(home, source, unit=unit)
    truth = pipeline.read_json(home / "dataset/dataset/ground-truth.json")
    monkeypatch.setattr(queries, "_observe_live", lambda cases, **kw: {
        case["id"]: {"status": "failure"} for case in cases})
    monkeypatch.setattr("harness.http_client.request", lambda *a, **kw: pytest.fail(
        "An unavailable browser source must use the retained policy-bound observation"))
    if fresh:
        rows = queries.qualify_live(home, list(truth))
        assert all(row["verification_mode"] == "independent_captured_reference" for row in rows)
    else:
        with pytest.raises(records.LiveSourceAccessError):
            queries.qualify_live(home, list(truth))


@pytest.mark.parametrize('unit', ['query', 'page'])
def test_frame_query_keeps_parent_url_and_reuses_child_source(tmp_path, monkeypatch, unit):
    source, value, receipt = frame_navigation_catalog(tmp_path)
    home = tmp_path / 'home'
    queries.prepare(home, source, unit=unit)
    compiled = query_contract.compile_cases(value, unit=unit)
    assert compiled[0]['input']['url'] == value['pages'][0]['url']
    assert set(compiled[0]['input']) == {'url', 'query', 'schema'}

    def observe(cases, **kwargs):
        assert cases[0]['source_verification']['browser_observation']['frame_selector'] == '#frame'
        return {'catalog': receipt}

    monkeypatch.setattr(queries, '_observe_live', observe)
    from harness import http_client

    monkeypatch.setattr(
        http_client, 'request', lambda *a, **k: pytest.fail('Unpaired HTTP request')
    )
    truth = pipeline.read_json(home / 'dataset/dataset/ground-truth.json')
    rows = queries.qualify_live(home, list(truth))
    assert all(r['observed_html_sha256'] == receipt['initial_document']['sha256'] for r in rows)
    gold = {cid: case['values'] for cid, case in truth.items()}
    assert queries.score(truth, gold)['query_accuracy']['rate'] == 1


@pytest.mark.parametrize('mutation', [
    'missing-parent', 'wrong-parent', 'changed-parent-bytes', 'wrong-selector', 'foreign-child',
    'undeclared-frame', 'missing-navigation', 'sibling-frame',
])
def test_frame_sources_reject_detached_or_mismatched_documents(tmp_path, mutation):
    source, value, receipt = frame_navigation_catalog(tmp_path)
    page = value['pages'][0]
    if mutation == 'missing-parent':
        del receipt['frame_source']
    elif mutation == 'wrong-parent':
        receipt['initial_document']['parent_frame_id'] = 'unrelated-frame'
    elif mutation == 'changed-parent-bytes':
        receipt['frame_source']['parent']['outer_html'] = '<html>No frame here</html>'
    elif mutation == 'wrong-selector':
        receipt['frame_source']['selector'] = '#other'
    elif mutation == 'foreign-child':
        receipt['initial_document']['url'] = 'https://unrelated.example/child'
    elif mutation == 'sibling-frame':
        receipt['frame_source']['selector'] = '#other'
        receipt['capture_policy']['frame_selector'] = '#other'
        page['live_observation']['frame_selector'] = '#other'
    elif mutation == 'undeclared-frame':
        del page['live_observation']['frame_selector']
    else:
        del page['source']['navigation_capture']
    pipeline.save_json(tmp_path / 'navigation.json', receipt)
    if 'navigation_capture' in page['source']:
        page['source']['navigation_capture']['sha256'] = pipeline.digest(
            (tmp_path / 'navigation.json').read_bytes())
    pipeline.save_json(source, value)
    with pytest.raises(ValueError, match='navigation|Frame'):
        queries.prepare(tmp_path / 'home', source)


def test_frame_source_cannot_be_hosted_as_an_unrelated_flat_snapshot(tmp_path):
    source, value, _ = frame_navigation_catalog(tmp_path)
    value['input_mode'] = 'snapshot'
    pipeline.save_json(source, value)
    with pytest.raises(ValueError, match='Snapshot'):
        queries.prepare(tmp_path / 'home', source)


def test_live_frame_check_rejects_a_different_sibling_even_with_identical_answers(
    tmp_path, monkeypatch
):
    source, _, receipt = frame_navigation_catalog(tmp_path)
    home = tmp_path / 'home'
    queries.prepare(home, source)
    receipt['capture_policy']['frame_selector'] = '#other'
    receipt['frame_source']['selector'] = '#other'
    receipt['initial_document']['url'] = 'https://source.example/other'
    receipt['initial_document']['frame_id'] = 'other-frame'
    receipt['initial_document']['rendered_frame_id'] = 'other-frame'
    monkeypatch.setattr(queries, '_observe_live', lambda *a, **k: {'catalog': receipt})
    truth = pipeline.read_json(home / 'dataset/dataset/ground-truth.json')
    with pytest.raises(ValueError, match='frame selection'):
        queries.qualify_live(home, list(truth))


def collection_navigation_catalog(tmp_path):
    from lxml import html

    source, value, receipt = navigation_catalog(tmp_path)
    page = value['pages'][0]
    old = page['queries'][0]
    page['regions'][0]['selector'] = "//section[@id='products']"
    root = html.fromstring(receipt['outer_html']).xpath('//section')[0]
    scope_hash = pipeline.digest(' '.join(queries._text([root]).split()).encode())
    page['queries'] = [{
        **old, 'query': 'Extract every product name and GBP price in the product list.',
        'schema': schema({'products': {'type': 'array', 'items': old['schema']}}),
        'answer': {'products': [old['answer']]},
        'evidence': {
            'leaves': [{**p, 'pointer': '/products/0'+p['pointer']}
                       for p in old['evidence']['leaves']],
            'record_regions': {'/products/0': {'target_index': 0, 'selector': './article[1]'}},
            'scope_checks': [{'target_index': 0, 'selector': '.', 'text_sha256': scope_hash}],
            'negative_answers': [{'products': []}],
        },
    }]
    pipeline.save_json(source, value)
    return source, value, receipt


def test_complete_collection_rejects_a_new_record_even_when_all_old_facts_remain(tmp_path):
    source, value, _ = collection_navigation_catalog(tmp_path)
    rendered = (tmp_path / 'rendered.html').read_text(encoding="utf-8")
    rendered = rendered.replace('</section>', '<article><h2>New item</h2>'
                                '<p class="price">£10</p></article></section>')
    (tmp_path / 'rendered.html').write_text(rendered, encoding="utf-8")
    page = value['pages'][0]
    del page['source']['navigation_capture']
    page['source']['rendered_sha256'] = pipeline.digest(rendered.encode())
    pipeline.save_json(source, value)
    with pytest.raises(ValueError, match='scope'):
        queries.prepare(tmp_path / 'home', source)


@pytest.mark.parametrize('change', ['markup', 'outside-region'])
@pytest.mark.parametrize('unit', ['query', 'page'])
def test_collection_scope_accepts_same_text_and_unrelated_page_changes(tmp_path, change, unit):
    source, value, receipt = collection_navigation_catalog(tmp_path)
    rendered = receipt['outer_html']
    if change == 'markup':
        rendered = rendered.replace('Desk Lamp', '<strong>Desk</strong> Lamp')
    else:
        rendered = rendered.replace('</html>', '<footer>New unrelated footer</footer></html>')
    (tmp_path / 'rendered.html').write_text(rendered, encoding="utf-8")
    page = value['pages'][0]
    del page['source']['navigation_capture']
    page['source']['rendered_sha256'] = pipeline.digest(rendered.encode())
    pipeline.save_json(source, value)
    home = tmp_path / 'home'
    queries.prepare(home, source, unit=unit)
    truth = pipeline.read_json(home / 'dataset/dataset/ground-truth.json')
    assert queries.score(truth, {k: v['values'] for k, v in truth.items()})[
        'query_accuracy']['rate'] == 1


def test_scope_difference_cannot_turn_static_answer_data_into_javascript_dependence(tmp_path):
    source, value, receipt = collection_navigation_catalog(tmp_path)
    page = value['pages'][0]
    raw = receipt['outer_html'].encode()
    rendered = receipt['outer_html'].replace('</section>', '<p>Updated helper text</p></section>')
    (tmp_path / 'static.html').write_bytes(raw)
    (tmp_path / 'rendered.html').write_text(rendered, encoding="utf-8")
    from lxml import html

    root = html.fromstring(rendered).xpath('//section')[0]
    page['queries'][0]['evidence']['scope_checks'][0]['text_sha256'] = pipeline.digest(
        ' '.join(queries._text([root]).split()).encode())
    del page['source']['navigation_capture']
    page['source']['sha256'] = pipeline.digest(raw)
    page['source']['rendered_sha256'] = pipeline.digest(rendered.encode())
    pipeline.save_json(source, value)
    with pytest.raises(ValueError, match='absent before JavaScript'):
        queries.prepare(tmp_path / 'home', source)


def test_live_collection_growth_rejects_the_old_reference_before_fallback(tmp_path, monkeypatch):
    from datetime import UTC, datetime

    source, value, receipt = collection_navigation_catalog(tmp_path)
    value['live_reference_policy'] = {'maximum_observation_age_seconds': 60}
    receipt['checked_at'] = datetime.now(UTC).isoformat()
    value['pages'][0]['source']['observed_at'] = receipt['checked_at']
    pipeline.save_json(tmp_path / 'navigation.json', receipt)
    value['pages'][0]['source']['navigation_capture']['sha256'] = pipeline.digest(
        (tmp_path / 'navigation.json').read_bytes())
    pipeline.save_json(source, value)
    home = tmp_path / 'home'
    queries.prepare(home, source)
    receipt['outer_html'] = receipt['outer_html'].replace(
        '</section>', '<article><h2>New item</h2><p class="price">£10</p></article></section>')
    receipt['initial_document']['rendered_sha256'] = pipeline.digest(
        receipt['outer_html'].encode())
    monkeypatch.setattr(queries, '_observe_live', lambda *a, **k: {'catalog': receipt})
    truth = pipeline.read_json(home / 'dataset/dataset/ground-truth.json')
    with pytest.raises(ValueError, match='Live reference no longer supported'):
        queries.qualify_live(home, list(truth))


@pytest.mark.parametrize('check', [
    {}, {'target_index': True, 'selector': '.', 'text_sha256': 'a'*64},
    {'target_index': 0, 'selector': '.', 'text_sha256': 'bad'},
    {'target_index': 0, 'selector': 'ancestor::html', 'text_sha256': 'a'*64},
])
def test_collection_scope_requires_a_valid_hash_and_primary_region(tmp_path, check):
    source, value, _ = collection_navigation_catalog(tmp_path)
    value['pages'][0]['queries'][0]['evidence']['scope_checks'] = [check]
    pipeline.save_json(source, value)
    with pytest.raises(ValueError, match='scope|region'):
        queries.prepare(tmp_path / 'home', source)


@pytest.mark.parametrize('changed', [False, True])
def test_collection_scope_can_cover_a_growing_primary_target_population(tmp_path, changed):
    source, value, receipt = collection_navigation_catalog(tmp_path)
    page = value['pages'][0]
    page['regions'][0]['selector'] += '/article'
    evidence = page['queries'][0]['evidence']
    evidence['record_regions']['/products/0']['selector'] = '.'
    del evidence['scope_checks'][0]['target_index']
    rendered = receipt['outer_html']
    if changed:
        rendered = rendered.replace('</section>', '<article><h2>New item</h2>'
                                    '<p class="price">£10</p></article></section>')
    (tmp_path / 'rendered.html').write_text(rendered, encoding="utf-8")
    del page['source']['navigation_capture']
    page['source']['rendered_sha256'] = pipeline.digest(rendered.encode())
    pipeline.save_json(source, value)
    if changed:
        with pytest.raises(ValueError, match='scope'):
            queries.prepare(tmp_path / 'home', source)
    else:
        queries.prepare(tmp_path / 'home', source)


@pytest.mark.parametrize('unit', ['query', 'page'])
def test_source_locale_is_replayed_privately_for_both_units(tmp_path, monkeypatch, unit):
    source, value, receipt = navigation_catalog(tmp_path)
    page = value['pages'][0]
    page['live_observation']['locale'] = 'en-US'
    receipt['capture_policy']['locale'] = 'en-US'
    pipeline.save_json(tmp_path / 'navigation.json', receipt)
    page['source']['navigation_capture']['sha256'] = pipeline.digest(
        (tmp_path / 'navigation.json').read_bytes())
    pipeline.save_json(source, value)
    home = tmp_path / 'home'
    queries.prepare(home, source, unit=unit)
    compiled = query_contract.compile_cases(value, unit=unit)
    assert set(compiled[0]['input']) == {'url', 'query', 'schema'}

    def observe(cases, **kwargs):
        assert cases[0]['source_verification']['browser_observation']['locale'] == 'en-US'
        return {'catalog': receipt}

    monkeypatch.setattr(queries, '_observe_live', observe)
    truth = pipeline.read_json(home / 'dataset/dataset/ground-truth.json')
    queries.qualify_live(home, list(truth))
    receipt['capture_policy']['locale'] = 'de-DE'
    with pytest.raises(ValueError, match='locale differs'):
        queries.qualify_live(home, list(truth))


def test_single_record_scope_rejects_changed_context_with_an_unchanged_old_price(tmp_path):
    from lxml import html

    source, value, receipt = navigation_catalog(tmp_path)
    page = value['pages'][0]
    root = html.fromstring(receipt['outer_html']).xpath('//article')[0]
    check = {'target_index': 0, 'selector': '.', 'text_sha256': pipeline.digest(
        ' '.join(queries._text([root]).split()).encode())}
    rendered = receipt['outer_html'].replace('£29.50', 'Previously £29.50; now £40.00')
    (tmp_path / 'rendered.html').write_text(rendered, encoding="utf-8")
    del page['source']['navigation_capture']
    page['source']['rendered_sha256'] = pipeline.digest(rendered.encode())
    # Value presence alone still accepts the previous price in the changed sentence.
    queries.qualify_page(page, tmp_path)
    page['queries'][0]['evidence']['scope_checks'] = [check]
    pipeline.save_json(source, value)
    with pytest.raises(ValueError, match='scope'):
        queries.prepare(tmp_path / 'home', source)


def media_source_catalog(tmp_path):
    source = catalog(tmp_path)
    value = pipeline.read_json(source)
    page = value['pages'][0]
    raw = ('<html><body><video>Video fallback text'
           '<source src="one.mp4" type="video/mp4">'
           '<source src="one.webm" type="video/webm"></video></body></html>')
    (tmp_path / 'media.html').write_text(raw, encoding="utf-8")
    page.update(id='media', content_kind='media_sources',
                required_characteristics=['media_sources'],
                source={'input': 'media.html', 'sha256': pipeline.digest(raw.encode()),
                        'annotation_status': 'verified', 'observed_at': '2026-01-01T00:00:00Z',
                        'method': 'Synthetic media source fixture'},
                regions=[{'id': 'media', 'selector': '//video', 'primary': True,
                          'characteristics': ['media_sources']}])
    from lxml import html

    root = html.fromstring(raw).xpath('//video')[0]
    projection = './/source/@src | .//source/@type'
    digest = pipeline.digest(' '.join(queries._text(root.xpath(projection)).split()).encode())
    page['queries'] = [{
        'id': 'sources', 'query': 'Extract every video source src/type pair in document order.',
        'schema': schema({'sources': {'type': 'array', 'items': schema({
            'src': {'type': 'string'}, 'media_type': {'type': 'string'}})}}),
        'answer': {'sources': [{'src': 'one.mp4', 'media_type': 'video/mp4'},
                               {'src': 'one.webm', 'media_type': 'video/webm'}]},
        'selection': {'region_id': 'media', 'rationale': 'Complete media-source declarations'},
        'evidence': {
            'leaves': [{'pointer': f'/sources/{i}/{key}', 'selector': './@'+attr,
                        'raw_value': val} for i, pair in enumerate([
                            ('one.mp4', 'video/mp4'), ('one.webm', 'video/webm')])
                       for key, attr, val in [('src', 'src', pair[0]),
                                               ('media_type', 'type', pair[1])]],
            'record_regions': {f'/sources/{i}': {'target_index': 0,
                               'selector': f'(.//source)[{i+1}]'} for i in range(2)},
            'scope_checks': [{'selector': projection, 'text_sha256': digest},
                             {'selector': './/source', 'count': 2}],
            'negative_answers': [{'sources': []}],
        },
    }]
    value['pages'] = [page]
    pipeline.save_json(source, value)
    return source, value, raw


@pytest.mark.parametrize('unit', ['query', 'page'])
def test_attribute_collection_checks_count_even_when_added_node_has_no_text_or_attributes(
    tmp_path, unit
):
    source, value, raw = media_source_catalog(tmp_path)
    queries.prepare(tmp_path / 'original', source, unit=unit)
    changed = raw.replace('</video>', '<source></video>')
    (tmp_path / 'media.html').write_text(changed, encoding="utf-8")
    page = value['pages'][0]
    page['source']['sha256'] = pipeline.digest(changed.encode())
    counts = page['queries'][0]['evidence']['scope_checks'].pop()
    queries.qualify_page(page, tmp_path)  # Attribute values and their text hash remain unchanged.
    page['queries'][0]['evidence']['scope_checks'].append(counts)
    pipeline.save_json(source, value)
    with pytest.raises(ValueError, match='node count'):
        queries.prepare(tmp_path / 'changed', source, unit=unit)


@pytest.mark.parametrize('count', [True, -1, '2', None])
def test_scope_node_count_rejects_invalid_declarations(tmp_path, count):
    source, value, _ = media_source_catalog(tmp_path)
    value['pages'][0]['queries'][0]['evidence']['scope_checks'][-1]['count'] = count
    pipeline.save_json(source, value)
    with pytest.raises(ValueError, match='scope'):
        queries.prepare(tmp_path / 'home', source)


@pytest.mark.parametrize('unit', ['query', 'page'])
@pytest.mark.parametrize('new_price,changes_answer', [('10', True), ('40', False)])
def test_filtered_collection_scope_covers_future_matches_not_only_existing_record(
    tmp_path, unit, new_price, changes_answer
):
    source, value, receipt = collection_navigation_catalog(tmp_path)
    page = value['pages'][0]
    query = page['queries'][0]
    query['query'] = 'Extract all products priced below GBP30 in source order.'
    query['evidence']['scope_checks'][0]['selector'] = './article[1]'
    changed = receipt['outer_html'].replace(
        '</section>', '<article><h2>New item</h2><p class="price">£'+new_price+
        '</p></article></section>')
    (tmp_path / 'rendered.html').write_text(changed, encoding="utf-8")
    del page['source']['navigation_capture']
    page['source']['rendered_sha256'] = pipeline.digest(changed.encode())
    queries.qualify_page(page, tmp_path)  # Hashing just the old matching row misses new matches.
    query['evidence']['scope_checks'][0]['selector'] = (
        './/article[number(translate(normalize-space(p[@class="price"]), "£", "")) < 30]'
    )
    pipeline.save_json(source, value)
    if changes_answer:
        with pytest.raises(ValueError, match='scope'):
            queries.prepare(tmp_path / 'home', source, unit=unit)
    else:
        queries.prepare(tmp_path / 'home', source, unit=unit)


@pytest.mark.parametrize('unit', ['query', 'page'])
@pytest.mark.parametrize('population', [3, 9])
def test_source_population_rejects_incomplete_gold_even_with_complete_scope_hash(
    tmp_path, unit, population
):
    from lxml import html

    source, value, raw = media_source_catalog(tmp_path)
    extra = ''.join(f'<source src="extra-{i}.ogv" type="video/ogg">'
                    for i in range(population - 2))
    raw = raw.replace('</video>', extra + '</video>')
    (tmp_path / 'media.html').write_text(raw, encoding='utf-8')
    page = value['pages'][0]
    page['source']['sha256'] = pipeline.digest(raw.encode())
    query = page['queries'][0]
    root = html.fromstring(raw).xpath('//video')[0]
    check = query['evidence']['scope_checks'][0]
    check['text_sha256'] = pipeline.digest(
        ' '.join(queries._text(root.xpath(check['selector'])).split()).encode())
    query['evidence']['scope_checks'] = [check]
    # A complete source hash and all old facts still permit an incomplete reference.
    queries.qualify_page(page, tmp_path)
    query['evidence']['scope_checks'].append(
        {'selector': './/source', 'array_pointer': '/sources'})
    pipeline.save_json(source, value)
    with pytest.raises(ValueError, match='array length'):
        queries.prepare(tmp_path / 'incomplete', source, unit=unit)
    for i in range(population - 2):
        index = i + 2
        pair = {'src': f'extra-{i}.ogv', 'media_type': 'video/ogg'}
        query['answer']['sources'].append(pair)
        query['evidence']['record_regions'][f'/sources/{index}'] = {
            'target_index': 0, 'selector': f'(.//source)[{index+1}]'}
        for key, attr in [('src', 'src'), ('media_type', 'type')]:
            query['evidence']['leaves'].append({
                'pointer': f'/sources/{index}/{key}', 'selector': './@'+attr,
                'raw_value': pair[key]})
    pipeline.save_json(source, value)
    queries.prepare(tmp_path / 'complete', source, unit=unit)


@pytest.mark.parametrize('pointer', [None, True, '/missing', '/sources/0', '/sources/0/src'])
def test_source_population_pointer_must_identify_an_answer_array(tmp_path, pointer):
    source, value, _ = media_source_catalog(tmp_path)
    value['pages'][0]['queries'][0]['evidence']['scope_checks'].append(
        {'selector': './/source', 'array_pointer': pointer})
    pipeline.save_json(source, value)
    with pytest.raises(ValueError, match='scope'):
        queries.prepare(tmp_path / 'invalid', source)


@pytest.mark.parametrize('key', ['formats/~', ''])
def test_source_population_pointer_uses_json_pointer_escaping(tmp_path, key):
    source, value, _ = media_source_catalog(tmp_path)
    query = value['pages'][0]['queries'][0]
    escaped = key.replace('~', '~0').replace('/', '~1')
    query['answer'] = {key: query['answer']['sources']}
    query['schema'] = schema({key: query['schema']['properties']['sources']})
    query['query'] = f'Extract all source pairs under the JSON property {key!r}.'
    evidence = query['evidence']
    evidence['negative_answers'] = [{key: []}]
    for leaf in evidence['leaves']:
        leaf['pointer'] = leaf['pointer'].replace('/sources', '/'+escaped, 1)
    evidence['record_regions'] = {
        pointer.replace('/sources', '/'+escaped, 1): binding
        for pointer, binding in evidence['record_regions'].items()}
    evidence['scope_checks'].append({'selector': './/source', 'array_pointer': '/'+escaped})
    pipeline.save_json(source, value)
    queries.prepare(tmp_path / 'escaped', source)


@pytest.mark.parametrize('unit', ['query', 'page'])
@pytest.mark.parametrize('group', [
    'complete-primitive-array', 'numeric-field-association', 'literal-field-text',
    'literal-percentage-wording'])
def test_registered_answer_controls_use_the_public_query_scorer(unit, group):
    from pathlib import Path

    registry = Path(__file__).resolve().parents[2] / (
        'src/harness/benchmarks/scoring-regressions.json')
    controls = json.loads(registry.read_text(encoding='utf-8'))['web_extract'][group]
    assert {c['expected'] for c in controls} == {True, False}
    for control in controls:
        query = control['query']
        truth = {'case': {'task': {'unit': unit, 'page_id': 'collection', 'queries': [query]}}}
        prediction = control['prediction']
        assert query_contract.validate_query(query, prediction)['schema_valid'], control['id']
        if unit == 'page':
            prediction = {query['id']: prediction}
        result = queries.score(truth, {'case': prediction})
        assert bool(result['query_accuracy']['accepted']) == control['expected'], control['id']


@pytest.mark.parametrize('unit', ['query', 'page'])
@pytest.mark.parametrize('mutation', ['neutral_attributes', 'swap_labels'])
def test_registered_column_context_controls_use_live_qualification(tmp_path, monkeypatch, unit,
                                                                 mutation):
    from pathlib import Path
    from types import SimpleNamespace

    registry = Path(__file__).resolve().parents[2] / (
        'src/harness/benchmarks/scoring-regressions.json')
    controls = json.loads(registry.read_text(encoding='utf-8'))['web_extract']
    control = next(c for c in controls['column-header-context'] if c['mutation'] == mutation)
    source = catalog(tmp_path)
    value = pipeline.read_json(source)
    page = value['pages'][1]
    value.update(input_mode='live', pages=[page])
    page['live_observation'] = {'selector': '#products table', 'minimum': 1}
    page['regions'][0]['selector'] = "//section[@id='products']"
    rendered = ('<html><section id="products"><table><thead><tr>'
                '<th>Rating</th><th>Software Proficiency</th></tr></thead><tbody>'
                '<tr><td>4</td><td>3</td></tr></tbody></table></section></html>')
    (tmp_path / 'rendered.html').write_text(rendered, encoding='utf-8')
    page['source']['rendered_sha256'] = pipeline.digest(rendered.encode())
    query = copy.deepcopy(controls['numeric-field-association'][0]['query'])
    query.update(query='Extract the Rating and Software Proficiency values from the data row.',
                 selection={'region_id': page['regions'][0]['id'],
                            'rationale': 'The table headers identify the two numeric field roles.'},
                 evidence={'leaves': [
                     {'pointer': '/rating', 'selector': './/tbody/tr/td[1]', 'raw_value': '4'},
                     {'pointer': '/software_proficiency_percent',
                      'selector': './/tbody/tr/td[2]', 'raw_value': '3'}],
                     'scope_checks': [{'selector': './/thead', 'text_sha256': pipeline.digest(
                         b'Rating Software Proficiency')}],
                     'negative_answers': [{'rating': 3, 'software_proficiency_percent': 4}]})
    page['queries'] = [query]
    pipeline.save_json(source, value)
    home = tmp_path / 'home'
    queries.prepare(home, source, unit=unit)
    current = (rendered.replace('<thead>', '<thead class="new-wrapper">')
               if mutation == 'neutral_attributes' else rendered.replace(
                   '<th>Rating</th><th>Software Proficiency</th>',
                   '<th>Software Proficiency</th><th>Rating</th>'))
    monkeypatch.setattr(queries, '_observe_live', lambda *a, **kw: {
        page['id']: {'status': 'success', 'independent': True, 'url': page['url'],
                     'completion': {'satisfied': True}, 'outer_html': current}})
    monkeypatch.setattr('harness.http_client.request', lambda url, **kw: SimpleNamespace(
        status=200, body=(tmp_path / 'static.html').read_bytes(), url=url,
        headers={'content-type': 'text/html; charset=utf-8'}))
    case_ids = list(pipeline.read_json(home / 'dataset/dataset/ground-truth.json'))
    if control['expected']:
        assert len(queries.qualify_live(home, case_ids)) == len(case_ids)
    else:
        with pytest.raises(ValueError, match='Live reference no longer supported'):
            queries.qualify_live(home, case_ids)


def body_fragment_catalog(tmp_path, form):
    source = catalog(tmp_path)
    value = pipeline.read_json(source)
    value['pages'] = value['pages'][:1]
    page = value['pages'][0]
    body = ('<body><aside>Outside the article</aside><main id="story">'
            '<h1>Harbor Research</h1><p id="org">Harbor Lab</p><p id="trials">40</p>'
            '<section id="contact">No contact is supplied.</section></main></body>')
    raw = '<html><head><title>Article</title></head>' + body + '</html>'
    (tmp_path / 'article.html').write_text(raw, encoding='utf-8')
    rendered = body if form == 'body' else raw
    (tmp_path / 'body-rendered.html').write_text(rendered, encoding='utf-8')
    page['source'].update(sha256=pipeline.digest(raw.encode()),
                          rendered_input='body-rendered.html',
                          rendered_sha256=pipeline.digest(rendered.encode()))
    page['regions'][0]['selector'] = '/html/body/main'
    pipeline.save_json(source, value)
    return source, value


@pytest.mark.parametrize('unit', ['query', 'page'])
@pytest.mark.parametrize('form', ['document', 'body'])
def test_rendered_body_fragment_has_the_same_document_paths_as_a_browser(tmp_path, unit, form):
    source, _ = body_fragment_catalog(tmp_path, form)
    queries.prepare(tmp_path / 'home', source, unit=unit)


def test_fragment_only_path_cannot_hide_static_answer_data_from_javascript_check(tmp_path):
    source, value = body_fragment_catalog(tmp_path, 'body')
    page = value['pages'][0]
    page['regions'][0]['selector'] = '/html/div/main'
    page['required_characteristics'] = ['javascript', 'article_body']
    page['regions'][0]['characteristics'] = ['javascript', 'article_body']
    pipeline.save_json(source, value)
    with pytest.raises(ValueError, match='primary|before JavaScript'):
        queries.qualify_page(page, tmp_path)


def test_registered_document_root_controls_use_source_qualification(tmp_path):
    from pathlib import Path

    registry = Path(__file__).resolve().parents[2] / (
        'src/harness/benchmarks/scoring-regressions.json')
    controls = json.loads(registry.read_text(encoding='utf-8'))['web_extract'][
        'document-root-source']
    assert {c['expected'] for c in controls} == {True, False}
    _, value = body_fragment_catalog(tmp_path, 'body')
    for control in controls:
        page = copy.deepcopy(value['pages'][0])
        page['regions'][0]['selector'] = control['region_selector']
        if control['expected']:
            queries.qualify_page(page, tmp_path)
        else:
            with pytest.raises(ValueError, match='primary'):
                queries.qualify_page(page, tmp_path)


@pytest.mark.parametrize('unit', ['query', 'page'])
def test_dynamic_body_fragment_roundtrip_keeps_schema_and_population_checks(tmp_path, unit):
    from lxml import html

    source, value, receipt = collection_navigation_catalog(tmp_path)
    page = value['pages'][0]
    tree = html.document_fromstring(receipt['outer_html'])
    rendered = html.tostring(tree.xpath('//body')[0], encoding='utf-8')
    (tmp_path / 'rendered.html').write_bytes(rendered)
    page['source'].pop('navigation_capture')
    page['source']['rendered_sha256'] = pipeline.digest(rendered)
    page['regions'][0]['selector'] = '/html/body/section'
    page['queries'][0]['evidence']['scope_checks'].append(
        {'selector': './article', 'array_pointer': '/products'})
    pipeline.save_json(source, value)
    home = tmp_path / 'body'
    queries.prepare(home, source, unit=unit)
    truth = pipeline.read_json(home / 'dataset/dataset/ground-truth.json')
    gold = {cid: case['values'] for cid, case in truth.items()}
    assert queries.score(truth, gold)['query_accuracy']['rate'] == 1
    incomplete = copy.deepcopy(value)
    query = incomplete['pages'][0]['queries'][0]
    query['answer']['products'] = []
    query['evidence']['leaves'] = []
    query['evidence']['record_regions'] = {}
    pipeline.save_json(source, incomplete)
    with pytest.raises(ValueError, match='array length'):
        queries.prepare(tmp_path / 'incomplete', source, unit=unit)


@pytest.mark.parametrize('unit', ['query', 'page'])
def test_attribute_scope_ignores_attribute_spelling_order_without_ignoring_record_order(
    tmp_path, unit
):
    from pathlib import Path

    registry = Path(__file__).resolve().parents[2] / (
        'src/harness/benchmarks/scoring-regressions.json')
    controls = {c['mutation']: c for c in pipeline.read_json(registry)['web_extract'][
        'attribute-scope-order']}
    assert controls['attribute_order']['expected'] and not controls['record_order']['expected']
    source, value, raw = media_source_catalog(tmp_path)
    reordered = raw.replace('src="one.mp4" type="video/mp4"',
                            'type="video/mp4" src="one.mp4"').replace(
        'src="one.webm" type="video/webm"', 'type="video/webm" src="one.webm"')
    assert raw != reordered
    (tmp_path / 'media.html').write_text(reordered, encoding='utf-8')
    value['pages'][0]['source']['sha256'] = pipeline.digest(reordered.encode())
    pipeline.save_json(source, value)
    queries.prepare(tmp_path / 'reordered-attributes', source, unit=unit)
    # The same fields attached to differently ordered source records remain a change.
    first = 'type="video/mp4" src="one.mp4"'
    second = 'type="video/webm" src="one.webm"'
    swapped = reordered.replace(first, 'temporary-fields').replace(second, first).replace(
        'temporary-fields', second)
    (tmp_path / 'media.html').write_text(swapped, encoding='utf-8')
    value['pages'][0]['source']['sha256'] = pipeline.digest(swapped.encode())
    pipeline.save_json(source, value)
    with pytest.raises(ValueError, match='scope'):
        queries.prepare(tmp_path / 'changed-records', source, unit=unit)


@pytest.mark.parametrize("unit", ["query", "page"])
@pytest.mark.parametrize(
    "mode,live_recheck", [("snapshot", False), ("live", False), ("live", True)]
)
def test_execution_hold_blocks_preparation_before_source_access(tmp_path, monkeypatch, unit,
                                                              mode, live_recheck):
    source = catalog(tmp_path)
    data = pipeline.read_json(source)
    data["input_mode"] = mode
    data["pages"][0]["queries"][0]["execution_hold"] = "Await an independent complete input."
    pipeline.save_json(source, data)

    def unexpected(*args, **kwargs):
        pytest.fail("Held input must not access sources or providers")

    monkeypatch.setattr(queries, "qualify_page", unexpected)
    monkeypatch.setattr(queries, "_observe_live", unexpected)
    home = tmp_path / "blocked"
    with pytest.raises(ValueError, match="execution hold.*Await an independent"):
        queries.prepare(home, source, unit=unit, live_recheck=live_recheck)
    assert not home.exists()
    summary = queries.prepare(tmp_path / "draft", source, unit=unit, draft=True)
    assert summary["provider_calls"] == 0
    assert summary["execution_holds"] == [{"page_id": "article", "query_id": "research",
                                          "reason": "Await an independent complete input."}]
    assert pipeline.read_json(tmp_path / "draft/catalog.json") == data


@pytest.mark.parametrize("reason", [None, "", "  ", False, [], {}])
def test_execution_hold_cannot_be_empty_or_malformed(tmp_path, reason):
    source = catalog(tmp_path)
    data = pipeline.read_json(source)
    data["pages"][0]["queries"][0]["execution_hold"] = reason
    pipeline.save_json(source, data)
    with pytest.raises(ValueError, match="hold needs a nonempty reason"):
        queries.prepare(tmp_path / "draft", source, draft=True)


def test_execution_hold_keeps_saved_answer_scoring_unchanged(tmp_path):
    source = catalog(tmp_path)
    data = pipeline.read_json(source)
    data["pages"] = data["pages"][:1]
    pipeline.save_json(source, data)
    queries.prepare(tmp_path / "old", source)
    truth = pipeline.read_json(tmp_path / "old/dataset/dataset/ground-truth.json")
    predictions = {cid: row["values"] for cid, row in truth.items()}
    before = queries.score(truth, predictions)
    for row in truth.values():
        for query in row["task"]["queries"]:
            query["execution_hold"] = "Historical evidence remains readable."
    assert queries.score(truth, predictions) == before


@pytest.mark.parametrize("unit", ["query", "page"])
def test_unselected_execution_hold_does_not_block_other_pages(tmp_path, unit):
    source = catalog(tmp_path)
    data = pipeline.read_json(source)
    data["input_mode"] = "live"
    data["pages"][1]["queries"][0]["execution_hold"] = "Incomplete independent source."
    pipeline.save_json(source, data)
    home = tmp_path / "selected"
    queries.prepare(home, source, unit=unit, live_recheck=True, page_ids=["article"])
    truth = pipeline.read_json(home / "dataset/dataset/ground-truth.json")
    assert {row["task"]["page_id"] for row in truth.values()} == {"article"}


@pytest.mark.parametrize("mutation", [None, "old-retained", "wrong-previous-id",
                                     "unbound-original", "wrong-original-hash", "unsafe-original"])
def test_source_bound_task_replacement_keeps_historical_identity(tmp_path, mutation):
    from harness.record_io import json_dumps

    source = catalog(tmp_path)
    original = pipeline.read_json(source)
    revised = copy.deepcopy(original)
    old = copy.deepcopy(revised["pages"][0]["queries"][0])
    new = revised["pages"][0]["queries"][0]
    new["id"] = "study-details"
    new["query"] = "Extract the organization and trial count from the named study."
    if mutation == "old-retained":
        revised["pages"][0]["queries"].append(old)
    def encode(value):
        return json_dumps(value, ensure_ascii=False).encode()
    old_raw, new_raw = encode(original), encode(revised)
    receipt = {
        "root_cause": "Replace a changing task with independently grounded content.",
        "catalog_path": "new.json", "before_catalog_path": "old.json",
        "before_catalog_sha256": pipeline.digest(old_raw),
        "after_catalog_sha256": pipeline.digest(new_raw),
        "base_catalog_canonical_sha256": pipeline.digest(json_dumps(
            original, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()),
        "regression_ids": ["literal-copy-preserves-qualifier-and-case",
                           "literal-copy-rejects-omitted-unit"],
        "changes": [{"page_id": "article", "query_id": "study-details",
                     "previous_query_id": "research", "before": old,
                     "after": copy.deepcopy(new), "new_url": revised["pages"][0]["url"],
                     "root_cause": "Independently scoped replacement task.",
                     "source_authority": {"url": revised["pages"][0]["url"],
                                          "source": {"sha256": pipeline.digest(
                                              (tmp_path / "article.html").read_bytes())},
                                          "leaf_evidence": old["evidence"]["leaves"]}}],
    }
    if mutation == "wrong-previous-id":
        receipt["changes"][0]["previous_query_id"] = "another-task"
    elif mutation == "unbound-original":
        del receipt["before_catalog_path"]
    elif mutation == "wrong-original-hash":
        receipt["before_catalog_sha256"] = "0" * 64
    elif mutation == "unsafe-original":
        receipt["before_catalog_path"] = "../old.json"
    receipt_raw = encode(receipt)
    registry = {"datasets": {"old": {"path": "old.json", "sha256": pipeline.digest(old_raw)},
                             "new": {"path": "new.json", "sha256": pipeline.digest(new_raw)}},
                "revisions": [{"path": "replacement.json",
                               "sha256": pipeline.digest(receipt_raw)}]}
    files = {"definitions/registry.json": encode(registry), "definitions/old.json": old_raw,
             "definitions/new.json": new_raw, "definitions/replacement.json": receipt_raw}
    if mutation:
        with pytest.raises(ValueError):
            queries.validate_distribution("web-extract-queries", files)
        return
    queries.validate_distribution("web-extract-queries", files)
    previous = query_contract.compile_cases(original)
    current = query_contract.compile_cases(revised)
    assert {r["id"] for r in previous} - {r["id"] for r in current}
    assert {r["id"] for r in current} - {r["id"] for r in previous}
    assert files["definitions/old.json"] == old_raw


@pytest.mark.parametrize("unit", ["query", "page"])
@pytest.mark.parametrize("control", pipeline.read_json(
    Path(__file__).resolve().parents[2] / "src/harness/benchmarks/scoring-regressions.json"
)["web_extract"]["named-result-record"], ids=lambda c: c["id"])
def test_named_entry_controls_use_public_scorer(unit, control):
    query = control["query"]
    truth = {"case": {"task": {"unit": unit, "page_id": "synthetic-search",
                               "queries": [query]}}}
    prediction = control["prediction"]
    if unit == "page":
        prediction = {query["id"]: prediction}
    result = queries.score(truth, {"case": prediction})
    assert bool(result["query_accuracy"]["accepted"]) is control["expected"]
