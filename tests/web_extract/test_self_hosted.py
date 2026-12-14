"""Hosted open-source extractors obey the same frozen-input and field contracts."""

import copy
import json
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import pytest

from harness.web_extract.pipeline import SCHEMA, normalize, provider_call, validate_native_options
from harness.web_extract.self_hosted import validate_input

RUNTIME = {
    "engine": "crawl4ai",
    "version": "synthetic-1",
    "model": "test-model",
    "model_base": "https://model.example",
    "implementation_sha256": "a" * 64,
    "environment_sha256": "b" * 64,
}
OPTIONS = {"endpoint": "https://extract.example", "runtime_identity": RUNTIME}


@pytest.fixture(autouse=True)
def synthetic_playwright_browser(tmp_path, monkeypatch):
    from harness.web_extract import self_hosted

    browser = tmp_path / "chrome-headless-shell"
    browser.write_bytes(b"synthetic Playwright browser")
    monkeypatch.setattr(self_hosted, "playwright_browser_executable", lambda: browser)
    return browser


@pytest.mark.parametrize("method,expected", [("crawl4ai-json", "service_capacity"),
                                             ("firecrawl-oss-json", "service_capacity"),
                                             ("webextract-jev-json", "service_capacity"),
                                             ("firecrawl-json", None)])
def test_service_admission_rejection_stops_only_its_self_hosted_lane(method, expected):
    from harness.web_extract.pipeline import access_blocker

    assert access_blocker({"method": method, "http_status": 429, "response": {
        "detail": "Extraction worker capacity reached"}}) == expected


def test_browser_hash_is_prepared_once_reused_in_children_and_rechecked_on_change(
        tmp_path, monkeypatch):
    import hashlib

    from harness.web_extract import self_hosted

    installed = tmp_path / "installed"
    installed.mkdir()
    (installed / "sdk.py").write_text("VALUE = 1\n", encoding="utf-8")
    browser = tmp_path / "browser"
    browser.write_bytes(b"native browser v1")
    monkeypatch.setenv("CHROME_PATH", str(browser))
    monkeypatch.setenv("EXTRACTION_MODEL", "synthetic")
    monkeypatch.setenv("EXTRACTION_MODEL_BASE", "https://model.example")
    monkeypatch.setattr(self_hosted.sysconfig, "get_paths",
                        lambda: {"purelib": str(installed), "platlib": str(installed)})
    monkeypatch.setattr(self_hosted.importlib.metadata, "version", lambda _: "synthetic")
    browser_reads = []
    original = hashlib.file_digest

    def digest(stream, *args, **kwargs):
        if Path(stream.name) == browser:
            browser_reads.append(stream.name)
        return original(stream, *args, **kwargs)

    from pathlib import Path

    with patch.object(hashlib, "file_digest", side_effect=digest), patch.object(
            self_hosted.subprocess, "check_output", return_value="Browser 1"):
        store, receipt = self_hosted.prepare_environment()
        try:
            assert len(browser_reads) == 1
            monkeypatch.setattr(self_hosted, "_ENVIRONMENT_FILE_HASHES", {})
            self_hosted.load_environment_cache(receipt)
            self_hosted.local_runtime_identity.cache_clear()
            first = self_hosted.runtime_identity("stagehand")
            self_hosted.local_runtime_identity.cache_clear()
            assert self_hosted.runtime_identity("stagehand") == first
            assert len(browser_reads) == 1
            browser.write_bytes(b"native browser v2")
            self_hosted.local_runtime_identity.cache_clear()
            assert self_hosted.runtime_identity("stagehand")["browser_sha256"] != first[
                "browser_sha256"]
            assert len(browser_reads) == 2
        finally:
            store.cleanup()
            self_hosted.local_runtime_identity.cache_clear()


@pytest.mark.parametrize(
    "url",
    [
        "https://live.example/page",
        "http://snapshots.example/page",
        "https://user:secret@snapshots.example/page",
        "https://snapshots.example.evil/page",
    ],
)
def test_only_configured_frozen_origins_are_accepted(monkeypatch, url):
    monkeypatch.setenv("SNAPSHOT_ORIGINS", "https://snapshots.example")
    with pytest.raises(ValueError, match="snapshot origin"):
        validate_input({"url": url, "schema": SCHEMA, "engine": "crawl4ai"})


def test_changed_runtime_cannot_silently_resume(monkeypatch):
    monkeypatch.setenv("SNAPSHOT_ORIGINS", "https://snapshots.example")
    value = {
        "url": "https://snapshots.example/page",
        "schema": SCHEMA,
        "engine": "crawl4ai",
        "expected_runtime": RUNTIME,
    }
    with patch("harness.web_extract.self_hosted.runtime_identity", return_value=RUNTIME):
        assert validate_input(value) == value
    with patch(
        "harness.web_extract.self_hosted.runtime_identity",
        return_value={**RUNTIME, "version": "changed"},
    ):
        with pytest.raises(ValueError, match="frozen extraction configuration"):
            validate_input(value)


@pytest.mark.parametrize(
    "method",
    [
        "crawl4ai-json",
        "scrapegraph-oss-json",
        "stagehand-local-json",
        "firecrawl-oss-json",
        "webextract-jev-json",
    ],
)
def test_open_source_projections_keep_missing_and_multiple_field_values(method):
    schema = {
        "type": "object",
        "properties": {"name": {"type": "array"}, "phone": {"type": "array"}},
    }
    data = {"name": ["First", "Second"], "phone": []}
    assert normalize(method, {"success": True, "data": data}, schema=schema) == data
    assert normalize(method, {"success": False, "data": data}, schema=schema) is None
    assert normalize(method, {"success": True, "data": []}, schema=schema) is None


@pytest.mark.parametrize("flag", [None, 0, 1, "true"])
def test_self_hosted_data_requires_an_explicit_successful_worker_result(flag):
    payload = {"success": flag, "data": {"sku": "unaccepted"}}
    assert normalize("crawl4ai-json", payload) is None
    payload.pop("success")
    assert normalize("crawl4ai-json", payload) is None


def test_native_request_uses_snapshot_and_shared_schema_without_ground_truth(monkeypatch):
    monkeypatch.setenv("EXTRACTION_API_KEY", "synthetic-secret")
    from types import SimpleNamespace

    response = SimpleNamespace(
        status=200, headers={}, text=lambda: '{"success":true,"data":{"price":"12.99"}}'
    )
    with patch("harness.web_extract.pipeline.request", return_value=response) as request:
        result = provider_call(
            "crawl4ai-json",
            "<h1>Product</h1>",
            "https://original.example/item",
            "https://snapshots.example/hash/case",
            native_options=OPTIONS,
            schema=SCHEMA,
            prompt="Copy the main record.",
        )
    args = request.call_args
    assert args.args == ("https://extract.example/extract/crawl4ai",)
    body = args.kwargs["json_body"]
    assert body["url"] == "https://snapshots.example/hash/case"
    assert body["expected_runtime"] == RUNTIME
    assert "Copy the main record." in body["schema"]["properties"]["price"]["description"]
    assert "synthetic-secret" not in str(result)
    assert normalize("crawl4ai-json", result["response"])["price"] == "12.99"


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"endpoint": "https://extract.example"},
        {"endpoint": "https://extract.example", "runtime_identity": {"engine": "crawl4ai"}},
    ],
)
def test_run_requires_a_frozen_model_and_implementation(options):
    with pytest.raises(ValueError, match="runtime identity"):
        validate_native_options("crawl4ai-json", options)


@pytest.mark.parametrize("advertised", [True, False])
def test_new_self_hosted_registry_entry_selects_routing_and_projection(monkeypatch, advertised):
    from dataclasses import replace

    from harness.web_extract.pipeline import METHODS

    method = "synthetic-self-hosted"
    adapter = replace(METHODS.get("crawl4ai-json"), name=method, engine="synthetic")
    monkeypatch.setitem(METHODS._items, method, adapter)
    monkeypatch.setenv("EXTRACTION_API_KEY", "synthetic-secret")
    schema = {"type": "object", "properties": {"name": {"type": "string"}}}
    options = {
        "endpoint": "https://extract.example",
        "runtime_identity": {**RUNTIME, "engine": "synthetic", "json_keepalive": advertised},
        "keepalive": True,
    }
    response = type(
        "Response",
        (),
        {
            "status": 200,
            "headers": {},
            "text": lambda self: '\n{"success":true,"data":{"name":"Ada"}}',
        },
    )()
    with patch("harness.web_extract.pipeline.request", return_value=response) as request:
        if not advertised:
            with pytest.raises(ValueError, match="keepalive"):
                provider_call(
                    method,
                    "<h1>Ada</h1>",
                    "https://original.example/",
                    "https://snapshots.example/frozen",
                    native_options=options,
                    schema=schema,
                )
            request.assert_not_called()
            return
        result = provider_call(
            method,
            "<h1>Ada</h1>",
            "https://original.example/",
            "https://snapshots.example/frozen",
            native_options=options,
            schema=schema,
        )
    assert request.call_args.args == ("https://extract.example/extract/synthetic?keepalive=true",)
    assert normalize(method, result["response"], schema=schema) == {"name": "Ada"}


def test_post_extraction_runtime_check_detects_a_changed_local_model(monkeypatch):
    from harness.web_extract import self_hosted

    monkeypatch.setenv("SNAPSHOT_ORIGINS", "https://snapshots.example")
    monkeypatch.setenv("EXTRACTION_MODEL", "before")
    monkeypatch.setenv("EXTRACTION_MODEL_BASE", "https://model.example")
    monkeypatch.setattr(self_hosted.importlib.metadata, "version", lambda name: "synthetic")
    monkeypatch.setattr(self_hosted, "installed_environment_sha256", lambda: "a" * 64)
    self_hosted.local_runtime_identity.cache_clear()

    async def changed(value):
        monkeypatch.setenv("EXTRACTION_MODEL", "after")
        return {"name": "Ada"}, {}

    try:
        expected = self_hosted.runtime_identity("crawl4ai")
        with patch.object(self_hosted, "crawl", side_effect=changed):
            result = self_hosted.worker(
                {
                    "url": "https://snapshots.example/frozen",
                    "schema": SCHEMA,
                    "engine": "crawl4ai",
                    "expected_runtime": expected,
                }
            )
        assert result["success"] is False
        assert result["error"] == "Runtime changed during extraction"
        assert result["runtime"]["model"] == "after"
    finally:
        self_hosted.local_runtime_identity.cache_clear()


def test_runtime_revalidation_reuses_the_unchanged_browser_version(tmp_path, monkeypatch):
    from harness.web_extract import self_hosted

    browser = tmp_path / "browser"
    browser.write_bytes(b"synthetic browser v1")
    monkeypatch.setenv("EXTRACTION_MODEL", "synthetic")
    monkeypatch.setenv("EXTRACTION_MODEL_BASE", "https://model.example")
    monkeypatch.setenv("CHROME_PATH", str(browser))
    monkeypatch.setattr(self_hosted.importlib.metadata, "version", lambda name: "synthetic")
    monkeypatch.setattr(self_hosted, "installed_environment_sha256", lambda: "a" * 64)
    self_hosted.local_runtime_identity.cache_clear()
    try:
        with patch.object(
            self_hosted.subprocess, "check_output", return_value="Browser 1"
        ) as probe:
            first = self_hosted.runtime_identity("stagehand")
            self_hosted.local_runtime_identity.cache_clear()
            assert self_hosted.runtime_identity("stagehand") == first
            assert probe.call_count == 1
            browser.write_bytes(b"synthetic browser v2")
            self_hosted.local_runtime_identity.cache_clear()
            self_hosted.runtime_identity("stagehand")
            assert probe.call_count == 2
    finally:
        self_hosted.local_runtime_identity.cache_clear()


def test_browser_launcher_cannot_hide_an_underlying_binary_change(tmp_path, monkeypatch):
    from harness.web_extract import self_hosted

    browser = tmp_path / "native-browser"
    browser.write_bytes(b"native browser version one")
    launcher = tmp_path / "chromium"
    launcher.write_text(f'#!/bin/sh\nexec "{browser}" "$@"\n', encoding="utf-8")
    monkeypatch.setenv("CHROME_PATH", str(launcher))
    monkeypatch.setenv("EXTRACTION_MODEL", "synthetic")
    monkeypatch.setenv("EXTRACTION_MODEL_BASE", "https://model.example")
    monkeypatch.setattr(self_hosted.importlib.metadata, "version", lambda name: "synthetic")
    monkeypatch.setattr(self_hosted, "installed_environment_sha256", lambda: "a" * 64)
    try:
        for content in (b"native browser version one", b"native browser version two"):
            browser.write_bytes(content)
            self_hosted.local_runtime_identity.cache_clear()
            with pytest.raises(ValueError, match="native browser"):
                self_hosted.runtime_identity("stagehand")
        monkeypatch.setenv("CHROME_PATH", str(browser))
        self_hosted.local_runtime_identity.cache_clear()
        with patch.object(self_hosted.subprocess, "check_output", return_value="Browser 2"):
            assert self_hosted.runtime_identity("stagehand")["browser_version"] == "Browser 2"
    finally:
        self_hosted.local_runtime_identity.cache_clear()


@pytest.mark.parametrize(
    "status,payload",
    [
        (422, {"success": False, "error": "Schema cannot be extracted"}),
        (200, {"success": False, "error": "Native worker failed"}),
        (200, {"success": True, "data": {"json": {"author": ["Ada", "Grace"], "year": []}}}),
    ],
)
def test_firecrawl_preserves_native_rejection_and_array_values(monkeypatch, status, payload):
    from types import SimpleNamespace

    from harness.web_extract.self_hosted import firecrawl_extract

    monkeypatch.setenv("FIRECRAWL_BACKEND_URL", "http://private-backend.example:3002")
    value = {
        "url": "https://snapshots.example/frozen/book",
        "schema": {
            "type": "object",
            "properties": {"author": {"type": "array"}, "year": {"type": "array"}},
        },
        "instruction": "Copy all authors.",
    }
    response = SimpleNamespace(status_code=status, json=lambda: payload)
    with patch("requests.post", return_value=response) as post:
        data, native = firecrawl_extract(value)
    assert post.call_args.args[0] == "http://private-backend.example:3002/v2/scrape"
    sent = post.call_args.kwargs["json"]
    assert sent["url"] == value["url"]
    assert sent["formats"][0]["schema"] == value["schema"]
    assert sent["formats"][0]["prompt"] == value["instruction"]
    if status == 200 and payload["success"]:
        assert data == {"author": ["Ada", "Grace"], "year": []}
        assert native == payload
    else:
        assert data is None
        assert native == {"http_status": status, "response": payload}


def test_health_and_worker_environment_identity_survives_different_entrypoints(
    tmp_path, monkeypatch
):
    import subprocess
    import sys

    from harness.web_extract import self_hosted

    installed = tmp_path / 'installed'
    installed.mkdir()
    (installed / 'sdk.py').write_text('VALUE = 1\n', encoding='utf-8')
    paths = {'purelib': str(installed), 'platlib': str(installed)}
    monkeypatch.setattr(self_hosted.sysconfig, 'get_paths', lambda: paths)
    expected = self_hosted.installed_environment_sha256()
    code = (
        'from unittest.mock import patch; '
        'from harness.web_extract import self_hosted as s; '
        f'p=patch.object(s.sysconfig,"get_paths",return_value={paths!r}); '
        'p.start(); print(s.installed_environment_sha256())'
    )
    result = subprocess.run([sys.executable, '-c', code], cwd=tmp_path,
                            capture_output=True, text=True, check=True)
    assert result.stdout.strip() == expected


@pytest.mark.parametrize("status,invalid_utf8", [(200, True), (302, False), (404, False)])
def test_graph_extracts_unchanged_snapshot_html_without_native_url_preprocessing(
    monkeypatch, status, invalid_utf8
):
    import hashlib
    import sys
    from types import ModuleType, SimpleNamespace
    from unittest.mock import Mock

    from harness.web_extract.self_hosted import graph

    source = '<html><a href="/item">Café</a><p>Price: 12</p></html>'.encode()
    if invalid_utf8:
        source += b"\xff"
    modules = {
        name: ModuleType(name)
        for name in (
            "langchain_openai",
            "scrapegraphai",
            "scrapegraphai.graphs",
        )
    }
    modules["langchain_openai"].ChatOpenAI = Mock()
    constructor = Mock()
    constructor.return_value.run.return_value = {"price": 12}
    constructor.return_value.get_execution_info.return_value = []
    modules["scrapegraphai.graphs"].SmartScraperGraph = constructor
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    for key, value in {
        "EXTRACTION_MODEL": "model",
        "EXTRACTION_MODEL_API_KEY": "key",
        "EXTRACTION_MODEL_BASE": "https://model.example",
    }.items():
        monkeypatch.setenv(key, value)
    request = {"url": "https://snapshots.example/item", "schema": SCHEMA}
    with patch(
        "requests.get", return_value=SimpleNamespace(status_code=status, content=source)
    ) as get:
        if status != 200:
            with pytest.raises(ValueError, match=f"Snapshot returned HTTP {status}"):
                graph(request)
            constructor.assert_not_called()
        elif invalid_utf8:
            with pytest.raises(UnicodeDecodeError):
                graph(request)
            constructor.assert_not_called()
        else:
            data, native = graph(request)
            assert data == {"price": 12}
            assert constructor.call_args.kwargs["source"] == source.decode()
            assert native["input_html_sha256"] == hashlib.sha256(source).hexdigest()
        assert get.call_args.args[0] == request["url"]
        assert get.call_args.kwargs["allow_redirects"] is False
        # The model's socket timeout must expire within the worker's total deadline.
        assert "timeout" not in modules["langchain_openai"].ChatOpenAI.call_args.kwargs


@pytest.mark.parametrize('name', ['sdk.py', 'native.so', 'data.json', '__pycache__/sdk.pyc'])
def test_same_version_package_mutation_rejects_frozen_runtime(tmp_path, monkeypatch, name):
    import os

    from harness.web_extract import self_hosted

    package = tmp_path / 'installed'
    package.mkdir()
    source = package / name
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b'first implementation')
    monkeypatch.setattr(self_hosted.sysconfig, 'get_paths',
                        lambda: {'purelib': str(package), 'platlib': str(package)})
    monkeypatch.setattr(self_hosted.importlib.metadata, 'version', lambda _: 'same-version')
    monkeypatch.setenv('EXTRACTION_MODEL', 'synthetic')
    monkeypatch.setenv('EXTRACTION_MODEL_BASE', 'https://model.example')
    monkeypatch.setenv('SNAPSHOT_ORIGINS', 'https://snapshots.example')
    self_hosted.local_runtime_identity.cache_clear()
    try:
        identity = self_hosted.runtime_identity('crawl4ai')
        before = source.stat()
        source.write_bytes(b'other implementation')
        os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
        self_hosted.local_runtime_identity.cache_clear()
        with pytest.raises(ValueError, match='frozen extraction configuration'):
            self_hosted.validate_input({'engine': 'crawl4ai', 'url': 'https://snapshots.example/p',
                                       'schema': SCHEMA, 'expected_runtime': identity})
    finally:
        self_hosted.local_runtime_identity.cache_clear()


def test_startup_rebuilds_stale_same_timestamp_bytecode(tmp_path, monkeypatch):
    import json
    import os
    import py_compile
    import sys

    from harness.web_extract import self_hosted
    from harness.web_extract.self_hosted import run_worker

    source = tmp_path / 'sdk_fixture.py'
    source.write_text('VALUE="stale"\n', encoding='utf-8')
    before = source.stat()
    py_compile.compile(str(source), doraise=True)
    source.write_text('VALUE="fresh"\n', encoding='utf-8')
    os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
    monkeypatch.setattr(self_hosted.sysconfig, 'get_paths',
                        lambda: {'purelib': str(tmp_path), 'platlib': str(tmp_path)})
    store, receipt = self_hosted.prepare_environment()
    store.cleanup()
    result = run_worker({}, command=[sys.executable, '-c',
        'import sys,json;sys.path.insert(0,' + repr(str(tmp_path)) + ');'
        'import sdk_fixture;print(json.dumps(sdk_fixture.VALUE))'])
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == 'fresh'


def test_thread_control_change_rejects_frozen_runtime(monkeypatch):
    from harness.web_extract import self_hosted

    monkeypatch.setenv('EXTRACTION_MODEL', 'synthetic')
    monkeypatch.setenv('EXTRACTION_MODEL_BASE', 'https://model.example')
    monkeypatch.setenv('SNAPSHOT_ORIGINS', 'https://snapshots.example')
    monkeypatch.setenv('OPENBLAS_NUM_THREADS', '32')
    monkeypatch.setattr(self_hosted.importlib.metadata, 'version', lambda _: 'synthetic')
    monkeypatch.setattr(self_hosted, 'installed_environment_sha256', lambda: 'a' * 64)
    self_hosted.local_runtime_identity.cache_clear()
    try:
        identity = self_hosted.runtime_identity('crawl4ai')
        monkeypatch.setenv('OPENBLAS_NUM_THREADS', '1')
        self_hosted.local_runtime_identity.cache_clear()
        with pytest.raises(ValueError, match='frozen extraction configuration'):
            self_hosted.validate_input({'engine': 'crawl4ai', 'url': 'https://snapshots.example/p',
                                       'schema': SCHEMA, 'expected_runtime': identity})
    finally:
        self_hosted.local_runtime_identity.cache_clear()


def test_corrupted_file_hash_hints_are_rejected(tmp_path, monkeypatch):
    from harness.web_extract import self_hosted

    installed = tmp_path / 'installed'
    installed.mkdir()
    (installed / 'sdk.py').write_text('VALUE = 1\n', encoding='utf-8')
    monkeypatch.setattr(self_hosted.sysconfig, 'get_paths',
                        lambda: {'purelib': str(installed), 'platlib': str(installed)})
    store, receipt = self_hosted.prepare_environment()
    try:
        from pathlib import Path

        Path(receipt['path']).write_text('[]', encoding='utf-8')
        with pytest.raises(ValueError, match='file-hash cache changed'):
            self_hosted.load_environment_cache(receipt)
    finally:
        store.cleanup()


def test_client_cannot_supply_a_private_environment_cache(tmp_path, monkeypatch):
    from harness.web_extract import self_hosted

    monkeypatch.setenv('SNAPSHOT_ORIGINS', 'https://snapshots.example')
    monkeypatch.setattr(self_hosted, '_ENVIRONMENT_CACHE_RECEIPT', None)
    result = self_hosted.run_worker({
        'url': 'https://snapshots.example/p', 'schema': SCHEMA, 'engine': 'unknown',
        '_environment_cache': {'path': str(tmp_path / 'must-not-be-read'), 'sha256': 'a' * 64},
    })
    assert result.returncode != 0
    assert 'Unknown extraction engine' in result.stderr
    assert 'FileNotFoundError' not in result.stderr


def test_environment_identity_preserves_nested_names_across_install_locations(
    tmp_path, monkeypatch
):
    from harness.web_extract import self_hosted

    identities = []
    for location in ('site-packages', 'site-packages-π'):
        root = tmp_path / location
        for name in ('pkg.a/sdk.py', 'pkg.a-extra/sdk.py',
                     'nested/données.json', 'nested/__pycache__/sdk.pyc'):
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(name.encode('utf-8'))
        monkeypatch.setattr(self_hosted.sysconfig, 'get_paths',
                            lambda root=root: {'purelib': str(root), 'platlib': str(root)})
        identities.append(self_hosted.installed_environment_sha256())
    assert identities[0] == identities[1]
    (root / 'pkg.a-extra/sdk.py').write_bytes(b'changed')
    assert self_hosted.installed_environment_sha256() != identities[1]


@pytest.mark.parametrize('backend_url,identity_url,kind,port,accepted', [
    ('http://backend:3002', 'http://backend:3020/identity', 'extractor', '3002', True),
    ('http://other:3002', 'http://backend:3020/identity', 'extractor', '3002', False),
    ('https://backend:3002', 'http://backend:3020/identity', 'extractor', '3002', False),
    ('http://backend:3003', 'http://backend:3020/identity', 'extractor', '3002', False),
    ('http://backend:3002', 'http://backend:3020/identity', 'browser', '3002', False),
    ('http://backend:3002/prefix', 'http://backend:3020/identity', 'extractor', '3002', False),
    ('http://backend:3002', 'http://backend:3020/other', 'extractor', '3002', False),
    ('http://user:secret@backend:3002', 'http://backend:3020/identity',
     'extractor', '3002', False),
])
def test_firecrawl_identity_describes_the_actual_extraction_endpoint(
    monkeypatch, backend_url, identity_url, kind, port, accepted
):
    from harness.web_extract import self_hosted

    base = {'engine': 'firecrawl', 'model': 'fixture', 'model_base': 'https://model.example'}
    backend = {'schema': 'firecrawl-runtime/2', 'kind': kind,
               **dict.fromkeys(('native_bundle_sha256', 'native_dependencies_sha256',
                                'node_sha256', 'wrapper_sha256'), 'a' * 64),
               'controls': {'MODEL_NAME': base['model'], 'OPENAI_BASE_URL': base['model_base'],
                            'PORT': port}}
    monkeypatch.setenv('FIRECRAWL_BACKEND_URL', backend_url)
    monkeypatch.setenv('FIRECRAWL_IDENTITY_URL', identity_url)
    with (patch.object(self_hosted, 'local_runtime_identity', return_value=base),
          patch.object(self_hosted, 'backend_identity', return_value=backend)):
        if accepted:
            assert self_hosted.runtime_identity('firecrawl')['backend'] == backend
        else:
            with pytest.raises(ValueError, match='backend endpoint'):
                self_hosted.runtime_identity('firecrawl')


def test_host_move_rejects_the_frozen_runtime_without_exposing_boot_id(tmp_path, monkeypatch):
    import json

    from harness.web_extract import self_hosted

    boot = tmp_path / 'boot-id'
    boot.write_bytes(b'original-host-generation')
    monkeypatch.setattr(self_hosted, 'HOST_BOOT_ID_PATH', boot)
    monkeypatch.setattr(self_hosted, 'installed_environment_sha256', lambda: 'a' * 64)
    monkeypatch.setattr(self_hosted.importlib.metadata, 'version', lambda _: 'same-version')
    monkeypatch.setenv('EXTRACTION_MODEL', 'fixture')
    monkeypatch.setenv('EXTRACTION_MODEL_BASE', 'https://model.example')
    monkeypatch.setenv('SNAPSHOT_ORIGINS', 'https://snapshots.example')
    self_hosted.local_runtime_identity.cache_clear()
    try:
        frozen = self_hosted.runtime_identity('crawl4ai')
        value = {'engine': 'crawl4ai', 'url': 'https://snapshots.example/p',
                 'schema': SCHEMA, 'expected_runtime': frozen}
        self_hosted.validate_input(value)
        assert 'original-host-generation' not in json.dumps(frozen)
        boot.write_bytes(b'another-host-generation')
        self_hosted.local_runtime_identity.cache_clear()
        with pytest.raises(ValueError, match='frozen extraction configuration'):
            self_hosted.validate_input(value)
        boot.write_bytes(b'original-host-generation')
        self_hosted.local_runtime_identity.cache_clear()
        self_hosted.validate_input(value)
    finally:
        self_hosted.local_runtime_identity.cache_clear()


def test_concurrent_worker_restarts_preserve_active_bytecode_and_detect_changed_sources(tmp_path):
    import importlib.util
    import json
    import os
    import subprocess
    import sys
    import time
    from pathlib import Path

    installed = tmp_path / 'installed'
    installed.mkdir()
    source = installed / 'sdk_fixture.py'
    source.write_text('VALUE="alpha"\n', encoding='utf-8')
    owner = tmp_path / 'owner.py'
    owner.write_text('OWNER=True\n', encoding='utf-8')
    ready, stop = tmp_path / 'ready', tmp_path / 'stop'
    helper = tmp_path / 'prepare.py'
    helper.write_text(
        'import json,sys,time,importlib.metadata\nfrom pathlib import Path\n'
        'def no_project_metadata(name):\n'
        ' raise importlib.metadata.PackageNotFoundError(name)\n'
        'importlib.metadata.version=no_project_metadata\n'
        'from harness.web_extract import self_hosted as m\n'
        f'm.__file__={str(owner)!r}\n'
        f'm.sysconfig.get_paths=lambda:{{"purelib":{str(installed)!r},'
        f'"platlib":{str(installed)!r}}}\n'
        'store,receipt=m.prepare_environment()\n'
        f'Path({str(ready)!r}).write_text(receipt["environment_sha256"],encoding="utf-8")\n'
        'if sys.argv[1]=="observe":\n'
        f' while not Path({str(stop)!r}).exists():\n'
        '  assert m.installed_environment_sha256()==receipt["environment_sha256"]\n'
        '  time.sleep(.001)\n'
        'print(json.dumps(receipt["environment_sha256"]))\nstore.cleanup()\n',
        encoding='utf-8',
    )
    observer = subprocess.Popen([sys.executable, str(helper), 'observe'],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 8
        while not ready.exists():
            assert observer.poll() is None, observer.communicate(timeout=1)[1]
            assert time.monotonic() < deadline
            time.sleep(.01)
        expected = ready.read_text(encoding='utf-8')
        bytecode = Path(importlib.util.cache_from_source(str(source)))
        before = bytecode.stat()
        workers = [subprocess.Popen([sys.executable, str(helper), 'once'],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                   for _ in range(2)]
        for process in workers:
            stdout, stderr = process.communicate(timeout=10)
            assert process.returncode == 0, stderr
            assert json.loads(stdout) == expected
        after = bytecode.stat()
        assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
        stop.touch()
        stdout, stderr = observer.communicate(timeout=4)
        assert observer.returncode == 0, stderr
        assert json.loads(stdout) == expected
        timestamp = source.stat()
        source.write_text('VALUE="bravo"\n', encoding='utf-8')
        os.utime(source, ns=(timestamp.st_atime_ns, timestamp.st_mtime_ns))
        revised = subprocess.run([sys.executable, str(helper), 'once'],
                                 capture_output=True, text=True, timeout=10)
        assert revised.returncode == 0, revised.stderr
        assert json.loads(revised.stdout) != expected
        value = subprocess.run([sys.executable, '-c',
            f'import sys;sys.path.insert(0,{str(installed)!r});'
            'import sdk_fixture;print(sdk_fixture.VALUE)'],
            capture_output=True, text=True, timeout=4)
        assert value.returncode == 0 and value.stdout.strip() == 'bravo'
    finally:
        stop.touch()
        if observer.poll() is None:
            observer.kill()
            observer.communicate(timeout=3)


def _backend_response(status, body):
    from requests import Response

    response = Response()
    response.status_code = status
    response.raw = BytesIO(body)
    return response


def test_webextract_jev_engine_attests_backend_and_forwards_requests(monkeypatch):
    from harness.web_extract import self_hosted

    engine = self_hosted.ENGINES.get("webextract_jev")
    monkeypatch.delenv("WEBEXTRACT_JEV_BACKEND_URL", raising=False)
    assert engine.unavailable() is not None
    monkeypatch.setenv("WEBEXTRACT_JEV_BACKEND_URL", "   ")
    assert engine.unavailable() is not None

    monkeypatch.setenv("WEBEXTRACT_JEV_BACKEND_URL", "https://jev.example/")
    monkeypatch.setenv("WEBEXTRACT_JEV_API_KEY", "jev-backend-secret")
    assert engine.unavailable() is None

    backend = {
        "engine": "webextract_jev",
        "version": "WebExtract-Jev-27B-v2",
        "model": "Qwen/Qwen3.8-27B",
        "model_base": "http://127.0.0.1:18507",
        "implementation_sha256": "a" * 64,
        "environment_sha256": "b" * 64,
        "json_keepalive": True,
    }
    identity = {"engine": "webextract_jev"}
    with patch.object(
        self_hosted,
        "backend_identity",
        return_value={"status": "ok", "engines": {"webextract_jev": backend}},
    ) as attest_call:
        self_hosted.webextract_jev_attestation(identity)
    attest_call.assert_called_once_with(
        "https://jev.example/health", auth_env="WEBEXTRACT_JEV_API_KEY"
    )
    assert identity["backend"] == backend
    assert identity["backend_url"] == "https://jev.example"

    with patch.object(self_hosted, "backend_identity", return_value={"status": "ok"}):
        with pytest.raises(ValueError, match="attestation"):
            self_hosted.webextract_jev_attestation({})

    captured = {}

    def fake_send(request, *, stream, timeout, **kwargs):
        assert stream is True
        assert timeout == 105
        captured.update(url=request.url, headers=request.headers, payload=json.loads(request.body))
        return _backend_response(200, b'{"success":true,"data":{"price":19.99,"sku":"SKU-1"}}')

    with patch("requests.adapters.HTTPAdapter.send", side_effect=fake_send):
        data, native = self_hosted.webextract_jev_extract(
            {
                "url": "https://snapshots.example/case-1",
                "schema": SCHEMA,
                "instruction": "Extract product fields.",
                "expected_runtime": {"backend": backend},
            }
        )
    assert data == {"price": 19.99, "sku": "SKU-1"}
    assert native["success"] is True
    assert captured["url"] == "https://jev.example/extract/webextract_jev"
    assert captured["headers"]["Authorization"] == "Bearer jev-backend-secret"
    assert captured["payload"]["expected_runtime"] == backend

    monkeypatch.setenv("WEBEXTRACT_JEV_BACKEND_URL", "https://jev.example/unexpected/path")
    with pytest.raises(ValueError, match="origin without path"):
        self_hosted.webextract_jev_attestation({})

    monkeypatch.setenv("WEBEXTRACT_JEV_BACKEND_URL", "https://jev.example")
    for non_dict in (None, ["not-an-object"]):
        with patch(
            "requests.adapters.HTTPAdapter.send",
            return_value=_backend_response(200, json.dumps(non_dict).encode()),
        ):
            data, native = self_hosted.webextract_jev_extract(
                {"url": "https://snapshots.example/case-1", "schema": SCHEMA}
            )
        assert data is None
        assert native == {"http_status": 200, "response": non_dict}


@pytest.mark.parametrize(
    ("status", "body", "location"),
    [
        (200, b'{"success":true,"data":"' + b"x" * 20_000 + b'"}', None),
        (502, b"Backend error: " + b"x" * 20_000, None),
        (307, b"x" * 20_000, "https://jev.example/other"),
    ],
)
def test_webextract_jev_rejects_oversized_backend_responses(monkeypatch, status, body, location):
    from harness.web_extract import self_hosted

    monkeypatch.setenv("WEBEXTRACT_JEV_BACKEND_URL", "https://jev.example")
    monkeypatch.setattr(self_hosted, "_BACKEND_RESPONSE_LIMIT", 10_000)
    response = _backend_response(status, body)
    if location:
        response.headers["Location"] = location
    with patch("requests.adapters.HTTPAdapter.send", return_value=response) as send:
        data, native = self_hosted.webextract_jev_extract(
            {"url": "https://snapshots.example/case-1", "schema": SCHEMA}
        )
    assert send.call_count == 1
    assert response.raw.closed
    assert data is None
    assert self_hosted.webextract_jev_failure(native) == (
        status, ["WebExtract-Jev backend response exceeds 10000 bytes"]
    )


def test_webextract_jev_bounds_non_json_diagnostics(monkeypatch):
    from harness.web_extract import self_hosted

    monkeypatch.setenv("WEBEXTRACT_JEV_BACKEND_URL", "https://jev.example")
    body = b"Backend error: " + b"x" * 8_000
    with patch("requests.adapters.HTTPAdapter.send", return_value=_backend_response(502, body)):
        data, native = self_hosted.webextract_jev_extract(
            {"url": "https://snapshots.example/case-1", "schema": SCHEMA}
        )
    assert data is None
    assert native == {"http_status": 502, "response_text": body[:6000].decode()}


def test_webextract_jev_failure_preserves_nested_denial_status_and_redacts_padded_key(monkeypatch):
    import subprocess

    from fastapi.testclient import TestClient

    from harness.web_extract import pipeline, self_hosted

    nested_native = {
        "http_status": 200,
        "response": {
            "success": False,
            "error": "Native extraction failed",
            "native_failure": {
                "source": "native-extractor-error",
                "engine": "webextract_jev",
                "http_status": 402,
                "error": "Payment required",
            },
        },
    }
    failure = self_hosted.native_failure("webextract_jev", nested_native)
    assert failure["http_status"] == 402
    assert "Payment required" in failure["error"]
    assert (
        pipeline.access_blocker(
            {
                "method": "webextract-jev-json",
                "http_status": 200,
                "response": {"success": False, "native_failure": failure},
            }
        )
        == "quota_or_payment"
    )

    timeout_native = {
        "http_status": 200,
        "response": {"success": False, "http_status": 504, "error": "Worker timed out"},
    }
    assert self_hosted.webextract_jev_failure(timeout_native) == (504, ["Worker timed out"])

    monkeypatch.setenv("EXTRACTION_API_KEY", "caller-key")
    monkeypatch.setenv("WEBEXTRACT_JEV_BACKEND_URL", "https://jev.example")
    monkeypatch.setenv("WEBEXTRACT_JEV_API_KEY", "  padded-jev-secret  ")
    monkeypatch.setenv("SNAPSHOT_ORIGINS", "https://snapshots.example")
    jev_runtime = {**RUNTIME, "engine": "webextract_jev"}
    with (
        patch.object(self_hosted, "prepare_environment", return_value=(
            type("Store", (), {"cleanup": lambda self: None})(),
            {"path": "", "sha256": "", "environment_sha256": "b" * 64},
        )),
        patch.object(self_hosted, "runtime_identity", return_value=jev_runtime),
        patch.object(
            self_hosted,
            "run_worker",
            return_value=subprocess.CompletedProcess(
                ["worker"], 1, "", "upstream rejected bearer padded-jev-secret token"
            ),
        ),
    ):
        with TestClient(self_hosted.create_app()) as client:
            resp = client.post(
                "/extract/webextract_jev",
                headers={"Authorization": "Bearer caller-key"},
                json={
                    "url": "https://snapshots.example/case-1",
                    "schema": SCHEMA,
                    "expected_runtime": jev_runtime,
                },
            )
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is False
    assert "padded-jev-secret" not in body["error"]
    assert "[REDACTED]" in body["error"]


def test_webextract_jev_method_routes_to_keepalive_endpoint(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("EXTRACTION_API_KEY", "synthetic-secret")
    jev_runtime = {**RUNTIME, "engine": "webextract_jev", "json_keepalive": True}
    options = {
        "endpoint": "https://extract.example",
        "runtime_identity": jev_runtime,
        "keepalive": True,
    }
    validate_native_options("webextract-jev-json", options)
    body_text = '\n{"success":true,"data":{"price":"19.99","sku":"A1","availability":"InStock"}}'
    response = SimpleNamespace(
        status=200,
        headers={},
        text=lambda: body_text,
    )
    with patch("harness.web_extract.pipeline.request", return_value=response) as req:
        result = provider_call(
            "webextract-jev-json",
            "<h1>Item</h1>",
            "https://original.example/item",
            "https://snapshots.example/hash/case",
            native_options=options,
            schema=SCHEMA,
            prompt="Extract fields.",
        )
    assert req.call_args.args == ("https://extract.example/extract/webextract_jev?keepalive=true",)
    assert req.call_args.kwargs["json_body"]["expected_runtime"] == jev_runtime
    assert normalize("webextract-jev-json", result["response"])["sku"] == "A1"


def test_graph_native_url_uses_sdk_loader_without_external_fetch(monkeypatch):
    import sys
    from types import ModuleType
    from unittest.mock import Mock, patch

    from harness.web_extract.self_hosted import graph

    for key, value in {"EXTRACTION_MODEL": "model", "EXTRACTION_MODEL_API_KEY": "key",
                       "EXTRACTION_MODEL_BASE": "https://model.example",
                       "SCRAPEGRAPH_INPUT_MODE": "url"}.items():
        monkeypatch.setenv(key, value)
    modules = {name: ModuleType(name) for name in (
        "json_schema_to_pydantic", "langchain_openai", "scrapegraphai", "scrapegraphai.graphs")}
    modules["json_schema_to_pydantic"].create_model = lambda schema: schema
    modules["langchain_openai"].ChatOpenAI = Mock()
    constructor = Mock()
    constructor.return_value.run.return_value = {"price": 12}
    constructor.return_value.get_execution_info.return_value = []
    modules["scrapegraphai.graphs"].SmartScraperGraph = constructor
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    request = {"url": "https://example.com/item", "schema": SCHEMA}
    with patch("requests.get", side_effect=AssertionError("External fetching is forbidden")):
        data, native = graph(request)
    assert constructor.call_args.kwargs["source"] == request["url"]
    assert data == {"price": 12}
    assert native["input_url"] == request["url"]


@pytest.mark.parametrize("chunking", [None, "true", "false"])
def test_crawl_preserves_native_browser_and_model_defaults(monkeypatch, chunking):
    import asyncio
    import sys
    from types import ModuleType, SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock, Mock

    from harness.web_extract.self_hosted import crawl

    sdk = ModuleType("crawl4ai")
    extraction = ModuleType("crawl4ai.extraction_strategy")
    crawler = MagicMock()
    crawler.__aenter__ = AsyncMock(return_value=crawler)
    crawler.__aexit__ = AsyncMock(return_value=False)
    crawler.arun = AsyncMock(return_value=SimpleNamespace(
        success=True, extracted_content='[{"price":12}]'))
    sdk.AsyncWebCrawler = Mock(return_value=crawler)
    sdk.CacheMode = SimpleNamespace(BYPASS="bypass")
    sdk.CrawlerRunConfig = Mock()
    sdk.LLMConfig = Mock()
    extraction.LLMExtractionStrategy = Mock(return_value=SimpleNamespace(
        total_usage=SimpleNamespace(total_tokens=1)))
    monkeypatch.setitem(sys.modules, "crawl4ai", sdk)
    monkeypatch.setitem(sys.modules, "crawl4ai.extraction_strategy", extraction)
    for key, value in {"EXTRACTION_MODEL": "model", "EXTRACTION_MODEL_API_KEY": "key",
                       "EXTRACTION_MODEL_BASE": "https://model.example"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("CRAWL4AI_APPLY_CHUNKING", raising=False)
    if chunking is not None:
        monkeypatch.setenv("CRAWL4AI_APPLY_CHUNKING", chunking)
    data, _ = asyncio.run(crawl({"url": "https://example.com", "schema": SCHEMA}))
    assert data == {"price": 12}
    assert sdk.AsyncWebCrawler.call_args.kwargs == {}
    kwargs = extraction.LLMExtractionStrategy.call_args.kwargs
    assert "extra_args" not in kwargs
    if chunking is None:
        assert "apply_chunking" not in kwargs
    else:
        assert kwargs["apply_chunking"] is (chunking == "true")
    assert "backoff_max_attempts" not in sdk.LLMConfig.call_args.kwargs


def test_worker_startup_consumes_the_same_deadline(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from harness.web_extract import self_hosted

    child = SimpleNamespace(args=["synthetic-worker"], returncode=0,
                            communicate=Mock(return_value=("{}", "")))
    monkeypatch.setattr(self_hosted.sys, "platform", "darwin")
    monkeypatch.setattr(self_hosted.psutil if hasattr(self_hosted, "psutil") else
                        __import__("psutil"), "Process", Mock(return_value=SimpleNamespace(
                            children=lambda **kwargs: [])))
    monkeypatch.setattr(self_hosted.subprocess, "Popen", Mock(return_value=child))
    monkeypatch.setattr(self_hosted, "worker_environment", lambda: {})
    monkeypatch.setattr(self_hosted.time, "monotonic", Mock(side_effect=[10.0, 17.0]))
    self_hosted.run_worker({}, timeout=120, command=["synthetic-worker"])
    assert child.communicate.call_args.kwargs["timeout"] == 113.0


@pytest.mark.parametrize("control", json.loads(
    (Path(__file__).resolve().parents[2] /
     "src/harness/benchmarks/scoring-regressions.json").read_text(encoding="utf-8")
)["web_extract"]["native-answer-extra-fields"])
def test_native_projection_preserves_answer_fields_through_public_score(control):
    from harness.web_extract.query_contract import score, validate_query
    from harness.web_extract.self_hosted import project_crawl4ai_native

    query = control["query"]
    original = copy.deepcopy(control["native"])
    answer = project_crawl4ai_native(control["native"], query["schema"])
    assert control["native"] == original
    verdict = validate_query(query, answer)
    assert verdict["accepted"] is control["expected"]
    truth = {"synthetic": {"task": {"unit": "query", "page_id": "synthetic", "queries": [query]}}}
    assert score(truth, {"synthetic": answer})["query_accuracy"]["accepted"] == int(
        control["expected"])


@pytest.mark.parametrize("control", json.loads(
    (Path(__file__).resolve().parents[2] /
     "src/harness/benchmarks/scoring-regressions.json").read_text(encoding="utf-8")
)["web_extract"]["schema-carrier-literal-json"])
def test_schema_carrier_preserves_unique_object_arrays_and_original_validation(control):
    from harness.web_extract.query_contract import score, validate_query
    from harness.web_extract.self_hosted import extraction_model

    query = control["query"]
    schema = query["schema"]
    answer = control["prediction"]

    model = extraction_model(schema)
    assert model.model_json_schema() == schema
    assert model.model_validate(answer).model_dump(mode="json") == answer
    assert validate_query(query, answer)["accepted"] is control["expected"]
    truth = {"synthetic": {"task": {"unit": "query", "page_id": "synthetic", "queries": [query]}}}
    assert score(truth, {"synthetic": answer})["query_accuracy"]["accepted"] == int(
        control["expected"])
    changed = model.model_json_schema()
    changed["properties"].clear()
    assert model.model_json_schema() == schema


@pytest.mark.parametrize("temperature,stop,expected", [
    (None, None, {}),
    (0.0, None, {"temperature": 0.0}),
    (None, ["end"], {"stop": ["end"]}),
])
def test_sdk_generation_choices_are_forwarded_without_harness_defaults(temperature, stop, expected):
    from types import SimpleNamespace

    from harness.web_extract.self_hosted import stagehand_model_options

    assert stagehand_model_options(SimpleNamespace(
        temperature=temperature, stop_sequences=stop)) == expected


@pytest.mark.parametrize("before,after", [(None, "false"), ("false", "true"), ("true", None)])
def test_chunking_change_rejects_frozen_runtime(monkeypatch, before, after):
    from harness.web_extract import self_hosted

    monkeypatch.setenv("EXTRACTION_MODEL", "synthetic")
    monkeypatch.setenv("EXTRACTION_MODEL_BASE", "https://model.example")
    monkeypatch.setenv("SNAPSHOT_ORIGINS", "https://snapshots.example")
    monkeypatch.setattr(self_hosted.importlib.metadata, "version", lambda _: "synthetic")
    monkeypatch.setattr(self_hosted, "installed_environment_sha256", lambda: "a" * 64)

    def select(value):
        if value is None:
            monkeypatch.delenv("CRAWL4AI_APPLY_CHUNKING", raising=False)
        else:
            monkeypatch.setenv("CRAWL4AI_APPLY_CHUNKING", value)
        self_hosted.local_runtime_identity.cache_clear()

    try:
        select(before)
        frozen = self_hosted.runtime_identity("crawl4ai")
        request = {"engine": "crawl4ai", "url": "https://snapshots.example/p",
                   "schema": SCHEMA, "expected_runtime": frozen}
        assert self_hosted.validate_input(request) == request
        assert frozen["apply_chunking"] == before
        select(after)
        with pytest.raises(ValueError, match="frozen extraction configuration"):
            self_hosted.validate_input(request)
    finally:
        self_hosted.local_runtime_identity.cache_clear()


@pytest.mark.parametrize("engine", ["crawl4ai", "scrapegraph"])
def test_browser_change_rejects_frozen_runtime(
        synthetic_playwright_browser, monkeypatch, engine):
    from harness.web_extract import self_hosted

    monkeypatch.setenv("EXTRACTION_MODEL", "synthetic")
    monkeypatch.setenv("EXTRACTION_MODEL_BASE", "https://model.example")
    monkeypatch.setenv("SNAPSHOT_ORIGINS", "https://snapshots.example")
    monkeypatch.setenv("SCRAPEGRAPH_INPUT_MODE", "url")
    monkeypatch.setenv("CHROME_PATH", str(synthetic_playwright_browser))
    monkeypatch.setattr(self_hosted.importlib.metadata, "version", lambda _: "synthetic")
    monkeypatch.setattr(self_hosted, "installed_environment_sha256", lambda: "a" * 64)
    self_hosted.local_runtime_identity.cache_clear()
    try:
        frozen = self_hosted.runtime_identity(engine)
        request = {"engine": engine, "url": "https://snapshots.example/p",
                   "schema": SCHEMA, "expected_runtime": frozen}
        assert self_hosted.validate_input(request) == request
        synthetic_playwright_browser.write_bytes(b"changed Playwright browser")
        self_hosted.local_runtime_identity.cache_clear()
        with pytest.raises(ValueError, match="frozen extraction configuration"):
            self_hosted.validate_input(request)
    finally:
        self_hosted.local_runtime_identity.cache_clear()


@pytest.mark.parametrize("kind", ["allOf", "anyOf", "oneOf", "$ref", "patternProperties"])
@pytest.mark.parametrize("flag", [False, True])
def test_composed_schema_preserves_requested_native_flags(monkeypatch, kind, flag):
    from jsonschema import validate

    from harness.web_extract.self_hosted import project_crawl4ai_native

    schema = {"type": "object", "properties": {"price": {"type": "number"}}}
    fields = {"properties": {"error": {"type": "boolean"}}, "required": ["error"]}
    if kind == "$ref":
        schema.update({"$defs": {"flags": fields}, "$ref": "#/$defs/flags"})
    elif kind == "patternProperties":
        schema["patternProperties"] = {"^error$": {"type": "boolean"}}
    else:
        schema[kind] = [fields]
    monkeypatch.setenv("SNAPSHOT_ORIGINS", "https://snapshots.example")
    request = {"engine": "crawl4ai", "url": "https://snapshots.example/p",
               "schema": schema, "expected_runtime": RUNTIME}
    with patch("harness.web_extract.self_hosted.runtime_identity", return_value=RUNTIME):
        assert validate_input(request) == request
    original = {"price": 12, "error": flag}
    answer = project_crawl4ai_native([original], schema)
    assert answer == original
    validate(answer, schema)


@pytest.mark.parametrize("kind", ["dependentRequired", "dependencies"])
@pytest.mark.parametrize("flag", [False, True])
def test_dependency_schema_preserves_requested_flags(kind, flag):
    from jsonschema import validate

    from harness.web_extract.self_hosted import project_crawl4ai_native

    schema = {"type": "object", "properties": {"price": {"type": "number"}},
              kind: {"price": ["error"]}}
    if kind == "dependencies":
        schema["$schema"] = "http://json-schema.org/draft-07/schema#"
    record = {"price": 12, "error": flag}
    answer = project_crawl4ai_native([record], schema)
    assert answer == record
    validate(answer, schema)


@pytest.mark.parametrize("requested_error", [False, True])
def test_relative_reference_scope_preserves_only_requested_flags(requested_error):
    from jsonschema import validate

    from harness.web_extract.self_hosted import project_crawl4ai_native

    properties = {"price": {"type": "number"}}
    if requested_error:
        properties["error"] = {"type": "boolean"}
    fields = {"type": "object", "properties": properties,
              "required": list(properties), "additionalProperties": False}
    schema = {
        "$id": "https://schema.example/root.json", "type": "object",
        "properties": {"price": {"type": "number"}},
        "$ref": "#/$defs/record",
        "$defs": {"record": {"$id": "record/", "$ref": "#/$defs/fields",
                              "$defs": {"fields": fields}}},
    }
    original = {"price": 12, "error": False}
    answer = project_crawl4ai_native([original], schema)
    assert answer == (original if requested_error else {"price": 12})
    assert original == {"price": 12, "error": False}
    validate(answer, schema)


@pytest.mark.parametrize("requested_error,flag", [(True, False), (True, True), (False, False)])
def test_property_name_constraints_keep_only_requested_flags(requested_error, flag):
    from jsonschema import validate

    from harness.web_extract.self_hosted import project_crawl4ai_native

    schema = {"type": "object", "properties": {"price": {"type": "number"}},
              "required": ["price"], "propertyNames": {"enum": ["price"]},
              "minProperties": 1, "additionalProperties": {"type": "boolean"}}
    if requested_error:
        schema["propertyNames"]["enum"].append("error")
        schema["minProperties"] = 2
    record = {"price": 12, "error": flag}
    answer = project_crawl4ai_native([record], schema)
    assert answer == (record if requested_error else {"price": 12})
    validate(answer, schema)


@pytest.mark.parametrize("requested_error", [False, True])
def test_referenced_property_names_use_their_resource_scope(requested_error):
    from jsonschema import validate

    from harness.web_extract.self_hosted import project_crawl4ai_native

    names = ["price", "error"] if requested_error else ["price"]
    fields = {"type": "object", "properties": {"price": {"type": "number"}},
              "required": ["price"], "propertyNames": {"$ref": "#/$defs/names"},
              "minProperties": len(names), "additionalProperties": {"type": "boolean"}}
    schema = {
        "$id": "https://schema.example/root.json", "type": "object",
        "properties": {"price": {"type": "number"}}, "$ref": "#/$defs/record",
        "$defs": {"record": {"$id": "record/", "$ref": "#/$defs/fields",
                              "$defs": {"fields": fields, "names": {"enum": names}}}},
    }
    record = {"price": 12, "error": False}
    answer = project_crawl4ai_native([record], schema)
    assert answer == (record if requested_error else {"price": 12})
    validate(answer, schema)


@pytest.mark.parametrize("kind", ["const", "enum"])
@pytest.mark.parametrize("route", ["root", "allOf", "$ref"])
@pytest.mark.parametrize("requested_error", [False, True])
def test_object_value_constraints_preserve_only_requested_flags(kind, route, requested_error):
    from jsonschema import validate

    from harness.web_extract.self_hosted import project_crawl4ai_native

    expected = {"price": 12}
    if requested_error:
        expected["error"] = False
    constraint = {kind: expected if kind == "const" else [expected]}
    schema = {"type": "object", "properties": {"price": {"type": "number"}}}
    if route == "root":
        schema.update(constraint)
    elif route == "allOf":
        schema["allOf"] = [constraint]
    else:
        schema.update({"$defs": {"record": constraint}, "$ref": "#/$defs/record"})
    record = {"price": 12, "error": False}
    answer = project_crawl4ai_native([record], schema)
    assert answer == expected
    assert record == {"price": 12, "error": False}
    validate(answer, schema)


@pytest.mark.parametrize("draft", ["draft4", "2020"])
@pytest.mark.parametrize("requested_error", [False, True])
def test_inherited_dialect_keeps_nested_resource_scope(draft, requested_error):
    from jsonschema.validators import validator_for

    from harness.web_extract.self_hosted import project_crawl4ai_native

    properties = {"price": {"type": "number"}}
    if requested_error:
        properties["error"] = {"type": "boolean"}
    fields = {"type": "object", "properties": properties,
              "required": list(properties), "additionalProperties": False}
    id_key, definitions = ("id", "definitions") if draft == "draft4" else ("$id", "$defs")
    schema = {
        "$schema": ("http://json-schema.org/draft-04/schema#" if draft == "draft4"
                    else "https://json-schema.org/draft/2020-12/schema"),
        id_key: "https://schema.example/root.json", "type": "object",
        "properties": {"price": {"type": "number"}},
        "allOf": [{id_key: "record/", "allOf": [{"$ref": f"#/{definitions}/fields"}],
                   definitions: {"fields": fields}}],
    }
    record = {"price": 12, "error": False}
    answer = project_crawl4ai_native([record], schema)
    assert answer == (record if requested_error else {"price": 12})
    assert validator_for(schema)(schema).is_valid(answer)


@pytest.mark.parametrize("kind", ["dependentRequired", "dependencies", "dependentSchemas"])
@pytest.mark.parametrize("flag", [False, True])
@pytest.mark.parametrize("details", [False, True])
def test_dependency_trigger_keeps_valid_and_invalid_answers(kind, flag, details):
    from jsonschema.validators import validator_for

    from harness.web_extract.self_hosted import project_crawl4ai_native

    dependency = {"required": ["details"]} if kind == "dependentSchemas" else ["details"]
    schema = {"type": "object", "properties": {"title": {"type": "string"}},
              kind: {"error": dependency}}
    if kind == "dependencies":
        schema["$schema"] = "http://json-schema.org/draft-07/schema#"
    record = {"title": "x", "error": flag}
    if details:
        record["details"] = "retained"
    validator = validator_for(schema)(schema)
    answer = project_crawl4ai_native([record], schema)
    assert answer == record
    assert validator.is_valid(answer) == validator.is_valid(record) == details


@pytest.mark.parametrize("keyword,value", [
    ("const", {"price": 12, "error": False}),
    ("propertyNames", {"enum": ["price", "error"]}),
    ("dependentRequired", {"error": ["details"]}),
])
def test_ignored_legacy_keywords_do_not_reserve_native_flags(keyword, value):
    from jsonschema import Draft4Validator

    from harness.web_extract.self_hosted import project_crawl4ai_native

    schema = {"$schema": "http://json-schema.org/draft-04/schema#", "type": "object",
              "properties": {"price": {"type": "number"}}, "required": ["price"],
              "additionalProperties": False, keyword: value}
    answer = project_crawl4ai_native([{"price": 12, "error": False}], schema)
    assert answer == {"price": 12}
    assert Draft4Validator(schema).is_valid(answer)


@pytest.mark.parametrize("required_error", [False, True])
def test_logical_constraints_preserve_native_answer_validity(required_error):
    from jsonschema import Draft202012Validator

    from harness.web_extract.self_hosted import project_crawl4ai_native

    restriction = {"required": ["error"]}
    schema = {"type": "object", "properties": {"price": {"type": "number"}},
              "required": ["price"], "not": {"not": restriction} if required_error else restriction}
    answer = project_crawl4ai_native([{"price": 12, "error": False}], schema)
    assert answer == ({"price": 12, "error": False} if required_error else {"price": 12})
    assert Draft202012Validator(schema).is_valid(answer)


@pytest.mark.parametrize("names", [True, {}, {"minLength": 1}])
def test_permissive_name_rules_do_not_declare_extra_answer_fields(names):
    from jsonschema import Draft202012Validator

    from harness.web_extract.self_hosted import project_crawl4ai_native

    schema = {"type": "object", "properties": {"price": {"type": "number"}},
              "required": ["price"], "additionalProperties": False, "propertyNames": names}
    answer = project_crawl4ai_native([{"price": 12, "error": False}], schema)
    assert answer == {"price": 12}
    assert Draft202012Validator(schema).is_valid(answer)


@pytest.mark.parametrize("draft", ["draft4", "2020"])
@pytest.mark.parametrize("requested_error", [False, True])
def test_references_can_target_schema_extension_values(draft, requested_error):
    from jsonschema.validators import validator_for

    from harness.web_extract.self_hosted import project_crawl4ai_native

    properties = {"price": {"type": "number"}}
    if requested_error:
        properties["error"] = {"type": "boolean"}
    schema = {
        "$schema": ("http://json-schema.org/draft-04/schema#" if draft == "draft4"
                    else "https://json-schema.org/draft/2020-12/schema"),
        "type": "object", "properties": {"price": {"type": "number"}},
        "$ref": "#/x-record", "x-record": {"type": "object", "properties": properties,
        "required": list(properties), "additionalProperties": False},
    }
    answer = project_crawl4ai_native([{"price": 12, "error": False}], schema)
    assert answer == ({"price": 12, "error": False} if requested_error else {"price": 12})
    assert validator_for(schema)(schema).is_valid(answer)


@pytest.mark.parametrize("draft", ["draft7", "2020"])
@pytest.mark.parametrize("closed", [False, True])
def test_reference_siblings_follow_the_selected_dialect(draft, closed):
    from jsonschema.validators import validator_for

    from harness.web_extract.self_hosted import project_crawl4ai_native

    record_schema = {"type": "object", "properties": {"price": {"type": "number"}},
                     "required": ["price"], "additionalProperties": not closed}
    schema = {"$schema": ("http://json-schema.org/draft-07/schema#" if draft == "draft7"
                          else "https://json-schema.org/draft/2020-12/schema"),
              "type": "object", "properties": {"error": {"type": "boolean"}},
              "required": ["error"], "$ref": "#/definitions/record",
              "definitions": {"record": record_schema}}
    record = {"price": 12, "error": False}
    answer = project_crawl4ai_native([record], schema)
    assert answer == (record if draft == "2020" else {"price": 12})
    assert validator_for(schema)(schema).is_valid(answer) == (draft != "2020" or not closed)


@pytest.mark.parametrize("branch", ["then", "else"])
@pytest.mark.parametrize("conditional", [False, True])
def test_conditional_branches_require_an_if_keyword(branch, conditional):
    from jsonschema import Draft202012Validator

    from harness.web_extract.self_hosted import project_crawl4ai_native

    schema = {"type": "object", "properties": {"price": {"type": "number"}},
              branch: {"properties": {"error": {"type": "boolean"}}, "required": ["error"]}}
    if conditional:
        schema["if"] = {"properties": {"price": {"const": 12 if branch == "then" else 99}}}
    else:
        schema["additionalProperties"] = False
    record = {"price": 12, "error": False}
    answer = project_crawl4ai_native([record], schema)
    assert answer == (record if conditional else {"price": 12})
    assert Draft202012Validator(schema).is_valid(answer)


@pytest.mark.parametrize("requested_error,flag", [(True, False), (True, True), (False, False)])
def test_indirectly_required_flags_survive_unrelated_answer_errors(requested_error, flag):
    from jsonschema import Draft202012Validator

    from harness.web_extract.self_hosted import project_crawl4ai_native

    schema = {"type": "object", "properties": {"price": {"type": "number"}},
              "required": ["price"], "propertyNames": {"enum": ["price"]},
              "minProperties": 1, "additionalProperties": {"type": "boolean"}}
    if requested_error:
        schema["propertyNames"]["enum"].append("error")
        schema["minProperties"] = 2
    record = {"price": "bad", "error": flag}
    answer = project_crawl4ai_native([record], schema)
    assert answer == (record if requested_error else {"price": "bad"})
    assert Draft202012Validator(schema).is_valid(answer) is False


@pytest.mark.parametrize("requested_error,flag", [(True, False), (True, True), (False, False)])
def test_nested_violations_do_not_hide_required_native_fields(requested_error, flag):
    from jsonschema import Draft202012Validator

    from harness.web_extract.self_hosted import project_crawl4ai_native

    names = ["price", "error"] if requested_error else ["price"]
    schema = {"type": "object", "properties": {"price": {"type": "number"}}, "anyOf": [
        {"properties": {"price": {"type": "number"}}, "propertyNames": {"enum": names},
         "minProperties": len(names)},
        {"const": {"price": 999}},
    ]}
    record = {"price": "bad", "error": flag}
    answer = project_crawl4ai_native([record], schema)
    assert answer == (record if requested_error else {"price": "bad"})
    assert Draft202012Validator(schema).is_valid(answer) is False


@pytest.mark.parametrize("flag", [False, True])
def test_required_flags_survive_an_existing_property_count_failure(flag):
    from jsonschema import Draft202012Validator

    from harness.web_extract.self_hosted import project_crawl4ai_native

    schema = {"type": "object", "properties": {"price": {"type": "number"}},
              "propertyNames": {"enum": ["price", "error", "other"]}, "minProperties": 3}
    record = {"price": "bad", "error": flag}
    assert project_crawl4ai_native([record], schema) == record
    assert Draft202012Validator(schema).is_valid(record) is False


@pytest.mark.parametrize("keyword", ["extends", "type"])
@pytest.mark.parametrize("array", [False, True])
def test_draft3_schema_composition_preserves_optional_answer_fields(keyword, array):
    from harness.web_extract.self_hosted import project_crawl4ai_native

    branch = {"properties": {"error": {"type": "boolean"}}}
    schema = {"$schema": "http://json-schema.org/draft-03/schema#",
              "properties": {"title": {}}, keyword: [branch] if array else branch}
    record = {"title": "example", "error": False}
    assert project_crawl4ai_native([record], schema) == record


def test_logical_answer_field_detection_never_retrieves_external_schemas():
    from unittest.mock import patch

    from harness.web_extract.self_hosted import project_crawl4ai_native

    schema = {"type": "object", "properties": {"title": {}},
              "not": {"$ref": "http://127.0.0.1:9/private-schema"}}
    record = {"title": "example", "error": False}
    with patch("socket.getaddrinfo", side_effect=OSError("network forbidden")) as lookup:
        assert project_crawl4ai_native([record], schema) == record
    lookup.assert_not_called()


@pytest.mark.parametrize("name,value", [("tags", ["error"]), ("content", "example"), ("index", 0)])
def test_indirectly_required_tagged_fields_are_not_sdk_errors(name, value):
    from harness.web_extract.self_hosted import project_crawl4ai_native

    schema = {"type": "object", "properties": {"title": {"type": "string"}},
              "not": {"not": {"required": [name]}}}
    record = {"tags": ["error"], "content": "example", "index": 0, "error": False}
    assert project_crawl4ai_native([record], schema) == {k: v for k, v in record.items()
                                                       if k != "error"}


@pytest.mark.parametrize("dialect", ["http://json-schema.org/draft-04/schema#",
                                    "https://json-schema.org/draft/2020-12/schema"])
@pytest.mark.parametrize("name,value", [("error", False), ("error", True),
                                        ("tags", ["error"]), ("content", "example")])
def test_optional_fields_survive_equivalent_double_negation(dialect, name, value):
    from harness.web_extract.self_hosted import project_crawl4ai_native

    schema = {"$schema": dialect, "type": "object",
              "properties": {"title": {}},
              "not": {"not": {"properties": {name: {}}}}}
    record = {"title": "example", name: value}
    assert project_crawl4ai_native([record], schema) == record
