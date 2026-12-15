"""Public HTTP transport preserves binary uploads and existing JSON requests."""

import json
import threading
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock

import pytest

from harness import http_client


@pytest.fixture
def endpoint():
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            received.append((dict(self.headers), self.path.encode()))
            self.send_response(200)
            self.end_headers()

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            received.append((dict(self.headers), raw))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    yield f"http://127.0.0.1:{server.server_port}/upload", received
    server.shutdown()
    worker.join()
    server.server_close()


def test_binary_upload_arrives_unchanged_with_its_content_type(endpoint):
    url, received = endpoint
    raw = "<html>中文</html>".encode() + b"\r\n\x00\xff"
    response = http_client.request(
        url,
        method="POST",
        body=raw,
        headers={"Content-Type": "multipart/form-data; boundary=fixture"},
    )
    assert response.json() == {"ok": True}
    assert received[0][1] == raw
    assert received[0][0]["Content-Type"] == "multipart/form-data; boundary=fixture"


def test_json_request_contract_is_unchanged(endpoint):
    url, received = endpoint
    value = {"text": "中文", "list": [1, None]}
    assert http_client.request(url, method="POST", json_body=value).status == 200
    assert json.loads(received[0][1]) == value
    assert received[0][0]["Content-Type"] == "application/json"


def test_native_json_request_preserves_exact_schema_numbers(endpoint):
    url, received = endpoint
    exact = Decimal('1.0000000000000001')
    value = {"schema": {"properties": {"amount": {"type": "number", "minimum": exact}}}}
    assert http_client.request(url, method="POST", json_body=value).status == 200
    assert json.loads(received[0][1], parse_float=Decimal) == value
    assert b'"minimum": 1.0000000000000001' in received[0][1]


def test_unicode_url_path_is_encoded_without_reencoding_existing_escapes(endpoint):
    url, received = endpoint
    response = http_client.request(url + "/管理者/%E4%B8%8A%E6%B5%B7?q=中文")
    assert response.status == 200
    assert received[0][1] == (
        b"/upload/%E7%AE%A1%E7%90%86%E8%80%85/"
        b"%E4%B8%8A%E6%B5%B7?q=%E4%B8%AD%E6%96%87"
    )


def test_empty_query_delimiter_reaches_the_server_unchanged(endpoint):
    url, received = endpoint
    assert http_client.request(url + "/resource?").status == 200
    assert received[0][1] == b"/upload/resource?"


@pytest.mark.parametrize(
    "body,json_body,error", [(b"bytes", {}, ValueError), ("text", None, TypeError)]
)
def test_invalid_body_configuration_never_opens_a_connection(monkeypatch, body, json_body, error):
    opener = Mock(side_effect=AssertionError("must not connect"))
    monkeypatch.setattr(http_client.urllib.request, "build_opener", opener)
    with pytest.raises(error):
        http_client.request("https://api.example/upload", body=body, json_body=json_body)
    opener.assert_not_called()


def test_incomplete_response_is_a_collection_error(endpoint):
    url, _ = endpoint
    with pytest.raises(http_client.ResponseTooLarge, match="max_bytes"):
        http_client.request(url, method="POST", body=b"test", max_bytes=3)
