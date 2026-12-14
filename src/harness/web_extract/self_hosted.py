"""Native open-source extraction workers and a small authenticated HTTP boundary."""

import asyncio
import contextlib
import fcntl
import hashlib
import hmac
import importlib.metadata
import importlib.util
import json
import os
import re
import resource
import signal
import stat
import subprocess
import sys
import sysconfig
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache, lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from harness.adapters import Registry
from harness.benchmark_execution import validate_capacity
from harness.record_io import optional_file_sha256


def _no_change(identity):
    return None


@dataclass(frozen=True)
class Engine:
    """One native open-source extractor behind this boundary.

    ``extract(value)`` returns ``(data, native)``; ``identity`` adds engine-specific
    local runtime fields and ``attest`` verifies a remote backend into the
    identity; ``failure(native)`` returns ``(http_status, machine errors)``;
    ``unavailable()`` names a missing deployment setting, or returns ``None``.
    """

    version: Callable[[], str]
    extract: Callable[[dict], tuple]
    identity: Callable[[dict], None] = _no_change
    attest: Callable[[dict], None] = _no_change
    failure: Callable[[dict], tuple] = lambda native: (None, [])
    unavailable: Callable[[], str | None] = lambda: None
    project_record: Callable[[object, dict], dict | None] | None = None


# Engines register below, after their extraction functions.
ENGINES: Registry[Engine] = Registry("extraction engine")
KEEPALIVE_SECONDS = 5
IDENTITY_TIMEOUT_SECONDS = 5
HOST_BOOT_ID_PATH = Path("/proc/sys/kernel/random/boot_id")
ADMISSION_DIRECTORY = Path(tempfile.gettempdir()) / "webstone-extraction-admission"


def worker_capacity():
    return validate_capacity(int(os.environ.get("EXTRACTION_MAX_WORKERS", "1")))


def acquire_worker_slot(capacity):
    """Share one container budget across requests and ASGI worker processes."""
    if ADMISSION_DIRECTORY.is_symlink():
        raise ValueError("Extraction admission directory must not be a symlink")
    ADMISSION_DIRECTORY.mkdir(mode=0o700, parents=True, exist_ok=True)
    for number in range(capacity):
        descriptor = os.open(ADMISSION_DIRECTORY / str(number),
                             os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        lease = os.fdopen(descriptor, "a", encoding="utf-8")
        try:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return lease
        except BlockingIOError:
            lease.close()
    return None


def validate_input(value):
    """Restrict collection to the declared immutable snapshot origins."""
    from jsonschema import SchemaError, validators

    if not isinstance(value, dict) or not isinstance(value.get("url"), str):
        raise ValueError("Request must be an object with a string URL")
    parsed = urlsplit(value["url"])
    origins = {
        s.strip().rstrip("/")
        for s in os.environ.get("SNAPSHOT_ORIGINS", "").split(",")
        if s.strip()
    }
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if parsed.scheme != "https" or parsed.username or parsed.password or origin not in origins:
        raise ValueError("URL must use a configured HTTPS snapshot origin")
    schema = value.get("schema")
    if (
        not isinstance(schema, dict)
        or schema.get("type") != "object"
        or not isinstance(schema.get("properties"), dict)
        or not schema["properties"]
    ):
        raise ValueError("An object JSON Schema with properties is required")
    try:
        validators.validator_for(schema).check_schema(schema)
    except SchemaError as exc:
        raise ValueError("Invalid JSON Schema") from exc
    if "instruction" in value and not isinstance(value["instruction"], str):
        raise ValueError("Instruction must be a string")
    if value.get("engine") not in ENGINES:
        raise ValueError("Unknown extraction engine")
    unavailable = ENGINES.get(value["engine"]).unavailable()
    if unavailable:
        raise ValueError(unavailable)
    if value.get("expected_runtime") != runtime_identity(value["engine"]):
        raise ValueError("Runtime differs from the frozen extraction configuration")
    return value


_ENVIRONMENT_FILE_HASHES = {}
_ENVIRONMENT_CACHE_RECEIPT = None


def cached_browser_sha256(path):
    info = path.stat()
    signature = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    cached = _ENVIRONMENT_FILE_HASHES.get(path)
    if os.name != "nt" and cached and cached[0] == signature:
        return cached[1]
    with path.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    after = path.stat()
    if signature != (after.st_dev, after.st_ino, after.st_size,
                     after.st_mtime_ns, after.st_ctime_ns):
        raise ValueError("Native browser changed during hashing")
    _ENVIRONMENT_FILE_HASHES[path] = (signature, checksum)
    return checksum


def installed_environment_sha256():
    """Bind installed source, native libraries, package data and bytecode."""
    global _ENVIRONMENT_FILE_HASHES
    roots = sorted({Path(sysconfig.get_paths()[key]).resolve() for key in ("purelib", "platlib")})
    observed = {}
    result = hashlib.sha256()
    for index, root in enumerate(roots):
        prefix_length = len(root.as_posix().rstrip("/") + "/")
        for directory, directories, names in os.walk(root):
            directories[:] = sorted(directories)
            for name in (*directories, *sorted(names)):
                path = Path(directory) / name
                info = path.lstat()
                if stat.S_ISLNK(info.st_mode):
                    raise ValueError("Installed extraction environment contains a symlink")
                if stat.S_ISDIR(info.st_mode):
                    continue
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError("Installed extraction environment requires regular files")
                signature = (info.st_dev, info.st_ino, info.st_size,
                             info.st_mtime_ns, info.st_ctime_ns)
                cached = _ENVIRONMENT_FILE_HASHES.get(path)
                if os.name != "nt" and cached and cached[0] == signature:
                    checksum = cached[1]
                else:
                    with path.open("rb") as stream:
                        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
                    after = path.stat()
                    if signature != (after.st_dev, after.st_ino, after.st_size,
                                     after.st_mtime_ns, after.st_ctime_ns):
                        raise ValueError("Installed extraction environment changed during hashing")
                observed[path] = (signature, checksum)
                result.update(json.dumps((index, path.as_posix()[prefix_length:], checksum))
                              .encode("utf-8") + b"\n")
    if os.environ.get("CHROME_PATH"):
        browser = Path(os.environ["CHROME_PATH"]).resolve()
        if browser in _ENVIRONMENT_FILE_HASHES:
            observed.setdefault(browser, _ENVIRONMENT_FILE_HASHES[browser])
    _ENVIRONMENT_FILE_HASHES = observed
    return result.hexdigest()


@lru_cache(maxsize=4)
def browser_version(executable, _file_identity):
    """Avoid a second version subprocess for the same native browser file."""
    return subprocess.check_output([executable, "--version"], text=True, timeout=5).strip()


def host_boot_sha256():
    """Identify a controlled Linux host generation without exposing its raw boot ID."""
    return optional_file_sha256(HOST_BOOT_ID_PATH)


@cache
def local_runtime_identity(engine):
    base = urlsplit(os.environ["EXTRACTION_MODEL_BASE"])
    if (
        base.scheme not in ("http", "https")
        or not base.netloc
        or base.username is not None
        or base.password is not None
        or base.query
        or base.fragment
    ):
        raise ValueError("Model base URL must not contain credentials, query or fragment")
    identity = {
        "engine": engine,
        "version": ENGINES.get(engine).version(),
        "model": os.environ["EXTRACTION_MODEL"],
        "model_base": os.environ["EXTRACTION_MODEL_BASE"],
        "model_context_tokens": int(os.environ.get("EXTRACTION_MODEL_CONTEXT_TOKENS", "128000")),
        "implementation": "native-open-source/1",
        "json_keepalive": True,
        "implementation_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "environment_sha256": (_ENVIRONMENT_CACHE_RECEIPT or {}).get("environment_sha256")
        or installed_environment_sha256(),
        "environment_binding": "installed-files/1",
        "bytecode_cache": "precompiled-installed-files",
        "host_boot_sha256": host_boot_sha256(),
        "service_worker_capacity": worker_capacity(),
        "native_thread_limits": {
            key: os.environ.get(key) for key in (
                "OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"
            )
        },
        "container_limits": {
            name: path.read_text(encoding="utf-8").strip() if path.is_file() else None
            for name, path in (("cpu", Path("/sys/fs/cgroup/cpu.max")),
                               ("memory", Path("/sys/fs/cgroup/memory.max")))
        },
    }
    ENGINES.get(engine).identity(identity)
    return identity


def worker_environment():
    """Read prepared bytecode without creating or redirecting runtime cache files."""
    return {
        **{k: v for k, v in os.environ.items() if k != "PYTHONPYCACHEPREFIX"},
        "PYTHONDONTWRITEBYTECODE": "1",
    }


_BACKEND_AUTH_ENVS = frozenset({"WEBEXTRACT_JEV_API_KEY"})
_BACKEND_RESPONSE_LIMIT = 1_048_576
_BACKEND_DIAGNOSTIC_LIMIT = 6_000


def _backend_session():
    import requests

    class BackendSession(requests.Session):
        def get_redirect_target(self, response):
            # Requests can drain a redirect body while preparing Response.next.
            # This session leaves all bodies to the bounded reader.
            return None

    return BackendSession()


def _read_backend_body(response):
    """Read a decoded response within the byte budget, or return None if it exceeds it."""
    body = bytearray()
    for chunk in response.iter_content(chunk_size=8192):
        if len(body) + len(chunk) > _BACKEND_RESPONSE_LIMIT:
            return None
        body.extend(chunk)
    return body


def backend_identity(url, *, auth_env=None):
    """Bound DNS, response delivery and JSON parsing even in an ASGI thread."""
    import requests

    command = [sys.executable, "-m", "harness.web_extract.self_hosted", "--backend-identity", url]
    if auth_env is not None:
        if auth_env not in _BACKEND_AUTH_ENVS:
            raise ValueError("Unsupported backend auth environment variable")
        command.extend(["--backend-auth-env", auth_env])
    try:
        completed = subprocess.run(
            command,
            capture_output=True, text=True, timeout=IDENTITY_TIMEOUT_SECONDS,
            env=worker_environment(),
        )
    except subprocess.TimeoutExpired as exc:
        raise requests.Timeout("Backend identity deadline exceeded") from exc
    if completed.returncode:
        raise requests.ConnectionError("Backend identity request failed")
    envelope = json.loads(completed.stdout)
    if envelope["status"] >= 400:
        raise requests.HTTPError("Backend identity returned HTTP " + str(envelope["status"]))
    return envelope["body"]


def fetch_backend_identity(url, *, auth_env=None):
    """Run only inside the deadline-owned HTTP subprocess."""
    headers = {}
    if auth_env is not None:
        if auth_env not in _BACKEND_AUTH_ENVS:
            raise ValueError("Unsupported backend auth environment variable")
        token = os.environ.get(auth_env, "").strip()
        if token:
            headers["Authorization"] = "Bearer " + token
    with (
        _backend_session() as session,
        session.get(
            url, headers=headers, timeout=5, allow_redirects=False, stream=True
        ) as response,
    ):
        if response.status_code >= 400:
            return {"status": response.status_code, "body": None}
        raw = _read_backend_body(response)
        if raw is None:
            raise ValueError("Backend identity response exceeds one MiB")
        return {"status": response.status_code, "body": json.loads(raw)}


def runtime_identity(engine):
    identity = dict(local_runtime_identity(engine))
    ENGINES.get(engine).attest(identity)
    return identity


def extraction_model(schema):
    """Carry the original JSON Schema through a Pydantic-shaped SDK interface.

    SDKs receive the exact schema. Returned JSON is preserved without coercion,
    field filtering or conversion of unique arrays to Python sets. The independent
    scorer validates the original task schema after the complete method cohort.
    """
    from copy import deepcopy
    from typing import Any

    from pydantic import RootModel

    frozen_schema = deepcopy(schema)

    class ExtractedJSON(RootModel[Any]):
        @classmethod
        def model_json_schema(cls, *args, **kwargs):
            return deepcopy(frozen_schema)

    return ExtractedJSON


def schema_requested_fields(schema, fields):
    """Find root answer fields with the library's inherited dialect and resource scopes."""
    from jsonschema import Draft3Validator, Draft4Validator, Draft6Validator, Draft7Validator
    from jsonschema.validators import validator_for
    from referencing import Registry, Resource
    from referencing.exceptions import Unresolvable
    from referencing.jsonschema import DRAFT202012, specification_with

    root_validator = validator_for(schema)
    resource = Resource.from_contents(schema, default_specification=DRAFT202012)
    registry = Registry().with_resource("urn:webstone:answer", resource)
    resources = {}

    def remember(child, inherited):
        if id(child.contents) in resources:
            return
        validator = validator_for(child.contents, default=inherited)
        resources[id(child.contents)] = child, validator
        # referencing's Draft 3 walker assumes extends is an array, although
        # the dialect also accepts one schema. Normalize only the walker view.
        walker = child
        if validator is Draft3Validator and isinstance(child.contents.get("extends"), dict):
            walker = Resource.from_contents(
                {**child.contents, "extends": [child.contents["extends"]]},
                default_specification=specification_with("http://json-schema.org/draft-03/schema#"),
            )
        for nested in walker.subresources():
            remember(nested, validator)

    remember(resource, root_validator)
    requested, visited = set(), set()

    def visit(node, current, inherited=root_validator, *, scoped=False):
        if not isinstance(node, dict) or id(node) in visited:
            return
        visited.add(id(node))
        if id(node) not in resources:
            # A JSON pointer may target a schema under an extension keyword.
            enclosing = current.lookup("#").contents
            validator = resources.get(id(enclosing), (None, inherited))[1]
            validator = validator_for(node, default=validator)
            meta = validator.META_SCHEMA
            specification = specification_with(meta.get("$id", meta.get("id")))
            remember(Resource.from_contents(node, default_specification=specification), validator)
        child, validator = resources[id(node)]
        supported = validator.VALIDATORS
        if not scoped:
            current = current.in_subresource(child)
        if "$ref" in node and validator in (
                Draft3Validator, Draft4Validator, Draft6Validator, Draft7Validator):
            node = {"$ref": node["$ref"]}
        requested.update(node.get("properties", {}))
        if isinstance(node.get("required"), list):
            requested.update(node["required"])
        candidates = node.get("enum", [])
        if "const" in supported:
            candidates = [node.get("const"), *candidates]
        for candidate in candidates:
            if isinstance(candidate, dict):
                requested.update(candidate)
        requested.update(name for name in fields
                         if any(re.search(pattern, name)
                                for pattern in node.get("patternProperties", {})))
        for key in ("$ref", "$dynamicRef"):
            if key in node and key in supported:
                try:
                    resolved = current.lookup(node[key])
                except Unresolvable:
                    requested.update(fields)
                else:
                    visit(resolved.contents, resolved.resolver, validator, scoped=True)
        for key in ("allOf", "anyOf", "oneOf", "extends", "type"):
            if key in supported:
                branches = node.get(key, [])
                if isinstance(branches, dict):
                    branches = [branches]
                if isinstance(branches, list):
                    for branch in branches:
                        visit(branch, current, validator)
        negative = node.get("not")
        if ("not" in supported and isinstance(negative, dict)
                and set(negative) & supported.keys() == {"not"}):
            # not(not(A)) has A's field declarations, including optional ones.
            negative_resource = resources[id(negative)][0]
            visit(negative["not"], current.in_subresource(negative_resource), validator)
        if "if" in supported and "if" in node:
            for key in ("if", "then", "else"):
                visit(node.get(key), current, validator)
        for key in ("dependentRequired", "dependencies", "dependentSchemas"):
            if key not in supported:
                continue
            dependencies = node.get(key, {})
            requested.update(dependencies)
            for branch in dependencies.values():
                if isinstance(branch, list):
                    requested.update(branch)
                elif isinstance(branch, str):
                    requested.add(branch)
                else:
                    visit(branch, current, validator)

    visit(schema, registry.resolver("urn:webstone:answer"))
    candidates = fields.keys() & {"error", "tags", "content", "index"} - requested
    if candidates:
        # Indirect logical constraints can require a field without naming it in properties.
        validator = root_validator(schema, registry=registry)
        def violations(value):
            pending = list(validator.iter_errors(value))
            found = Counter()
            while pending:
                error = pending.pop()
                count = (len(error.instance) if error.validator == "minProperties"
                         and isinstance(error.instance, dict) else None)
                signature = (tuple(error.absolute_path), tuple(error.absolute_schema_path),
                             error.validator, repr(error.validator_value), count)
                found[signature] += 1
                pending.extend(error.context)
            return found

        try:
            original = violations(fields)
            for name in candidates:
                without_field = {key: value for key, value in fields.items() if key != name}
                if violations(without_field) - original:
                    requested.add(name)
        except Unresolvable:
            requested.update(candidates)
    return requested


def project_crawl4ai_native(native, schema):
    """Unwrap one native record without hiding unexpected answer fields.

    Crawl4AI 0.9.5 writes ``error=False`` into parsed records itself. Only
    remove that SDK flag when the task does not request a field named error.
    The schema prompt does not prescribe index/tags/content metadata, so those
    fields must remain visible to the independent schema validator.
    """
    item = native[0] if isinstance(native, list) and len(native) == 1 else native
    if not isinstance(item, dict):
        return None
    requested = schema_requested_fields(schema, item)
    if "error" not in requested and item.get("error") is True:
        return None
    if (item.get("tags") == ["error"]
            and set(item) <= {"index", "error", "tags", "content"}
            and not (item.keys() & requested)):
        return None
    data = dict(item)
    if "error" not in requested and data.get("error") is False:
        del data["error"]
    return data


async def crawl(value):
    from crawl4ai import AsyncWebCrawler, CacheMode, CrawlerRunConfig, LLMConfig
    from crawl4ai.extraction_strategy import LLMExtractionStrategy

    chunking = os.environ.get("CRAWL4AI_APPLY_CHUNKING")
    if chunking not in (None, "true", "false"):
        raise ValueError("CRAWL4AI_APPLY_CHUNKING must be true or false")
    strategy = LLMExtractionStrategy(
        llm_config=LLMConfig(
            provider="openai/" + os.environ["EXTRACTION_MODEL"],
            api_token=os.environ["EXTRACTION_MODEL_API_KEY"],
            base_url=os.environ["EXTRACTION_MODEL_BASE"],
        ),
        schema=value["schema"],
        instruction=value.get("instruction", "Extract the requested fields of the main record."),
        extraction_type="schema",
        **({"apply_chunking": chunking == "true"} if chunking is not None else {}),
        input_format="markdown",
        force_json_response=False,
    )
    async with AsyncWebCrawler() as crawler:
        result = await crawler.arun(
            value["url"],
            config=CrawlerRunConfig(cache_mode=CacheMode.BYPASS, extraction_strategy=strategy),
        )
    # Keep the page status separate from the SDK's structured output.
    evidence = {"extracted_content": result.extracted_content, "usage": vars(strategy.total_usage)}
    if not result.success:
        evidence["error"] = result.error_message
    try:
        native = json.loads(result.extracted_content)
    except (ValueError, TypeError) as exc:
        evidence.setdefault("error", str(exc))
        return None, evidence
    evidence["extracted_content"] = native
    return project_crawl4ai_native(native, value["schema"]), evidence


def graph(value):
    import requests
    from langchain_openai import ChatOpenAI
    from scrapegraphai.graphs import SmartScraperGraph

    model = ChatOpenAI(
        model=os.environ["EXTRACTION_MODEL"],
        api_key=os.environ["EXTRACTION_MODEL_API_KEY"],
        base_url=os.environ["EXTRACTION_MODEL_BASE"],
    )
    input_mode = os.environ.get("SCRAPEGRAPH_INPUT_MODE", "html")
    if input_mode not in {"html", "url"}:
        raise ValueError("SCRAPEGRAPH_INPUT_MODE must be html or url")
    source = value["url"]
    evidence = {"input_url": source}
    if input_mode == "html":
        response = requests.get(
            value["url"],
            headers={"User-Agent": "Mozilla/5.0 Webstone-Snapshot/1.0"},
            timeout=30,
            allow_redirects=False,
        )
        if response.status_code != 200:
            raise ValueError(f"Snapshot returned HTTP {response.status_code}")
        source = response.content.decode("utf-8")
        evidence = {"input_html_sha256": hashlib.sha256(response.content).hexdigest()}
    extractor = SmartScraperGraph(
        prompt=value.get("instruction", "Extract the requested fields of the main record."),
        source=source,
        schema=extraction_model(value["schema"]),
        config={
            "llm": {
                "model_instance": model,
                "model_tokens": int(os.environ.get("EXTRACTION_MODEL_CONTEXT_TOKENS", "128000")),
            },
            "verbose": False,
            "headless": True,
            "reattempt": False,
            "loader_kwargs": {
                **(
                    {"executable_path": os.environ["CHROME_PATH"]}
                    if os.environ.get("CHROME_PATH")
                    else {}
                ),
            },
        },
    )
    result = extractor.run()
    return result, {
        "answer": result,
        "execution": extractor.get_execution_info(),
        **evidence,
    }


def stagehand_model_options(params):
    """Forward SDK choices without imposing harness generation defaults."""
    result = {}
    if params.temperature is not None:
        result["temperature"] = params.temperature
    if params.stop_sequences is not None:
        result["stop"] = params.stop_sequences
    return result


@contextlib.contextmanager
def _native_phase(phase, receipt):
    """Retain failure phase without replacing the SDK exception or answer."""
    try:
        yield
    except Exception as error:
        if not hasattr(error, "webstone_native_context"):
            with contextlib.suppress(AttributeError, TypeError):
                error.webstone_native_context = {"phase": phase, **receipt}
        raise


async def stagehand_extract(value):
    phase_started = time.monotonic()
    from openai import AsyncOpenAI
    from stagehand import (
        LLMStructuredGenerateParams,
        LLMStructuredGenerateResult,
        Stagehand,
        local_browser,
    )

    timings = {"sdk_import_seconds": time.monotonic() - phase_started}
    calls = []
    async with AsyncOpenAI(
        api_key=os.environ["EXTRACTION_MODEL_API_KEY"],
        base_url=os.environ["EXTRACTION_MODEL_BASE"],
    ) as client:

        async def generate(params):
            if not isinstance(params, LLMStructuredGenerateParams):
                raise TypeError("Extraction requires native structured generation")
            schema = params.response_format.schema_.model_dump(mode="json")
            messages = [
                {
                    "role": "system",
                    "content": (params.system_prompt or "")
                    + "\nReturn JSON matching this schema:\n"
                    + json.dumps(schema),
                }
            ]
            for message in params.messages:
                content = message.model_dump(mode="json")["content"]
                blocks = content if isinstance(content, list) else [content]
                if any(b.get("type") != "text" for b in blocks):
                    raise TypeError("This extraction configuration supports text only")
                messages.append(
                    {"role": message.role.value, "content": "\n".join(b["text"] for b in blocks)}
                )
            call = {"request": {"model": os.environ["EXTRACTION_MODEL"],
                                "messages": messages, "schema": schema,
                                "response_format": {"type": "json_object"},
                                **stagehand_model_options(params)}}
            calls.append(call)
            response = await client.chat.completions.create(
                **{key: item for key, item in call["request"].items() if key != "schema"}
            )
            call["response"] = response.model_dump(mode="json")
            text = response.choices[0].message.content
            return LLMStructuredGenerateResult.model_validate(
                {
                    "role": "assistant",
                    "content": {"type": "text", "text": text},
                    "output_format": "json_schema",
                    "structured_content": json.loads(text),
                    "stop_reason": response.choices[0].finish_reason,
                    "usage": {
                        "input_tokens": response.usage.prompt_tokens,
                        "output_tokens": response.usage.completion_tokens,
                        "total_tokens": response.usage.total_tokens,
                    }
                    if response.usage
                    else None,
                }
            )

        phase_started = time.monotonic()
        browser = await local_browser.launch(
            headless=True,
            chromium_sandbox=False,
            **(
                {"executable_path": os.environ["CHROME_PATH"]}
                if os.environ.get("CHROME_PATH")
                else {}
            ),
        )
        timings["browser_launch_seconds"] = time.monotonic() - phase_started
        try:
            phase_started = time.monotonic()
            extractor = await Stagehand.create(browser=browser, model=generate, cache=False)
            timings["session_setup_seconds"] = time.monotonic() - phase_started
            try:
                page = (await browser.context.pages())[0]
                phase_started = time.monotonic()
                with _native_phase("navigation", {"model_calls": calls}):
                    await page.goto(value["url"])
                timings["navigation_seconds"] = time.monotonic() - phase_started
                phase_started = time.monotonic()
                with _native_phase("extraction", {"model_calls": calls}):
                    result = await extractor.extract(
                        value.get("instruction", "Extract the fields of the main record."),
                        extraction_model(value["schema"]),
                    )
                timings["extraction_seconds"] = time.monotonic() - phase_started
                return result.data.model_dump(mode="json"), {
                    "extract": result.model_dump(mode="json"),
                    "model_calls": calls,
                    "timings": timings,
                }
            except Exception as error:
                return None, {"error": str(error), "error_type": type(error).__name__,
                              "model_calls": calls, "timings": timings,
                              **getattr(error, "webstone_native_context", {})}
            finally:
                with _native_phase("extractor_close", {"model_calls": calls}):
                    await extractor.close()
        finally:
            with _native_phase("browser_close", {"model_calls": calls}):
                await browser.close()


def firecrawl_extract(value):
    import requests

    response = requests.post(
        os.environ["FIRECRAWL_BACKEND_URL"].rstrip("/") + "/v2/scrape",
        json={
            "url": value["url"],
            "formats": [
                {
                    "type": "json",
                    "schema": value["schema"],
                    "prompt": value.get("instruction", "Extract the fields defined by the schema."),
                }
            ],
            "onlyMainContent": False,
            "maxAge": 0,
        },
        allow_redirects=False,
    )
    try:
        native = response.json()
    except ValueError:
        return None, {"http_status": response.status_code, "response_text": response.text}
    if response.status_code != 200 or native.get("success") is not True:
        return None, {"http_status": response.status_code, "response": native}
    return native.get("data", {}).get("json"), native


@lru_cache(maxsize=4)
def playwright_browser_executable(browser="chromium-headless-shell"):
    """Resolve the locked browser with Playwright's own installation planner."""
    output = subprocess.check_output(
        [sys.executable, "-m", "playwright", "install", "--dry-run", browser],
        text=True, timeout=IDENTITY_TIMEOUT_SECONDS,
    )
    locations = [line.split("Install location:", 1)[1].strip()
                 for line in output.splitlines() if "Install location:" in line]
    if not locations:
        raise ValueError("Playwright did not identify its browser installation")
    names = {"chrome-headless-shell", "headless_shell", "chrome-headless-shell.exe"}
    candidates = [path for path in Path(locations[0]).rglob("*")
                  if path.name in names and path.is_file()]
    if len(candidates) != 1:
        raise ValueError("Playwright headless browser is missing or ambiguous")
    return candidates[0].resolve()


def crawl4ai_identity(identity):
    chunking = os.environ.get("CRAWL4AI_APPLY_CHUNKING")
    if chunking not in (None, "true", "false"):
        raise ValueError("CRAWL4AI_APPLY_CHUNKING must be true or false")
    identity.update(
        llm_output_protocol="xml_blocks", apply_chunking=chunking,
        browser_sha256=cached_browser_sha256(playwright_browser_executable()),
    )


def scrapegraph_identity(identity):
    mode = os.environ.get("SCRAPEGRAPH_INPUT_MODE", "html")
    identity["native_input"] = mode
    if mode == "url":
        executable = (Path(os.environ["CHROME_PATH"]).resolve()
                      if os.environ.get("CHROME_PATH") else playwright_browser_executable())
        identity["browser_sha256"] = cached_browser_sha256(executable)


def stagehand_identity(identity):
    executable = Path(os.environ["CHROME_PATH"]).resolve()
    with executable.open("rb") as stream:
        if stream.read(2) == b"#!":
            raise ValueError("CHROME_PATH must name the native browser, not a launcher script")
    identity["browser_sha256"] = cached_browser_sha256(executable)
    identity_stat = executable.stat()
    identity["browser_version"] = browser_version(
        str(executable),
        (identity_stat.st_ino, identity_stat.st_size, identity_stat.st_mtime_ns)
    )


def firecrawl_attestation(identity):
    endpoint = urlsplit(os.environ["FIRECRAWL_BACKEND_URL"])
    attestation = urlsplit(os.environ["FIRECRAWL_IDENTITY_URL"])
    if (
        any(url.scheme not in ("http", "https") or not url.hostname
            or url.username is not None or url.password is not None or url.query or url.fragment
            for url in (endpoint, attestation))
        or endpoint.scheme != attestation.scheme or endpoint.hostname != attestation.hostname
        or endpoint.path not in ("", "/") or attestation.path != "/identity"
    ):
        raise ValueError("Firecrawl backend endpoint and identity differ")
    backend = backend_identity(os.environ["FIRECRAWL_IDENTITY_URL"])
    if not isinstance(backend, dict) or backend.get("schema") != "firecrawl-runtime/2":
        raise ValueError("Incomplete Firecrawl backend attestation")
    if any(
        not isinstance(backend.get(key), str) or len(backend[key]) != 64
        for key in (
            "native_bundle_sha256",
            "native_dependencies_sha256",
            "node_sha256",
            "wrapper_sha256",
        )
    ):
        raise ValueError("Incomplete Firecrawl backend attestation")
    controls = backend.get("controls", {})
    if not isinstance(controls, dict):
        raise ValueError("Incomplete Firecrawl backend controls")
    port = endpoint.port or (443 if endpoint.scheme == "https" else 80)
    if backend.get("kind") != "extractor" or str(controls.get("PORT") or "3002") != str(port):
        raise ValueError("Firecrawl backend endpoint kind or port differs")
    if controls.get("PLAYWRIGHT_MICROSERVICE_URL"):
        browser = backend.get("browser")
        if not isinstance(browser, dict) or browser.get("schema") != "firecrawl-runtime/2":
            raise ValueError("Incomplete Firecrawl browser attestation")
    if controls.get("MODEL_NAME") != identity["model"] or controls.get(
        "OPENAI_BASE_URL", ""
    ).rstrip("/") != identity["model_base"].rstrip("/"):
        raise ValueError("Firecrawl backend model differs from the declared configuration")
    identity["backend"] = backend
    identity["backend_url"] = os.environ["FIRECRAWL_BACKEND_URL"]
    identity["identity_url"] = os.environ["FIRECRAWL_IDENTITY_URL"]


def _webextract_jev_backend_base():
    raw = os.environ.get("WEBEXTRACT_JEV_BACKEND_URL", "").strip()
    parsed = urlsplit(raw)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path not in ("", "/")
    ):
        raise ValueError("WebExtract-Jev backend URL must be an HTTP/HTTPS origin without path")
    return raw.rstrip("/")


def webextract_jev_extract(value):
    base = _webextract_jev_backend_base()
    headers = {}
    token = os.environ.get("WEBEXTRACT_JEV_API_KEY", "").strip()
    if token:
        headers["Authorization"] = "Bearer " + token
    payload = {
        "url": value["url"],
        "schema": value["schema"],
        "instruction": value.get(
            "instruction", "Extract the fields defined by the schema from the main record."
        ),
    }
    expected_backend = (value.get("expected_runtime") or {}).get("backend")
    if isinstance(expected_backend, dict):
        payload["expected_runtime"] = expected_backend
    with (
        _backend_session() as session,
        session.post(
            base + "/extract/webextract_jev",
            headers=headers,
            json=payload,
            timeout=105,
            allow_redirects=False,
            stream=True,
        ) as response,
    ):
        status = response.status_code
        raw = _read_backend_body(response)
    if raw is None:
        error = f"WebExtract-Jev backend response exceeds {_BACKEND_RESPONSE_LIMIT} bytes"
        return None, {
            "http_status": status,
            "response": {"error": error},
        }
    try:
        native = json.loads(raw)
    except (ValueError, RecursionError):
        return None, {
            "http_status": status,
            "response_text": raw[:_BACKEND_DIAGNOSTIC_LIMIT].decode("utf-8", "replace"),
        }
    if (
        status != 200
        or not isinstance(native, dict)
        or native.get("success") is not True
    ):
        return None, {"http_status": status, "response": native}
    return native.get("data"), native


def webextract_jev_failure(native):
    status, errors = native.get("http_status"), []
    body = native.get("response")
    if isinstance(body, dict):
        inner = body.get("native_failure")
        if isinstance(inner, dict):
            if inner.get("http_status") is not None:
                status = inner["http_status"]
            if inner.get("error"):
                errors.append(inner["error"])
        if status == 200 and body.get("http_status") is not None:
            status = body["http_status"]
        elif status is None and body.get("http_status") is not None:
            status = body["http_status"]
        for key in ("error", "errors", "message"):
            value = body.get(key)
            if value and value not in errors:
                errors.append(value)
    return status, errors


def webextract_jev_attestation(identity):
    base = _webextract_jev_backend_base()
    health = backend_identity(base + "/health", auth_env="WEBEXTRACT_JEV_API_KEY")
    engines = health.get("engines") if isinstance(health, dict) else None
    backend = engines.get("webextract_jev") if isinstance(engines, dict) else None
    if not isinstance(backend, dict) or backend.get("engine") != "webextract_jev":
        raise ValueError("Incomplete WebExtract-Jev backend attestation")
    if any(
        not isinstance(backend.get(key), str) or not backend[key]
        for key in ("version", "model", "model_base")
    ) or any(
        not isinstance(backend.get(key), str) or len(backend[key]) != 64
        for key in ("implementation_sha256", "environment_sha256")
    ):
        raise ValueError("Incomplete WebExtract-Jev backend attestation")
    identity["backend"] = backend
    identity["backend_url"] = base


def firecrawl_failure(native):
    status, errors = native.get("http_status"), []
    body = native.get("response", {})
    if isinstance(body, dict):
        errors.extend(body.get(key) for key in ("error", "errors", "message") if body.get(key))
    return status, errors


def crawl4ai_failure(native):
    errors = []
    if isinstance(native.get("error"), str):
        errors.append(native["error"])
    extracted = native.get("extracted_content")
    if isinstance(extracted, list):
        errors.extend(row.get("content") for row in extracted
                      if isinstance(row, dict) and row.get("tags") == ["error"])
    return None, errors


def native_failure(engine, native):
    """Expose machine error channels only, never arbitrary extracted page text."""
    if not isinstance(native, dict):
        return None
    status, errors = ENGINES.get(engine).failure(native)
    if not errors and status is None:
        return None
    return {"source": "native-extractor-error", "engine": engine,
            "http_status": status, "error": " ".join(str(v) for v in errors if v is not None)}


# Extraction functions are looked up at call time, so a test or a deployment
# patching the module attribute replaces the engine's behaviour.
ENGINES.register("crawl4ai", Engine(
    version=lambda: importlib.metadata.version("crawl4ai"),
    extract=lambda value: asyncio.run(crawl(value)),
    identity=lambda identity: crawl4ai_identity(identity),
    failure=lambda native: crawl4ai_failure(native),
    project_record=project_crawl4ai_native,
))
ENGINES.register("scrapegraph", Engine(
    version=lambda: importlib.metadata.version("scrapegraphai"),
    extract=lambda value: graph(value),
    identity=lambda identity: scrapegraph_identity(identity),
))
ENGINES.register("stagehand", Engine(
    version=lambda: importlib.metadata.version("stagehand"),
    extract=lambda value: asyncio.run(stagehand_extract(value)),
    identity=lambda identity: stagehand_identity(identity),
    failure=lambda native: (None, [native["error"]] if native.get("error") else []),
))
ENGINES.register("firecrawl", Engine(
    version=lambda: os.environ["FIRECRAWL_IMAGE"],
    extract=lambda value: firecrawl_extract(value),
    attest=lambda identity: firecrawl_attestation(identity),
    failure=lambda native: firecrawl_failure(native),
    unavailable=lambda: None if os.environ.get("FIRECRAWL_BACKEND_URL")
    else "Firecrawl backend is not configured",
))
ENGINES.register("webextract_jev", Engine(
    version=lambda: "external",
    extract=lambda value: webextract_jev_extract(value),
    attest=lambda identity: webextract_jev_attestation(identity),
    failure=lambda native: webextract_jev_failure(native),
    unavailable=lambda: None if os.environ.get("WEBEXTRACT_JEV_BACKEND_URL", "").strip()
    else "WebExtract-Jev backend is not configured",
))


def prepare_environment():
    """Compile once at startup and share only immutable file-hash hints, not SDK state."""
    roots = sorted({str(Path(sysconfig.get_paths()[key]).resolve())
                    for key in ("purelib", "platlib")})
    identity = json.dumps([
        roots, str(Path(__file__).resolve()), str(Path(sys.executable).resolve()),
        sys.implementation.cache_tag, sys.flags.optimize,
    ])
    directory = Path(tempfile.gettempdir()) / "webstone-extraction-preparation"
    if directory.is_symlink():
        raise ValueError("Bytecode preparation directory must not be a symlink")
    directory.mkdir(mode=0o700, exist_ok=True)
    key = hashlib.sha256(identity.encode()).hexdigest()
    marker = directory / (key + ".json")
    descriptor = os.open(directory / (key + ".lock"),
                         os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "a", encoding="utf-8") as lease:
        fcntl.flock(lease, fcntl.LOCK_EX)

        def state():
            return {
                "environment_sha256": installed_environment_sha256(),
                "source_sha256": optional_file_sha256(Path(__file__)),
                "bytecode_sha256": optional_file_sha256(
                    Path(importlib.util.cache_from_source(__file__))),
            }

        prepared = state()
        if not marker.exists() or json.loads(marker.read_bytes()) != prepared:
            compiled = run_worker(
                {}, command=[sys.executable, "-m", "compileall", "-q", "-f", *roots, __file__],
                lease_fd=lease.fileno(),
            )
            if compiled.returncode:
                raise RuntimeError("Installed extraction bytecode preparation failed: "
                                   + compiled.stdout + compiled.stderr)
            prepared = state()
            # This disposable startup marker must also work in the standalone
            # SDK image, which does not install the report publishing stack.
            with tempfile.NamedTemporaryFile(dir=directory, delete=False) as staged:
                temporary = Path(staged.name)
                try:
                    staged.write(json.dumps(prepared).encode())
                    staged.flush()
                    temporary.replace(marker)
                finally:
                    temporary.unlink(missing_ok=True)
        fingerprint = prepared["environment_sha256"]
    store = tempfile.TemporaryDirectory(prefix="extract-attestation-")
    if os.environ.get("CHROME_PATH"):
        cached_browser_sha256(Path(os.environ["CHROME_PATH"]).resolve())
    target = Path(store.name) / "files.json"
    raw = json.dumps([(str(path), signature, checksum)
                      for path, (signature, checksum) in _ENVIRONMENT_FILE_HASHES.items()]).encode()
    target.write_bytes(raw)
    return store, {"path": str(target), "sha256": hashlib.sha256(raw).hexdigest(),
                   "environment_sha256": fingerprint}


def load_environment_cache(receipt):
    global _ENVIRONMENT_FILE_HASHES
    if receipt is None:
        return
    raw = Path(receipt["path"]).read_bytes()
    if hashlib.sha256(raw).hexdigest() != receipt["sha256"]:
        raise ValueError("Installed extraction file-hash cache changed")
    _ENVIRONMENT_FILE_HASHES = {
        Path(path): (tuple(signature), checksum) for path, signature, checksum in json.loads(raw)
    }


def worker(value):
    load_environment_cache(value.pop("_environment_cache", None))
    validate_input(value)
    started = time.monotonic()
    with contextlib.redirect_stdout(sys.stderr):
        data, native = ENGINES.get(value["engine"]).extract(value)
    # This process serves one extraction. Recheck files, packages and settings
    # rather than returning the identity cached during input validation.
    local_runtime_identity.cache_clear()
    observed_runtime = runtime_identity(value["engine"])
    runtime_matches = observed_runtime == value["expected_runtime"]
    return {
        "success": isinstance(data, dict) and runtime_matches,
        "error": "Runtime changed during extraction"
        if not runtime_matches
        else (None if isinstance(data, dict) else "Native extraction did not return one record"),
        "data": data,
        "native": native,
        "native_failure": native_failure(value["engine"], native) if data is None else None,
        "runtime": observed_runtime,
        "usage": {
            "wall_seconds": time.monotonic() - started,
            "process_cpu_seconds": time.process_time(),
            "peak_rss_native_units": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            "rss_unit": "bytes" if sys.platform == "darwin" else "KiB",
        },
    }


def worker_main():
    """Emit attached diagnostics before preserving the worker's original exception."""
    try:
        payload = worker(json.load(sys.stdin))
    except Exception as error:
        context = getattr(error, "webstone_native_context", None)
        if isinstance(context, dict):
            with contextlib.suppress(Exception):
                print(json.dumps({"native_context": context}, default=str), flush=True)
        raise
    print(json.dumps(payload, default=str))


def redact_worker_secrets(value):
    """Redact decoded diagnostics, including keys and nested JSON strings."""
    if isinstance(value, dict):
        return {redact_worker_secrets(key): redact_worker_secrets(item)
                for key, item in value.items()}
    if isinstance(value, list):
        return [redact_worker_secrets(item) for item in value]
    if not isinstance(value, str):
        return value
    with contextlib.suppress(ValueError):
        decoded = json.loads(value)
        if isinstance(decoded, (dict, list, str)) and decoded != value:
            redacted = redact_worker_secrets(decoded)
            if redacted != decoded:
                value = json.dumps(redacted, ensure_ascii=False)
    for key in ("EXTRACTION_MODEL_API_KEY", "EXTRACTION_API_KEY", "WEBEXTRACT_JEV_API_KEY"):
        raw = os.environ.get(key, "")
        for secret in dict.fromkeys(item for item in (raw, raw.strip()) if item):
            representations = (secret, json.dumps(secret, ensure_ascii=True)[1:-1],
                               json.dumps(secret, ensure_ascii=False)[1:-1])
            for representation in dict.fromkeys(representations):
                value = value.replace(representation, "[REDACTED]")
    return value


def terminate_children(parent):
    """Stop a request's tree before killing it, including adopted browser processes."""
    import psutil

    descendants = {}
    while True:
        found = parent.children(recursive=True)
        previous = set(descendants)
        for child in found:
            descendants[child.pid] = child
            try:
                child.suspend()
            except psutil.NoSuchProcess:
                pass
        if set(descendants) == previous:
            break
    for child in reversed(list(descendants.values())):
        try:
            child.kill()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(list(descendants.values()), timeout=1)


def supervise(command, *, timeout=120, parent_pid=None):
    """Keep Linux orphans under one request, rather than the shared HTTP service."""
    import ctypes

    import psutil

    def interrupted(signum, _frame):
        raise SystemExit(128 + signum)

    parent_pid = os.getppid() if parent_pid is None else parent_pid
    for name in (signal.SIGTERM, signal.SIGINT, signal.SIGALRM):
        signal.signal(name, interrupted)
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(36, 1, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "Cannot enable request child-process reaping")
        if libc.prctl(1, signal.SIGTERM, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "Cannot enable request parent-death cleanup")
        if os.getppid() != parent_pid:
            raise SystemExit(143)
        signal.setitimer(signal.ITIMER_REAL, timeout)
        child = subprocess.Popen(command)
        return child.wait()
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        for name in (signal.SIGTERM, signal.SIGINT, signal.SIGALRM):
            signal.signal(name, signal.SIG_IGN)
        terminate_children(psutil.Process())
        while True:
            try:
                if os.waitpid(-1, os.WNOHANG)[0] == 0:
                    break
            except ChildProcessError:
                break


def run_worker(value, *, timeout=120, command=None, lease_fd=None):
    """Contain native browser descendants, including SDK-created sessions."""
    import psutil

    deadline = time.monotonic() + timeout

    # Fail before spawning when the host cannot enumerate this process's children.
    psutil.Process().children(recursive=True)
    if command is None:
        value = {key: item for key, item in value.items() if key != "_environment_cache"}
        if _ENVIRONMENT_CACHE_RECEIPT is not None:
            value["_environment_cache"] = _ENVIRONMENT_CACHE_RECEIPT
    command = command or [sys.executable, "-m", "harness.web_extract.self_hosted"]
    if sys.platform == "linux":
        command = [sys.executable, "-m", "harness.web_extract.self_hosted", "--supervise",
                   str(timeout), str(os.getpid()), *command]
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=worker_environment(),
        start_new_session=True,
        pass_fds=(lease_fd,) if sys.platform == "linux" and lease_fd is not None else (),
    )
    try:
        stdout, stderr = process.communicate(
            json.dumps(value), timeout=max(0, deadline - time.monotonic())
        )
    except subprocess.TimeoutExpired:
        try:
            if sys.platform == "linux":
                process.terminate()
                process.communicate(timeout=3)
            else:
                terminate_children(psutil.Process(process.pid))
                process.kill()
                process.communicate(timeout=1)
        except (ProcessLookupError, psutil.NoSuchProcess, subprocess.TimeoutExpired):
            with contextlib.suppress(psutil.NoSuchProcess):
                terminate_children(psutil.Process(process.pid))
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                process.communicate(timeout=1)
            except subprocess.TimeoutExpired:
                for stream in (process.stdout, process.stderr):
                    stream.close()
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
        raise
    return subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)


async def read_request_body(request, *, limit=100_000):
    """Bound streamed and fixed-length requests before JSON decoding."""
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            size = int(declared)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length") from exc
        if size < 0:
            raise ValueError("Invalid Content-Length")
        if size > limit:
            raise OverflowError("Request too large")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise OverflowError("Request too large")
        body.extend(chunk)
    try:
        return json.loads(body)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ValueError("Request must contain valid JSON") from exc


def create_app():
    from fastapi import FastAPI, Header, HTTPException, Request

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        global _ENVIRONMENT_CACHE_RECEIPT
        store, receipt = await asyncio.to_thread(prepare_environment)
        _ENVIRONMENT_CACHE_RECEIPT = receipt
        try:
            yield
        finally:
            _ENVIRONMENT_CACHE_RECEIPT = None
            store.cleanup()

    capacity = worker_capacity()
    app = FastAPI(title="Open-source Web Extract", docs_url=None, redoc_url=None, lifespan=lifespan)

    def authenticated(authorization):
        token = os.environ.get("EXTRACTION_API_KEY", "")
        return bool(token) and hmac.compare_digest(
            authorization.encode("utf-8"), ("Bearer " + token).encode("utf-8")
        )

    @app.get("/health")
    def health(authorization: str = Header(default="")):
        if not authenticated(authorization):
            return {"status": "ok"}
        return {
            "status": "ok",
            "engines": {
                e: runtime_identity(e)
                for e, engine in ENGINES.items()
                if not engine.unavailable()
            },
        }

    @app.post("/extract/{engine}")
    async def extract(
        engine: str,
        request: Request,
        authorization: str = Header(default=""),
        keepalive: bool = False,
    ):
        if not authenticated(authorization):
            raise HTTPException(401, "Invalid API key")
        try:
            value = await read_request_body(request)
            if not isinstance(value, dict):
                raise ValueError("Request must be a JSON object")
            value["engine"] = engine
        except OverflowError as exc:
            raise HTTPException(413, str(exc)) from exc
        except (KeyError, ValueError) as exc:
            raise HTTPException(400, str(exc)) from exc

        lease = acquire_worker_slot(capacity)
        if lease is None:
            raise HTTPException(
                429, "Extraction worker capacity reached", headers={"Retry-After": "1"}
            )
        validation = asyncio.create_task(asyncio.to_thread(validate_input, value))
        try:
            await asyncio.shield(validation)
        except BaseException as exc:
            import requests

            def release_validation(done):
                lease.close()
                if not done.cancelled():
                    done.exception()
            if validation.done():
                release_validation(validation)
            else:
                validation.add_done_callback(release_validation)
            if isinstance(exc, (KeyError, ValueError)):
                raise HTTPException(400, str(exc)) from exc
            if isinstance(exc, requests.Timeout):
                raise HTTPException(504, "Runtime validation deadline exceeded") from exc
            raise

        def owned_worker():
            try:
                return run_worker(value, lease_fd=lease.fileno())
            finally:
                lease.close()

        async def failed(error, status=None):
            payload = {"success": False, "data": None, "error": error}
            if status is not None:
                payload["http_status"] = status
            try:
                payload["runtime"] = await asyncio.to_thread(runtime_identity, engine)
            except Exception as attestation_error:
                payload.update(
                    runtime=None, runtime_attestation_error=type(attestation_error).__name__
                )
            return payload

        async def result():
            try:
                completed = await asyncio.to_thread(owned_worker)
                if sys.platform == "linux" and completed.returncode == 128 + signal.SIGALRM:
                    raise subprocess.TimeoutExpired("native-supervisor", 120)
                if completed.returncode:
                    error = redact_worker_secrets(completed.stderr)
                    payload = await failed(error[-6000:])
                    with contextlib.suppress(ValueError, AttributeError):
                        context = json.loads(completed.stdout).get(
                            "native_context"
                        )
                        if isinstance(context, dict):
                            payload["native_context"] = redact_worker_secrets(context)
                    return payload
                payload = json.loads(completed.stdout)
                json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
                return payload
            except subprocess.TimeoutExpired as exc:
                raise HTTPException(504, "Native extraction exceeded 120 seconds") from exc
            except Exception as exc:
                # Keep process/decoder diagnostics private. Cancellation remains
                # outside Exception and retains the existing cleanup path.
                raise HTTPException(500, "Native extraction worker failed") from exc

        task = asyncio.create_task(result())
        task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        if not keepalive:
            return await asyncio.shield(task)

        from fastapi.responses import StreamingResponse

        async def stream():
            try:
                # JSON permits leading whitespace. The complete response remains
                # one JSON document, while intermediate proxies keep receiving bytes.
                yield b"\n"
                while not task.done():
                    done, _ = await asyncio.wait({task}, timeout=KEEPALIVE_SECONDS)
                    if not done:
                        yield b"\n"
                try:
                    payload = task.result()
                except HTTPException as exc:
                    # Headers have already been sent; retain the native failure
                    # status inside the opt-in streaming result.
                    payload = await failed(exc.detail, exc.status_code)
                yield json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            finally:
                # A disconnected caller does not remove the worker's 120-second
                # deadline or process cleanup. Consume any eventual exception.
                task.add_done_callback(lambda done: None if done.cancelled() else done.exception())

        return StreamingResponse(
            stream(),
            media_type="application/json",
            headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"},
        )

    return app


if __name__ == "__main__":
    if sys.argv[1:2] == ["--supervise"]:
        sys.exit(supervise(sys.argv[4:], timeout=float(sys.argv[2]), parent_pid=int(sys.argv[3])))
    elif sys.argv[1:2] == ["--backend-identity"]:
        signal.alarm(IDENTITY_TIMEOUT_SECONDS)
        auth_env = (
            sys.argv[4]
            if len(sys.argv) >= 5 and sys.argv[3] == "--backend-auth-env"
            else None
        )
        print(json.dumps(fetch_backend_identity(sys.argv[2], auth_env=auth_env)))
    else:
        worker_main()
