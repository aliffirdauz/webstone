from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from email.message import Message
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

from harness.call_diagnostics import emit
from harness.record_io import json_dumps
from lexbench_webfetch.paths import validate_http_url


class ResponseTooLarge(ValueError):
    """The collector could not retain a complete response within its budget."""


@dataclass
class HttpResponse:
    status: int
    url: str
    headers: dict[str, str]
    body: bytes
    dns_metadata: dict[str, Any] = field(default_factory=dict)

    def text(self) -> str:
        content_type = self.headers.get("content-type", "")
        header = Message()
        header["content-type"] = content_type
        charset = header.get_content_charset() or "utf-8"
        try:
            return self.body.decode(charset, errors="replace")
        except (LookupError, ValueError):
            return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.text())


class HttpOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_http_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _request_url(url: str) -> str:
    """Encode an HTTP IRI for urllib without changing existing URL escapes."""
    parsed = urlsplit(url)
    authority = parsed.netloc
    if not authority.isascii():
        host = parsed.hostname.encode("idna").decode("ascii")
        if ":" in host:
            host = f"[{host}]"
        userinfo = parsed.netloc.rsplit("@", 1)[0] if "@" in parsed.netloc else ""
        authority = (
            (quote(userinfo, safe=":!$&'()*+,;=%-._~") + "@") if userinfo else ""
        ) + host
        if parsed.port is not None:
            authority += f":{parsed.port}"
    encoded = urlunsplit(
        (
            parsed.scheme,
            authority,
            quote(parsed.path, safe="/:@!$&'()*+,;=-._~%"),
            quote(parsed.query, safe="/?:@!$&'()*+,;=-._~%[]"),
            quote(parsed.fragment, safe="/?:@!$&'()*+,;=-._~%[]"),
        )
    )
    if not parsed.query and url.split("#", 1)[0].endswith("?"):
        head, separator, fragment = encoded.partition("#")
        encoded = head + "?" + (separator + fragment if separator else "")
    return encoded


def inner_timeout_budget(outer_timeout: float, *, native_default: bool = False) -> float:
    """Keep ordinary calls inside the deadline; native cohorts use the full budget."""
    if not math.isfinite(outer_timeout) or outer_timeout <= 0:
        raise ValueError("outer timeout must be positive and finite")
    if native_default:
        return outer_timeout
    reserve = max(1.0, min(5.0, outer_timeout * 0.1))
    return outer_timeout / 2 if reserve >= outer_timeout else outer_timeout - reserve


def request(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    json_body: Any = None,
    body: bytes | None = None,
    timeout: float = 30,
    max_bytes: int = 10_000_000,
    allow_redirects: bool = True,
) -> HttpResponse:
    validate_http_url(url)
    if body is not None and json_body is not None:
        raise ValueError("Specify either body or json_body, not both")
    if body is not None and not isinstance(body, bytes):
        raise TypeError("Raw HTTP body must be bytes")
    data = body
    final_headers = {"User-Agent": "webstone/0.1", **(headers or {})}
    if json_body is not None:
        data = json_dumps(json_body).encode("utf-8")
        final_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(
        _request_url(url), data=data, headers=final_headers, method=method
    )
    emit(
        "http_request_started", url=url, method=method, headers=final_headers,
        json_body=json_body, timeout=timeout,
    )
    started = time.monotonic()
    phase = "connect_or_headers"
    response = None
    try:
        try:
            handler = HttpOnlyRedirectHandler() if allow_redirects else NoRedirectHandler()
            response = urllib.request.build_opener(handler).open(req, timeout=timeout)
        except urllib.error.HTTPError as error:
            response = error
        emit("http_headers_received", status=response.status, url=response.geturl(),
             headers=dict(response.headers.items()),
             elapsed_ms=round((time.monotonic() - started) * 1000, 2))
        phase = "body"
        body = response.read(max_bytes + 1)
        if len(body) > max_bytes:
            raise ResponseTooLarge(f"response exceeded max_bytes={max_bytes}")
        emit(
            "http_response_received",
            status=response.status,
            url=response.geturl(),
            headers=dict(response.headers.items()),
            body_bytes=len(body),
            body=body.decode("utf-8", "replace"),
        )
        return HttpResponse(
            status=response.status,
            url=response.geturl(),
            headers={key.lower(): value for key, value in response.headers.items()},
            body=body,
        )
    except Exception as error:
        emit("http_request_failed", url=url, phase=phase,
             error_type=type(error).__name__, message=str(error),
             elapsed_ms=round((time.monotonic() - started) * 1000, 2))
        raise
    finally:
        if response is not None:
            response.close()
