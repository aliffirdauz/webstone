"""Interrupted, denied and resumed native API collection scenarios."""

import sys
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from harness.http_client import HttpResponse
from harness.record_io import bytes_sha256 as digest
from harness.web_extract.certification import run as certified_run
from harness.web_extract.example import create
from harness.web_extract.pipeline import access_blocker, load_run, probe, read_json, save_json

pytestmark = pytest.mark.usefixtures("stubbed_serial_collection")


def collection_context():
    stack = ExitStack()
    stack.enter_context(patch("harness.web_extract.pipeline.validate_dataset"))
    stack.enter_context(patch("harness.web_extract.snapshots.validate_dataset"))
    stack.enter_context(patch("harness.web_extract.pipeline.load_runtime_env"))
    stack.enter_context(
        patch.dict(
            "os.environ",
            {"CLOUDFLARE_ACCOUNT_ID": "synthetic", "CLOUDFLARE_API_TOKEN": "synthetic"},
        )
    )
    return stack


@pytest.mark.parametrize("concurrency", [1, 2])
def test_interrupt_after_reservation_never_dispatches_or_leaves_pending_state(
    tmp_path, concurrency
):
    import signal
    from concurrent.futures import ThreadPoolExecutor

    from harness.web_extract import pipeline
    from harness.web_extract.example import create

    home = create(tmp_path / "example")
    target = home / "runs/cancelled-preparation"
    original = pipeline.save_json

    def save(path, *args, **kwargs):
        result = original(path, *args, **kwargs)
        if path.name == "inflight.json":
            signal.raise_signal(signal.SIGINT)
        return result

    def executor(**options):
        options.pop("mp_context", None)
        return ThreadPoolExecutor(**options)

    policy = {"purpose": "quality", "max_in_flight": concurrency,
              "serial_reason": "Declared single-call control",
              "resources": {"cloudflare-json": {"capacity": concurrency,
                                               "reason": "Declared provider lane"}},
              "backend": "process"}
    with (
        collection_context(),
        patch.object(pipeline, "save_json", side_effect=save),
        patch("harness.benchmark_execution.ProcessPoolExecutor", side_effect=executor),
        patch.object(pipeline, "provider_call") as call,
        pytest.raises(KeyboardInterrupt),
    ):
        probe(home, ["cloudflare-json"], full=True, run_dir=target, execution_policy=policy)
    call.assert_not_called()
    assert not (target / "inflight.json").exists()
    assert not (target / "calls.journal.jsonl").exists()


def test_serial_interrupt_after_response_retains_exactly_one_call_and_resumes(tmp_path):
    import signal

    from harness.web_extract import pipeline
    from harness.web_extract.example import create

    home = create(tmp_path / "example")
    target = home / "runs/serial-interrupt"

    def response(*args, **kwargs):
        signal.raise_signal(signal.SIGINT)
        return {"http_status": 200, "response": {"result": {"sku": "retained"}}}

    with (
        collection_context(),
        patch.object(pipeline, "provider_call", side_effect=response) as call,
    ):
        with pytest.raises(KeyboardInterrupt):
            probe(home, ["cloudflare-json"], full=True, run_dir=target)
        assert call.call_count == 1
    journal = (target / "calls.journal.jsonl").read_text(encoding="utf-8")
    assert len(journal.splitlines()) == 1
    assert not (target / "inflight.json").exists()
    with (
        collection_context(),
        patch.object(pipeline, "provider_call", side_effect=accepted) as call,
    ):
        probe(home, ["cloudflare-json"], full=True, run_dir=target)
        assert call.call_count == 2
    assert (target / "calls.journal.jsonl").read_text(encoding="utf-8").startswith(journal)


def test_source_qualification_rejects_invalid_utf8_before_collection(tmp_path):
    from harness.web_extract import pipeline
    from harness.web_extract.example import create

    home = create(tmp_path / "example")
    manifest = pipeline.read_json(home / "dataset/manifest.json")
    name = next(name for name in manifest["files"] if name.startswith("html/"))
    source = home / "dataset" / name
    source.write_bytes(source.read_bytes() + b"\xff")
    manifest["files"][name].update(sha256=pipeline.digest(source.read_bytes()),
                                  bytes=source.stat().st_size)
    pipeline.save_json(home / "dataset/manifest.json", manifest)
    with patch.object(pipeline, "provider_call") as call:
        with pytest.raises(ValueError, match="UTF-8"):
            pipeline.validate_dataset(home, home / "profile.json")
    call.assert_not_called()


def accepted(*args, **kwargs):
    return {
        "state": "response_received",
        "http_status": 200,
        "response": {"result": {"sku": "value"}},
    }


def make_live(home):
    """Switch the synthetic fixture to original-URL execution without changing its cases."""
    manifest = read_json(home / "dataset/manifest.json")
    manifest["input_mode"] = "live"
    save_json(home / "dataset/manifest.json", manifest)


def test_live_collection_never_fetches_sources_and_writes_no_source_receipts(tmp_path):
    home = create(tmp_path / "example")
    make_live(home)
    target = home / "runs/live"
    with (
        collection_context(),
        patch("harness.web_extract.pipeline.provider_call", side_effect=accepted) as call,
        patch("harness.web_extract.queries.qualify_live") as query_audit,
        patch("harness.web_extract.records.qualify_live") as record_audit,
        patch("harness.http_client.request") as source_request,
        patch.dict("os.environ", {"FIRECRAWL_API_KEY": "synthetic"}),
    ):
        probe(home, ["firecrawl-json"], full=True, run_dir=target)
    assert call.call_count == 3
    query_audit.assert_not_called()
    record_audit.assert_not_called()
    source_request.assert_not_called()
    contract = read_json(target / "contract.json")
    assert contract["kind"] == "full_live_extraction_diagnostic"
    assert contract["reference_validation"] == "frozen_dataset_only"
    assert "remote_fixture_before" not in contract
    assert not (target / "remote-fixture-after.json").exists()
    assert "remote_fixture_after_sha256" not in read_json(target / "manifest.json")


@pytest.mark.parametrize("budget", [0, True, 24])
def test_product_call_budget_is_validated_before_dispatch(tmp_path, budget):
    home = create(tmp_path / "example")
    with collection_context(), patch("harness.web_extract.pipeline.provider_call") as call:
        with pytest.raises(ValueError, match="Physical call budget"):
            probe(
                home,
                ["cloudflare-json"],
                full=True,
                run_dir=home / "runs/budget",
                maximum_physical_calls=budget,
            )
        call.assert_not_called()


def test_product_call_budget_includes_access_retries_and_is_frozen_on_resume(tmp_path):
    from harness.web_extract.pipeline import read_json

    home = create(tmp_path / "example")
    run = home / "runs/budget"
    with (
        collection_context(),
        patch(
            "harness.web_extract.pipeline.provider_call",
            return_value={"http_status": 402, "response": {"error": "Insufficient credits"}},
        ) as call,
    ):
        with pytest.raises(PermissionError):
            probe(home, ["cloudflare-json"], full=True, run_dir=run, maximum_physical_calls=3)
        assert call.call_count == 1
    assert read_json(run / "contract.json")["maximum_physical_calls"] == 3
    with (
        collection_context(),
        patch("harness.web_extract.pipeline.provider_call", side_effect=accepted) as call,
    ):
        with pytest.raises(ValueError, match="Resume physical call budget changed"):
            probe(home, ["cloudflare-json"], full=True, run_dir=run, maximum_physical_calls=4)
        call.assert_not_called()
        with pytest.raises(PermissionError, match="physical call budget exhausted"):
            probe(home, ["cloudflare-json"], full=True, run_dir=run, maximum_physical_calls=3)
        assert call.call_count == 2
    assert len((run / "calls.journal.jsonl").read_text(encoding="utf-8").splitlines()) == 3


# One method-changing and one method-preserving redirect keep the standard credential header; each
# provider-specific header is checked on one of them.
@pytest.mark.parametrize(
    ("status", "header"),
    [(status, "Authorization") for status in (302, 307)]
    + [(307, "X-BB-API-Key"), (303, "SGAI-APIKEY")],
)
def test_native_redirect_retains_response_without_sending_credentials_to_target(
    tmp_path, monkeypatch, status, header
):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from harness.web_extract import pipeline

    stolen = []

    class Target(BaseHTTPRequestHandler):
        def do_GET(self):
            stolen.append(dict(self.headers))
            self.send_response(200)
            self.end_headers()

        do_POST = do_GET

        def log_message(self, *args):
            pass

    target = ThreadingHTTPServer(("127.0.0.1", 0), Target)

    class Origin(BaseHTTPRequestHandler):
        def do_POST(self):
            assert self.headers[header] == "private-credential"
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.send_response(status)
            self.send_header("Location", f"http://127.0.0.1:{target.server_port}/collect")
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"redirect":true}')

        def log_message(self, *args):
            pass

    origin = ThreadingHTTPServer(("127.0.0.1", 0), Origin)
    workers = [
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        for server in (target, origin)
    ]
    for worker in workers:
        worker.start()
    try:
        url = f"http://127.0.0.1:{origin.server_port}/extract"
        monkeypatch.setitem(
            pipeline.METHODS._items,
            "cloudflare-json",
            replace(
                pipeline.METHODS.get("cloudflare-json"),
                request=lambda *args, **kwargs: (
                    url,
                    {header: "private-credential"},
                    {"html": "page"},
                ),
            ),
        )
        result = pipeline.provider_call(
            "cloudflare-json", "page", "https://source.example", None, home=tmp_path
        )
        assert result["http_status"] == status
        assert result["request"]["endpoint"] == url
        assert result["response"] == {"redirect": True}
        assert not stolen
    finally:
        for server, worker in zip((target, origin), workers, strict=True):
            server.shutdown()
            worker.join()
            server.server_close()


def test_interrupted_inflight_request_is_not_silently_replayed(tmp_path):
    home = create(tmp_path / "example")
    target = home / "runs/interrupted"
    with (
        collection_context(),
        patch("harness.web_extract.pipeline.provider_call", side_effect=KeyboardInterrupt) as call,
    ):
        with pytest.raises(KeyboardInterrupt):
            probe(home, ["cloudflare-json"], full=True, run_dir=target)
        assert call.call_count == 1
    assert (target / "inflight.json").exists()
    with (
        collection_context(),
        patch("harness.web_extract.pipeline.provider_call", side_effect=accepted) as call,
    ):
        with pytest.raises(ValueError, match="Ambiguous in-flight"):
            probe(home, ["cloudflare-json"], full=True, run_dir=target)
        call.assert_not_called()


@pytest.mark.parametrize("entry", ["plan", "run"])
def test_repository_destination_is_rejected_before_any_receipt_write(tmp_path, entry):
    from harness.web_extract.certification import create_plan

    root = tmp_path / "repository"
    root.mkdir()
    target = root / "private-evidence"
    with patch("harness.web_extract.pipeline.ROOT", root):
        with pytest.raises(ValueError, match="outside the source repository"):
            if entry == "plan":
                create_plan(tmp_path, ["cloudflare-json"], target)
            else:
                certified_run(tmp_path, tmp_path / "absent-plan", "cloudflare-json", target)
    assert not target.exists()


@pytest.mark.parametrize(
    "message,kind",
    [
        ("Invalid API key", "authentication"),
        ("Invalid token", "authentication"),
        ("Permission denied for API key", "permission"),
    ],
)
def test_native_authentication_envelopes_pause_but_target_errors_do_not(message, kind):
    native = {"http_status": 200, "response": {"success": False, "error": message}}
    target = {"http_status": 200, "response": {"statusCode": 403, "content": message}}
    assert access_blocker(native) == kind
    assert access_blocker(target) is None


def test_interrupted_finalization_resumes_without_repeating_provider_calls(tmp_path):
    home = create(tmp_path / "example")
    target = home / "runs/finalizing"

    def save(path, value, **kwargs):
        if path.name == "manifest.json":
            raise KeyboardInterrupt
        return save_json(path, value, **kwargs)

    with (
        collection_context(),
        patch("harness.web_extract.pipeline.provider_call", side_effect=accepted) as call,
        patch("harness.web_extract.pipeline.save_json", side_effect=save),
    ):
        with pytest.raises(KeyboardInterrupt):
            probe(home, ["cloudflare-json"], full=True, run_dir=target)
        assert call.call_count == 3
    assert (target / "remote-fixture-after.json").exists()
    with collection_context(), patch("harness.web_extract.pipeline.provider_call") as call:
        probe(home, ["cloudflare-json"], full=True, run_dir=target)
        call.assert_not_called()
    assert len(load_run(target)[1]) == 3


@pytest.mark.parametrize(
    "field,value",
    [("quality_retries", 1), ("access_retries_after_repair", 0)],
)
def test_unsupported_frozen_policy_fails_before_collection(tmp_path, field, value):
    profile = tmp_path / "plan.json"
    plan = {
        "participants": {"cloudflare-json": {}},
        "timeout_seconds": 120,
        "quality_retries": 0,
        "access_retries_after_repair": 1,
    }
    plan[field] = value
    save_json(profile, plan)
    with patch("harness.web_extract.certification.probe") as call:
        with pytest.raises(ValueError, match="Unsupported frozen"):
            certified_run(tmp_path, profile, "cloudflare-json", tmp_path / "run")
        call.assert_not_called()


def test_existing_unbound_execution_cannot_be_certified_after_collection(tmp_path):
    profile = tmp_path / "plan.json"
    save_json(
        profile,
        {
            "participants": {"cloudflare-json": {}},
            "timeout_seconds": 120,
            "quality_retries": 0,
            "access_retries_after_repair": 1,
        },
    )
    target = tmp_path / "run"
    save_json(target / "contract.json", {"already": "collected"})
    with pytest.raises(ValueError, match="Pre-call receipt is absent"):
        certified_run(tmp_path, profile, "cloudflare-json", target)
    assert not (target / "certification-precall.json").exists()


def test_certified_preflight_failure_can_resume_without_replacing_receipt(tmp_path):
    from harness.web_extract.certification import create_plan
    from harness.web_extract.pipeline import read_json

    home = create(tmp_path / "example")
    profile, target = tmp_path / "plan.json", home / "runs/preflight"
    with (
        patch("harness.web_extract.certification.validate_dataset"),
        patch("harness.web_extract.snapshots.validate_dataset"),
    ):
        from tests.web_extract.snapshot_inputs import bind_inputs, serve_input

        snapshot = bind_inputs(home, tmp_path / "test-snapshots.json")
        create_plan(home, ["cloudflare-json"], profile, snapshots=snapshot)
    with (
        collection_context(),
        patch(
            "harness.web_extract.pipeline.qualify_fixture",
            side_effect=serve_input,
        ),
        patch("harness.web_extract.certification.validate_dataset"),
        patch(
            "harness.web_extract.certification.probe",
            side_effect=TimeoutError("Synthetic preflight timeout"),
        ) as collect,
    ):
        with pytest.raises(TimeoutError, match="preflight"):
            certified_run(home, profile, "cloudflare-json", target)
        collect.assert_called_once()
    receipt = (target / "certification-precall.json").read_bytes()

    def score(home, run):
        value = {"scores": {}}
        save_json(run / "scores.json", value)
        return value

    with (
        collection_context(),
        patch(
            "harness.web_extract.pipeline.qualify_fixture",
            side_effect=serve_input,
        ),
        patch("harness.web_extract.certification.validate_dataset"),
        patch("harness.web_extract.pipeline.provider_call", side_effect=accepted) as call,
        patch("harness.web_extract.certification.score_run", side_effect=score),
    ):
        certified_run(home, profile, "cloudflare-json", target)
        assert call.call_count == 3
    assert (target / "certification-precall.json").read_bytes() == receipt
    assert read_json(target / "certificate.json")["case_count"] == 3


def test_raw_html_text_denial_preserves_status_and_body():
    from harness.web_extract.pipeline import provider_call

    class Response:
        status_code = 402
        headers = {}
        raw = SimpleNamespace(read=lambda *args, **kwargs: b"<h1>Payment required</h1>")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    session = SimpleNamespace(
        post=lambda *args, **kwargs: Response(), cookies=SimpleNamespace(clear=lambda: None)
    )
    with (
        patch.dict(sys.modules, {"requests": SimpleNamespace(Session=lambda: session)}),
        patch.dict("os.environ", {"DIFFBOT_API_TOKEN": "synthetic"}),
        patch.dict("harness.web_extract.pipeline._RAW_SESSIONS", {}, clear=True),
    ):
        row = provider_call("diffbot-product", "<html>frozen</html>", "https://example.org")
    assert row["http_status"] == 402
    assert row["response"]["non_json_response"] == "<h1>Payment required</h1>"
    assert access_blocker(row) == "quota_or_payment"


def test_endpoint_permission_denial_pauses_without_quota_wording():
    assert access_blocker({"http_status": 403, "response": {"message": "Forbidden"}}) is None
    assert (
        access_blocker({"http_status": 200, "response": {"error": "Could not download page (403)"}})
        is None
    )
    assert access_blocker({"http_status": 403, "response": {}}) is None
    assert (
        access_blocker(
            {"http_status": 200, "response": {"success": False, "error": "Insufficient credits"}}
        )
        == "quota_or_permission"
    )


def test_predispatch_storage_failure_does_not_complete_a_provider_attempt(tmp_path):
    home = create(tmp_path / "example")
    target = home / "runs/storage-failure"

    def save(path, value, **kwargs):
        if path.name == "inflight.json":
            raise OSError("Synthetic disk full before dispatch")
        return save_json(path, value, **kwargs)

    with (
        collection_context(),
        patch("harness.web_extract.pipeline.save_json", side_effect=save),
        patch("harness.web_extract.pipeline.provider_call") as call,
    ):
        with pytest.raises(OSError, match="disk full"):
            probe(home, ["cloudflare-json"], full=True, run_dir=target)
        call.assert_not_called()
    assert not (target / "calls.journal.jsonl").exists()
    with (
        collection_context(),
        patch("harness.web_extract.pipeline.provider_call", side_effect=accepted) as call,
    ):
        probe(home, ["cloudflare-json"], full=True, run_dir=target)
        assert call.call_count == 3


@pytest.mark.parametrize("suffix", [".html", ""])
def test_canonical_snapshot_paths_are_used_for_qualification_and_extraction(tmp_path, suffix):
    home = create(tmp_path / "example")
    target = home / "runs/canonical"
    urls = []

    def request(url, **kwargs):
        urls.append(url)
        cid = url.rsplit("/", 1)[-1].removesuffix(".html")
        raw = (home / "dataset/html" / (cid + ".html")).read_bytes()
        return HttpResponse(200, url, {}, raw)

    with (
        collection_context(),
        patch("harness.web_extract.pipeline.request", side_effect=request),
        patch("harness.web_extract.pipeline.provider_call", side_effect=accepted) as call,
    ):
        probe(
            home,
            ["cloudflare-json"],
            full=True,
            run_dir=target,
            fixture_base="https://frozen.example",
            fixture_suffix=suffix,
        )
    assert len(urls) == 6
    assert (
        all(url.endswith(suffix) for url in urls)
        if suffix
        else all(not url.endswith(".html") for url in urls)
    )
    assert [c.args[3] for c in call.call_args_list] == sorted(set(urls))


def test_redirecting_snapshot_is_rejected_before_any_provider_call(tmp_path):
    home = create(tmp_path / "example")

    def redirect(url, **kwargs):
        cid = url.rsplit("/", 1)[-1].removesuffix(".html")
        raw = (home / "dataset/html" / (cid + ".html")).read_bytes()
        return HttpResponse(200, url.removesuffix(".html"), {}, raw)

    with (
        collection_context(),
        patch("harness.web_extract.pipeline.request", side_effect=redirect),
        patch("harness.web_extract.pipeline.provider_call") as call,
    ):
        with pytest.raises(ValueError, match="canonical frozen fixture"):
            probe(home, ["cloudflare-json"], full=True, fixture_base="https://frozen.example")
        call.assert_not_called()


def test_resumed_collection_observes_frozen_pacing_before_dispatch(tmp_path):
    home = create(tmp_path / "example")
    target = home / "runs/pacing"
    clock = [0.0]
    started = []

    def sleep(seconds):
        clock[0] += seconds

    def save(path, value, **kwargs):
        if path.name == "inflight.json" and started:
            raise KeyboardInterrupt
        return save_json(path, value, **kwargs)

    def call(*args, **kwargs):
        started.append(clock[0])
        return accepted()

    with (
        collection_context(),
        patch("harness.web_extract.pipeline.time.monotonic", side_effect=lambda: clock[0]),
        patch("harness.web_extract.pipeline.time.sleep", side_effect=sleep),
        patch("harness.benchmark_execution.threading.Event.wait", side_effect=sleep),
        patch("harness.web_extract.pipeline.provider_call", side_effect=call),
    ):
        with (
            patch("harness.web_extract.pipeline.save_json", side_effect=save),
            pytest.raises(KeyboardInterrupt),
        ):
            probe(
                home,
                ["cloudflare-json"],
                full=True,
                run_dir=target,
                min_call_interval=13,
                post_call_cooldown=10,
            )
        resumed_at = clock[0]
        probe(
            home,
            ["cloudflare-json"],
            full=True,
            run_dir=target,
            min_call_interval=13,
            post_call_cooldown=10,
        )
    assert len(started) == 3
    assert started[1] - resumed_at >= 13


@pytest.mark.parametrize("snapshot_state", ["empty", "matching", "changed"])
def test_initialization_resumes_after_snapshot_before_contract(tmp_path, snapshot_state):
    import harness.web_extract.pipeline as pipeline

    home = create(tmp_path / "example")
    target = home / "runs/interrupted-init"
    (target / "execution").mkdir(parents=True)
    if snapshot_state != "empty":
        (target / "execution/pipeline.py").write_bytes(
            Path(pipeline.__file__).read_bytes() if snapshot_state == "matching" else b"changed"
        )
    with (
        collection_context(),
        patch("harness.web_extract.pipeline.provider_call", side_effect=accepted) as call,
    ):
        if snapshot_state == "changed":
            with pytest.raises(ValueError, match="changed before initialization"):
                probe(home, ["cloudflare-json"], full=True, run_dir=target)
            assert not call.called
            return
        probe(home, ["cloudflare-json"], full=True, run_dir=target)
        assert call.call_count == 3
        contract = pipeline.read_json(target / "contract.json")
        # The run keeps the copies of the code it ran beside its evidence.
        for snapshot, identity in (("pipeline_snapshot", "pipeline_sha256"),
                                   ("dataset_registry_snapshot", "dataset_registry_sha256")):
            assert digest((target / contract[snapshot]).read_bytes()) == contract[identity]


@pytest.mark.parametrize("transport", ["requests", "urllib", "fixture"])
def test_continuously_streaming_response_has_a_total_deadline(transport):
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Event, Thread

    import requests
    from urllib3.exceptions import ReadTimeoutError

    from harness.http_client import request
    from harness.web_extract.pipeline import total_deadline

    connected = Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            connected.set()
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            try:
                for _ in range(100):
                    self.wfile.write(b" ")
                    self.wfile.flush()
                    time.sleep(0.02)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    worker.start()

    @total_deadline
    def consume(*, timeout):
        url = f"http://127.0.0.1:{server.server_port}"
        if transport == "requests":
            with requests.get(url, stream=True, timeout=timeout) as response:
                response.raw.read()
        elif transport == "fixture":
            total_deadline(request)(url, timeout=timeout)
        else:
            request(url, timeout=timeout)

    started = time.monotonic()
    try:
        with pytest.raises((TimeoutError, requests.RequestException, ReadTimeoutError)):
            (consume.__wrapped__ if transport == "fixture" else consume)(
                timeout=0.5 if transport == "fixture" else 0.15
            )
        assert connected.is_set(), "Deadline must interrupt a connected streaming reader"
        assert time.monotonic() - started < (1.2 if transport == "fixture" else 0.8)
    finally:
        server.shutdown()
        server.server_close()


def test_json_checkpoint_survives_partial_write_and_exclusive_collision(tmp_path):
    from contextlib import contextmanager
    from unittest.mock import Mock

    from harness.web_extract import pipeline

    target = tmp_path / "checkpoint.json"
    pipeline.save_json(target, {"committed": True})
    original = target.read_bytes()

    temporary_file = pipeline.tempfile.NamedTemporaryFile

    @contextmanager
    def interrupted_file(**kwargs):
        with temporary_file(**kwargs) as stream:
            def interrupted(text):
                stream.write(text[:5])
                raise KeyboardInterrupt

            writer = Mock(wraps=stream)
            writer.name = stream.name
            writer.write.side_effect = interrupted
            yield writer

    with patch.object(pipeline.tempfile, "NamedTemporaryFile", side_effect=interrupted_file):
        with pytest.raises(KeyboardInterrupt):
            pipeline.save_json(target, {"next": True})
        with pytest.raises(KeyboardInterrupt):
            pipeline.save_json(tmp_path / "new.json", {}, exclusive=True)
    assert target.read_bytes() == original
    assert not (tmp_path / "new.json").exists()
    with pytest.raises(FileExistsError):
        pipeline.save_json(target, {"overwrite": True}, exclusive=True)
    assert target.read_bytes() == original
    assert list(tmp_path.iterdir()) == [target]


def test_repeated_missing_credentials_do_not_exhaust_full_run(tmp_path):
    home = create(tmp_path / "example")
    target = home / "runs/no-key"
    with (
        collection_context(),
        patch.dict("os.environ", {}, clear=True),
        patch("harness.web_extract.pipeline.provider_call") as call,
    ):
        for _ in range(3):
            with pytest.raises(PermissionError, match="Missing credentials"):
                probe(home, ["cloudflare-json"], full=True, run_dir=target)
        assert not (target / "calls.journal.jsonl").exists()
        call.assert_not_called()
    with (
        collection_context(),
        patch("harness.web_extract.pipeline.provider_call", side_effect=accepted) as call,
    ):
        probe(home, ["cloudflare-json"], full=True, run_dir=target)
        assert call.call_count == 3


@pytest.mark.parametrize(
    "method,bad,good",
    [
        ("firecrawl-json", {"data": None}, {"data": {"json": {"sku": "ok"}}}),
        ("scrapfly-product", {"result": None}, {"data": {"identifiers": {"sku": "ok"}}}),
        (
            "scrapfly-product",
            {"result": {"extracted_data": None}},
            {"result": {"extracted_data": {"data": {"identifiers": {"sku": "ok"}}}}},
        ),
        ("diffbot-product", {"objects": None}, {"objects": [{"sku": "ok"}]}),
        (
            "diffbot-product",
            {"objects": [None]},
            {"objects": [{"offerPriceDetails": None, "sku": "ok"}]},
        ),
        ("oxylabs-json", {"results": [None]}, {"results": [{"json": {"sku": "ok"}}]}),
    ],
)
def test_null_native_envelopes_are_safe_at_every_projection_boundary(method, bad, good):
    from harness.web_extract.pipeline import normalize

    assert normalize(method, bad) is None
    assert normalize(method, good)["sku"] == "ok"


def test_encoded_credentials_are_removed_from_retained_exception_messages():
    from urllib.parse import urlencode

    from harness.web_extract.pipeline import redact

    secret = "synthetic+token/with=encoded?parts"
    error = "SSL failure fetching https://api.example.test/?" + urlencode({"token": secret})
    with patch.dict("os.environ", {"DIFFBOT_API_TOKEN": secret}):
        safe = redact({"error": error})["error"]
    assert secret not in safe
    assert urlencode({"token": secret}).split("=", 1)[1] not in safe
    assert "[REDACTED]" in safe


@pytest.mark.parametrize("damage", ["missing", "changed"])
def test_incomplete_direct_resume_rejects_damaged_snapshot_before_dispatch(tmp_path, damage):
    home = create(tmp_path / "example")
    target = home / "runs/snapshot-damage"
    with (
        collection_context(),
        patch(
            "harness.web_extract.pipeline.provider_call",
            side_effect=[accepted(), KeyboardInterrupt],
        ) as call,
    ):
        with pytest.raises(KeyboardInterrupt):
            probe(home, ["cloudflare-json"], full=True, run_dir=target)
    # The in-flight request is unresolved; the snapshot must fail first, without dispatch.
    # Model an older retained run that explicitly binds a source snapshot.
    import harness.web_extract.pipeline as pipeline

    contract = pipeline.read_json(target / "contract.json")
    contract["pipeline_snapshot"] = "execution/pipeline.py"
    pipeline.save_json(target / "contract.json", contract)
    snapshot = target / "execution/pipeline.py"
    snapshot.parent.mkdir(exist_ok=True)
    snapshot.write_bytes(Path(pipeline.__file__).read_bytes())
    snapshot.unlink() if damage == "missing" else snapshot.write_text(
        "# altered execution", encoding="utf-8"
    )
    with collection_context(), patch("harness.web_extract.pipeline.provider_call") as call:
        with pytest.raises(ValueError, match="Frozen execution source changed"):
            probe(home, ["cloudflare-json"], full=True, run_dir=target)
    call.assert_not_called()


@pytest.mark.parametrize(
    "text,route",
    [
        ('{"price":NaN}', "diffbot-product"),
        ('{"nested":[Infinity]}', "scrapfly-product"),
        ('{"price":1e400}', "cloudflare-json"),
    ],
)
def test_nonfinite_native_reply_is_checkpoint_safe(tmp_path, text, route):
    from harness.web_extract.pipeline import provider_call, read_json

    class Response:
        status_code = 200
        headers = {}
        raw = SimpleNamespace(read=lambda *args, **kwargs: text.encode())

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    with (
        patch.dict(
            sys.modules,
            {
                "requests": SimpleNamespace(
                    Session=lambda: SimpleNamespace(
                        post=lambda *args, **kwargs: Response(),
                        cookies=SimpleNamespace(clear=lambda: None),
                    )
                )
            },
        ),
        patch.dict("harness.web_extract.pipeline._RAW_SESSIONS", {}, clear=True),
        patch.dict(
            "os.environ",
            {
                "DIFFBOT_API_TOKEN": "synthetic",
                "SCRAPFLY_API_KEY": "synthetic",
                "CLOUDFLARE_ACCOUNT_ID": "synthetic",
                "CLOUDFLARE_API_TOKEN": "synthetic",
            },
        ),
        patch(
            "harness.web_extract.pipeline.request",
            return_value=HttpResponse(200, "https://example.org", {}, text.encode()),
        ),
    ):
        row = provider_call(route, "<html>frozen</html>", "https://example.org")
    path = tmp_path / "completed-call.json"
    save_json(path, row)
    assert read_json(path)["response"] == {"non_json_response": text}
    assert row["http_status"] == 200 and row["elapsed_seconds"] >= 0


# Both retryable first statuses share the reconciliation path, so they alternate across mutations.
@pytest.mark.parametrize(
    "mutation,first_status",
    [
        ("earlier-logical", 402),
        ("missing-physical", 403),
        ("journal-omission", 402),
        ("successful-retry", 403),
        ("wrong-attempt", 402),
        ("exceeded-budget", 403),
        ("missing-journal", 402),
    ],
)
def test_aggregation_reconciles_retry_history_and_final_selection(tmp_path, mutation, first_status):
    import json
    from copy import deepcopy

    from harness.web_extract.pipeline import digest, read_json

    home = create(tmp_path / "example")
    run = home / "runs/example-v1"
    manifest = read_json(run / "manifest.json")
    contract = read_json(run / "contract.json")
    contract["access_retry_limit"] = 1
    save_json(run / "contract.json", contract)
    manifest["contract_sha256"] = digest((run / "contract.json").read_bytes())
    entry = manifest["calls"][-1]
    first = read_json(run / entry["path"])
    first.update(state="response_received", http_status=first_status, physical_attempt=1)
    save_json(run / entry["path"], first)
    entry["sha256"] = digest((run / entry["path"]).read_bytes())
    final = {
        **first,
        "physical_attempt": 2,
        "http_status": 200,
        "elapsed_seconds": 0.2,
        "retry_execution_seconds": first["elapsed_seconds"],
        "compatibility": "structured_output",
        "response": {"json": {"sku": "recovered"}},
    }
    path = run / "calls/final.json"
    save_json(path, final)
    last = {"path": "calls/final.json", "sha256": digest(path.read_bytes())}
    manifest["physical_calls"] = deepcopy(manifest["calls"]) + [last]
    manifest["calls"][-1] = last
    journal = run / "calls.journal.jsonl"
    journal.write_text(
        "".join(json.dumps(e) + "\n" for e in manifest["physical_calls"]), encoding="utf-8"
    )
    save_json(run / "manifest.json", manifest)
    with patch(
        "harness.web_extract.pipeline.access_blocker",
        side_effect=AssertionError("Do not reclassify legacy evidence"),
    ):
        assert load_run(run)[1][-1]["physical_attempt"] == 2
    if mutation == "missing-journal":
        journal.unlink()
    elif mutation == "exceeded-budget":
        contract["access_retry_limit"] = 0
        save_json(run / "contract.json", contract)
        manifest["contract_sha256"] = digest((run / "contract.json").read_bytes())
    elif mutation == "earlier-logical":
        manifest["calls"][-1] = entry
    elif mutation == "missing-physical":
        manifest["physical_calls"].remove(entry)
    elif mutation == "journal-omission":
        journal.write_text(
            "".join(json.dumps(e) + "\n" for e in manifest["physical_calls"][:-1]), encoding="utf-8"
        )
    elif mutation == "wrong-attempt":
        final["physical_attempt"] = 3
        save_json(path, final)
        last["sha256"] = digest(path.read_bytes())
    else:
        first.update(http_status=200, compatibility="structured_output")
        save_json(run / entry["path"], first)
        manifest["physical_calls"][-2]["sha256"] = digest((run / entry["path"]).read_bytes())
    save_json(run / "manifest.json", manifest)
    with pytest.raises(ValueError, match="final physical|attempt sequence|journal|retry|Retry"):
        load_run(run)


@pytest.mark.parametrize("wire", ["json", "text"])
def test_zyte_basic_encoding_is_retained_privately_and_removed_from_public_view(tmp_path, wire):
    import base64
    import json

    from harness.web_extract.pipeline import provider_call, read_json

    secret = "zyte-synthetic-secret-for-regression"
    encoded = base64.b64encode((secret + ":").encode()).decode()
    text = "Upstream diagnostic: Basic " + encoded
    body = json.dumps({"message": text}).encode() if wire == "json" else text.encode()
    with (
        patch.dict("os.environ", {"ZYTE_API_KEY": secret}),
        patch(
            "harness.web_extract.pipeline.request",
            return_value=HttpResponse(502, "https://example.org", {}, body),
        ),
    ):
        row = provider_call("zyte-product", "<html>frozen</html>", "https://example.org")
        path = tmp_path / "retained.json"
        save_json(path, row)
        from harness.web_extract.pipeline import redact

        public = redact(row)
    assert row["response_text"].encode() == body
    assert encoded not in json.dumps(public) and secret not in json.dumps(public)
    assert path.stat().st_mode & 0o777 == 0o600
    assert "[REDACTED]" in json.dumps(public)
    assert read_json(path)["response_text"] == row["response_text"]


def test_zyte_basic_encoding_is_private_and_omitted_from_public_transport_errors(tmp_path):
    import base64
    import json

    from harness.web_extract.pipeline import read_json

    home = create(tmp_path / "example")
    target = home / "runs/encoded-denial"
    secret = "zyte-synthetic-secret-for-regression"
    encoded = base64.b64encode((secret + ":").encode()).decode()
    with (
        patch("harness.web_extract.pipeline.validate_dataset"),
        patch("harness.web_extract.pipeline.load_runtime_env"),
        patch.dict("os.environ", {"ZYTE_API_KEY": secret}),
        patch("harness.web_extract.pipeline.request", side_effect=RuntimeError("Basic " + encoded)),
    ):
        probe(home, ["zyte-product"], full=True, run_dir=target)
    calls = list((target / "calls").glob("*.json"))
    assert len(calls) == 3
    for path in calls:
        from harness.web_extract.report import project_evidence_view

        row = read_json(path)
        assert row["error"] == "Basic " + encoded
        assert row["publication_redactions"]
        public, _ = project_evidence_view("public-evidence/transport.json", path.read_bytes(),
            role="native_response", content_format="json")
        assert encoded.encode() not in public and secret.encode() not in public
        assert json.loads(public)["error"] == "Basic [REDACTED]"


@pytest.mark.parametrize(
    "mutation",
    [
        "duplicate",
        "wrong-attempt",
        "boolean-attempt",
        "wrong-method",
        "wrong-case",
        "incomplete-journal",
    ],
)
def test_invalid_partial_history_stops_before_any_resumed_provider_call(tmp_path, mutation):
    import json

    from harness.web_extract.pipeline import digest, read_json

    home = create(tmp_path / "example")
    target = home / "runs/paused"
    denied = {
        "state": "response_received",
        "http_status": 402,
        "response": {"error": "Insufficient credits"},
    }
    with (
        collection_context(),
        patch("harness.web_extract.pipeline.provider_call", return_value=denied),
    ):
        with pytest.raises(PermissionError):
            probe(home, ["cloudflare-json"], full=True, run_dir=target)
    journal = target / "calls.journal.jsonl"
    entries = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
    assert len(entries) == 1 and not (target / "inflight.json").exists()
    if mutation == "duplicate":
        entries.append(dict(entries[0]))
    elif mutation != "incomplete-journal":
        path = target / entries[0]["path"]
        row = read_json(path)
        row[
            {
                "wrong-attempt": "physical_attempt",
                "boolean-attempt": "physical_attempt",
                "wrong-method": "method",
                "wrong-case": "case_id",
            }[mutation]
        ] = (
            3
            if mutation == "wrong-attempt"
            else True
            if mutation == "boolean-attempt"
            else "outside-frozen-scope"
        )
        save_json(path, row)
        entries[0]["sha256"] = digest(path.read_bytes())
    raw = "".join(json.dumps(row) + "\n" for row in entries)
    journal.write_text(
        raw.rstrip("\n") if mutation == "incomplete-journal" else raw, encoding="utf-8"
    )
    with (
        collection_context(),
        patch("harness.web_extract.pipeline.provider_call", side_effect=accepted) as dispatch,
    ):
        with pytest.raises(ValueError, match="inventory|sequence|scope|journal"):
            probe(home, ["cloudflare-json"], full=True, run_dir=target)
        dispatch.assert_not_called()
    assert not (target / "manifest.json").exists()


@pytest.mark.parametrize(
    "entry", ["prepare", "reproduce", "report", "example", "score", "materialize"]
)
def test_generated_outputs_are_rejected_inside_source_before_any_write(tmp_path, entry):
    from harness.web_extract import example, pipeline, report

    root = tmp_path / "repository"
    root.mkdir()
    output = root / "generated"
    with (
        patch.object(pipeline, "ROOT", root),
        patch.object(pipeline, "request") as network,
        pytest.raises(ValueError, match="outside the source repository"),
    ):
        if entry == "prepare":
            pipeline.prepare(output)
        elif entry == "reproduce":
            pipeline.reproduce(output)
        elif entry == "report":
            report.build(output, tmp_path / "absent.json", home=tmp_path)
        elif entry == "example":
            example.create(output)
        elif entry == "materialize":
            from harness.web_extract.dataset import materialize

            materialize(output, {})
        else:
            pipeline.score_run(tmp_path, output)
    network.assert_not_called()
    assert list(root.iterdir()) == []


@pytest.mark.parametrize("artifact", ["calls", "calls.journal.jsonl", "execution/pipeline.py"])
def test_resume_rejects_symlinked_storage_before_dispatch(tmp_path, artifact):
    home = create(tmp_path / "example")
    target = home / "runs/unsafe-storage"
    target.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    link = target / artifact
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(external if artifact == "calls" else external / "uncreated")
    with collection_context(), patch("harness.web_extract.pipeline.provider_call") as dispatch:
        with pytest.raises(ValueError, match="Unsafe output"):
            probe(home, ["cloudflare-json"], full=True, run_dir=target)
        dispatch.assert_not_called()
    assert list(external.iterdir()) == []


@pytest.mark.parametrize("secret", ["abc123", "a/b?", "a"])
def test_short_active_credentials_are_redacted_without_corrupting_ids(monkeypatch, secret):
    import base64
    from urllib.parse import quote, quote_plus

    from harness.web_extract.pipeline import redact

    monkeypatch.setenv("ZYTE_API_KEY", secret)
    forms = {
        secret,
        quote(secret, safe=""),
        quote_plus(secret, safe=""),
        base64.b64encode((secret + ":").encode()).decode(),
    }
    for form in forms:
        assert redact({"error": "Authorization: Basic " + form})["error"].endswith("[REDACTED]")
        assert redact({"url": "https://example.org/?key=" + form})["url"].endswith("[REDACTED]")
    assert redact({"method": "zyte-product", "case_id": "1a2b3c", "state": "call_error"}) == {
        "method": "zyte-product",
        "case_id": "1a2b3c",
        "state": "call_error",
    }


@pytest.mark.parametrize(
    "message,blocked",
    [("Insufficient credits", True), ("Invalid API key", True), ("Rate limit", False)],
)
def test_plain_text_429_denials_pause_without_confusing_transient_limits(
    tmp_path, message, blocked
):
    home = create(tmp_path / "example")
    response = {"http_status": 429, "response": {"non_json_response": message}}
    with (
        collection_context(),
        patch("harness.web_extract.pipeline.provider_call", return_value=response) as call,
    ):
        if blocked:
            with pytest.raises(PermissionError):
                probe(home, ["cloudflare-json"], full=True)
            assert call.call_count == 1
        else:
            probe(home, ["cloudflare-json"], full=True)
            assert call.call_count == 3


def test_new_versioned_cohort_checks_dataset_manifest_without_page_fetches(tmp_path):
    home = create(tmp_path / "example")
    base = "https://snapshot.example/frozen"
    from harness.web_extract.snapshots import inventory

    with collection_context():
        version, cases = inventory(home)
    receipt = {
        "hosting_provider": "cloudflare",
        "mode": "dataset_manifest",
        "html_inventory_sha256": version,
        "case_count": len(cases),
        "manifest_url": "https://snapshot.example/snapshots.json",
        "manifest_sha256": "a" * 64,
        "huggingface": {"repository": "owner/data", "revision": "b" * 40},
        "fixture_base": base,
    }
    with (
        collection_context(),
        patch("harness.web_extract.snapshots.check_manifest", return_value=receipt) as manifest,
        patch("harness.web_extract.snapshots.managed_cloudflare", return_value=True),
        patch(
            "harness.web_extract.snapshots.deployment_proof", return_value={"scope": "deployment"}
        ),
        patch("harness.web_extract.pipeline.qualify_fixture") as page,
        patch("harness.web_extract.pipeline.provider_call", side_effect=accepted) as call,
    ):
        result = probe(
            home,
            ["cloudflare-json"],
            full=True,
            run_dir=home / "runs/versioned",
            fixture_base=base,
            fixture_suffix="",
            snapshot_manifest=receipt,
        )
    assert call.call_count == 3
    assert manifest.call_count == 2
    page.assert_not_called()
    assert len(load_run(result)[1]) == 3


def test_changed_dataset_snapshot_blocks_native_calls_and_repair(tmp_path):
    home = create(tmp_path / "example")
    base = "https://snapshot.example/frozen"
    receipt = {
        "manifest_url": "https://snapshot.example/snapshots.json",
        "manifest_sha256": "a" * 64,
        "huggingface": {"repository": "owner/data", "revision": "b" * 40},
        "fixture_base": base,
    }
    from harness.web_extract.repair import fixture_check

    with (
        collection_context(),
        patch(
            "harness.web_extract.snapshots.check_manifest",
            return_value={**receipt, "manifest_sha256": "changed"},
        ),
        patch("harness.web_extract.pipeline.provider_call") as call,
    ):
        with pytest.raises(ValueError, match="snapshot manifest changed"):
            probe(
                home,
                ["cloudflare-json"],
                full=True,
                run_dir=home / "runs/changed",
                fixture_base=base,
                fixture_suffix="",
                snapshot_manifest=receipt,
            )
        call.assert_not_called()
        with pytest.raises(ValueError, match="snapshot manifest changed"):
            fixture_check(home, base, ["any-case"], snapshot_manifest=receipt)


@pytest.mark.parametrize(
    "changed,hosting_provider",
    [(False, "external"), (False, "cloudflare"), (False, None), (True, "external")],
)
def test_external_manifest_does_not_replace_page_audit_during_collection(
    tmp_path, changed, hosting_provider
):
    from harness.web_extract import snapshots
    from tests.web_extract.snapshot_inputs import serve_input

    home = create(tmp_path / "external-inputs")
    base = "https://external.example"
    with collection_context():
        version, cases = snapshots.inventory(home)
    receipt = {
        "mode": "dataset_manifest",
        "manifest_url": base + "/snapshots.json",
        "manifest_sha256": "a" * 64,
        "huggingface": {"repository": "owner/data", "revision": "b" * 40},
        "html_inventory_sha256": version,
        "case_count": len(cases),
        "fixture_base": base,
    }
    calls = []

    def qualify(home, base, cid, **kwargs):
        calls.append(cid)
        if changed:
            raise ValueError("Remote fixture differs")
        return serve_input(home, base, cid)

    with (
        collection_context(),
        patch("harness.web_extract.snapshots.check_manifest", return_value=receipt),
        patch("harness.web_extract.snapshots.managed_cloudflare", return_value=False),
        patch("harness.web_extract.pipeline.qualify_fixture", side_effect=qualify),
        patch("harness.web_extract.pipeline.provider_call", side_effect=accepted) as provider,
    ):
        options = dict(
            full=True,
            run_dir=tmp_path / "external-run",
            fixture_base=base,
            native_options={"input_route": "url"},
            snapshot_manifest={
                **receipt,
                **({"hosting_provider": hosting_provider} if hosting_provider else {}),
            },
        )
        if changed:
            with pytest.raises(ValueError, match="Remote fixture differs"):
                probe(home, ["cloudflare-json"], **options)
            provider.assert_not_called()
        else:
            probe(home, ["cloudflare-json"], **options)
            assert len(calls) == 2 * provider.call_count == 6


@pytest.mark.parametrize("method", ["diffbot-product", "scrapfly-product"])
def test_pooled_api_connections_never_inherit_response_cookies(method, monkeypatch):
    import io
    from email.message import Message

    import requests
    from requests.adapters import BaseAdapter

    from harness.web_extract.pipeline import provider_call

    sent = []

    class Adapter(BaseAdapter):
        def send(self, request, **kwargs):
            sent.append(request.headers.get("Cookie"))
            response = requests.Response()
            response.status_code = 200
            response.url = request.url
            response.request = request
            message = Message()
            message.add_header("Set-Cookie", "previous_page=one; Path=/")

            class Body(io.BytesIO):
                _original_response = SimpleNamespace(msg=message)

                def read(self, size=-1, decode_content=False):
                    return super().read(size)

            response.raw = Body(b"{}")
            return response

        def close(self):
            pass

    session = requests.Session()
    session.mount("https://", Adapter())
    monkeypatch.setenv("DIFFBOT_API_TOKEN", "synthetic")
    monkeypatch.setenv("SCRAPFLY_API_KEY", "synthetic")
    with patch.dict("harness.web_extract.pipeline._RAW_SESSIONS", {method: session}, clear=True):
        for _ in range(2):
            result = provider_call(method, "<p>Frozen</p>", "https://example.org")
            assert session.cookies.get("previous_page") == "one"
            assert result["request"]["cookie_policy"] == "no_inherited_api_cookies"
    assert sent == [None, None]


def denial_inputs(tmp_path, same_site=False):
    from harness.web_extract.pipeline import digest, read_json

    home = create(tmp_path / "denial-example")
    truth_path = home / "dataset/dataset/ground-truth.json"
    truth = read_json(truth_path)
    first = sorted(truth)[0]
    fourth = "4" * 64
    truth[fourth] = dict(truth[first])
    (home / "dataset/html" / (fourth + ".html")).write_bytes(
        (home / "dataset/html" / (first + ".html")).read_bytes()
    )
    for i, cid in enumerate(sorted(truth)):
        truth[cid]["url"] = "https://" + ("same" if same_site else str(i)) + ".example/product"
    save_json(truth_path, truth)
    manifest = read_json(home / "dataset/manifest.json")
    for path in (truth_path, home / "dataset/html" / (fourth + ".html")):
        manifest["files"][path.relative_to(home / "dataset").as_posix()] = {
            "sha256": digest(path.read_bytes()),
            "bytes": path.stat().st_size,
        }
    manifest["cases"] = 4
    save_json(home / "dataset/manifest.json", manifest)
    return home


@pytest.mark.parametrize("denial", ["Forbidden", "API failed to fetch target URL: forbidden"])
def test_three_distinct_site_403s_pause_and_resume_only_the_stopping_case(tmp_path, denial):
    from harness.web_extract.pipeline import read_json

    home = denial_inputs(tmp_path)
    run = home / "runs/repeated-denials"
    with (
        collection_context(),
        patch(
            "harness.web_extract.pipeline.provider_call",
            return_value={"http_status": 403, "response": {"error": denial}},
        ) as call,
    ):
        with pytest.raises(PermissionError, match="repeated_http_403"):
            probe(home, ["cloudflare-json"], full=True, run_dir=run)
        assert call.call_count == 3
    blocked = read_json(run / "access-blocked.json")
    assert blocked["reason"] == "repeated_http_403" and blocked["remaining_logical_cases"] == 1
    assert len(blocked["source_sites"]) == 3
    original = {p: p.read_bytes() for p in (run / "calls").glob("*.json")}
    with (
        collection_context(),
        patch("harness.web_extract.pipeline.provider_call", side_effect=accepted) as call,
    ):
        probe(home, ["cloudflare-json"], full=True, run_dir=run)
        assert call.call_count == 2
    assert all(p.read_bytes() == raw for p, raw in original.items())
    with patch(
        "harness.web_extract.pipeline.access_blocker",
        side_effect=AssertionError("Current classifier must not validate history"),
    ):
        _, rows = load_run(run)
    assert len(rows) == 4
    assert sum(r.get("physical_attempt") == 2 for r in rows) == 1


@pytest.mark.parametrize(
    "same_site,statuses",
    [(True, [403] * 4), (False, [403, 200, 200, 200]), (False, [403, 403, 200, 403])],
)
def test_single_target_and_interrupted_403_sequences_keep_running(tmp_path, same_site, statuses):
    home = denial_inputs(tmp_path, same_site)
    run = home / "runs/page-denials"
    replies = [
        {
            "http_status": status,
            "response": {"result": {"sku": "ok"}}
            if status == 200
            else {"error": "access denied by target firewall"},
        }
        for status in statuses
    ]
    with (
        collection_context(),
        patch("harness.web_extract.pipeline.provider_call", side_effect=replies) as call,
    ):
        probe(home, ["cloudflare-json"], full=True, run_dir=run)
        assert call.call_count == 4
    assert not (run / "access-blocked.json").exists()


def test_recorded_retry_eligibility_survives_classifier_changes(tmp_path):
    from harness.web_extract.pipeline import read_json

    home = create(tmp_path / "example")
    run = home / "runs/stamped-retry"
    with (
        collection_context(),
        patch(
            "harness.web_extract.pipeline.provider_call",
            return_value={
                "http_status": 403,
                "response": {"error": "API access is not enabled for this account"},
            },
        ),
    ):
        with pytest.raises(PermissionError):
            probe(home, ["cloudflare-json"], full=True, run_dir=run)
    with (
        collection_context(),
        patch("harness.web_extract.pipeline.access_blocker", return_value=None),
        patch("harness.web_extract.pipeline.provider_call", side_effect=accepted) as call,
    ):
        probe(home, ["cloudflare-json"], full=True, run_dir=run)
        assert call.call_count == 3
    with patch(
        "harness.web_extract.pipeline.access_blocker",
        side_effect=AssertionError("Do not reclassify retained evidence"),
    ):
        _, rows = load_run(run)
    assert rows[0]["physical_attempt"] == 2
    assert read_json(run / "contract.json")["access_policy"]["receipt"] == "access-denial/1"


@pytest.mark.parametrize("damage", ["missing", "unknown", "not-a-stop"])
def test_current_retry_history_requires_its_recorded_stop_decision(tmp_path, damage):
    import json

    from harness.web_extract.pipeline import digest, read_json

    home = create(tmp_path / "example")
    run = home / "runs/recorded-stop"
    with (
        collection_context(),
        patch(
            "harness.web_extract.pipeline.provider_call",
            return_value={"http_status": 402, "response": {}},
        ),
    ):
        with pytest.raises(PermissionError):
            probe(home, ["cloudflare-json"], full=True, run_dir=run)
    with (
        collection_context(),
        patch("harness.web_extract.pipeline.provider_call", side_effect=accepted),
    ):
        probe(home, ["cloudflare-json"], full=True, run_dir=run)
    manifest = read_json(run / "manifest.json")
    entry = manifest["physical_calls"][0]
    row = read_json(run / entry["path"])
    if damage == "missing":
        row.pop("access_denial")
    else:
        row["access_denial"] = "unrecognized-policy" if damage == "unknown" else None
    save_json(run / entry["path"], row)
    entry["sha256"] = digest((run / entry["path"]).read_bytes())
    save_json(run / "manifest.json", manifest)
    (run / "calls.journal.jsonl").write_text(
        "".join(json.dumps(item) + "\n" for item in manifest["physical_calls"]), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="receipt is missing|Invalid retained|Retry is outside"):
        load_run(run)


@pytest.mark.parametrize(
    "title,detail,blocked",
    [
        (
            "QUOTA_EXCEEDED",
            "You have reached your plan's quota. Upgrade your plan to continue.",
            True,
        ),
        ("LIMIT_REACHED", "Your subscription quota has been exhausted.", True),
        ("RATE_LIMITED", "Too many requests. Try again later.", False),
    ],
)
def test_problem_details_account_quota_stops_before_remaining_dispatch(
    tmp_path, title, detail, blocked
):
    home = create(tmp_path / "cohort")
    response = {"http_status": 429, "response": {"status": 429, "title": title, "detail": detail}}
    with (
        collection_context(),
        patch("harness.web_extract.pipeline.provider_call", return_value=response) as call,
    ):
        if blocked:
            with pytest.raises(PermissionError, match="quota_or_permission"):
                probe(home, ["cloudflare-json"], full=True)
            assert call.call_count == 1
        else:
            probe(home, ["cloudflare-json"], full=True)
            assert call.call_count == 3

@pytest.mark.parametrize('method,engine,native,reason', [
    ('firecrawl-oss-json', 'firecrawl',
     {'http_status': 402, 'response': {'error': 'Payment required'}}, 'quota_or_payment'),
    ('firecrawl-oss-json', 'firecrawl',
     {'http_status': 401, 'response': {'error': 'Invalid API key'}}, 'authentication'),
    ('crawl4ai-json', 'crawl4ai', {'extracted_content': [
        {'tags': ['error'], 'error': False, 'content': 'Invalid API key'}]}, 'authentication'),
])
def test_native_denial_stops_collection_and_retries_only_the_stopping_call(
    tmp_path, method, engine, native, reason
):
    from harness.web_extract import self_hosted
    from harness.web_extract.pipeline import read_json

    home = create(tmp_path / 'native-denial')
    run = home / 'runs/native-denial'
    identity = {'engine': engine, 'version': 'synthetic', 'model': 'synthetic',
                'model_base': 'https://model.example',
                'implementation_sha256': 'a' * 64, 'environment_sha256': 'b' * 64}
    options = {'endpoint': 'https://extract.example', 'runtime_identity': identity}
    with patch.object(self_hosted, 'validate_input'), \
            patch.object(self_hosted, 'runtime_identity', return_value=identity), \
            patch.object(self_hosted, 'firecrawl_extract', return_value=(None, native)), \
            patch.object(self_hosted, 'crawl', new=AsyncMock(
                return_value=(None, native))):
        response = self_hosted.worker({'engine': engine, 'expected_runtime': identity})
    assert response['native'] == native
    with collection_context(), patch.dict('os.environ', {'EXTRACTION_API_KEY': 'synthetic'}), \
            patch('harness.web_extract.pipeline.provider_call',
                  return_value={'http_status': 200, 'response': response}) as call:
        with pytest.raises(PermissionError):
            probe(home, [method], full=True, run_dir=run, native_options=options)
        assert call.call_count == 1
    assert read_json(run / 'access-blocked.json')['reason'] == reason
    success = {'http_status': 200, 'response': {'success': True, 'data': {'sku': 'value'}}}
    with collection_context(), patch.dict('os.environ', {'EXTRACTION_API_KEY': 'synthetic'}), \
            patch('harness.web_extract.pipeline.provider_call', return_value=success) as call:
        probe(home, [method], full=True, run_dir=run, native_options=options)
        assert call.call_count == 3
    assert len(read_json(run / 'manifest.json')['physical_calls']) == 4


def test_page_text_cannot_masquerade_as_native_account_denial():
    from harness.web_extract.self_hosted import native_failure

    native = {'extracted_content': [{'price': 'Quota exceeded', 'sku': 'Invalid API key'}]}
    assert native_failure('crawl4ai', native) is None
    assert access_blocker({'method': 'crawl4ai-json', 'http_status': 200,
                           'response': {'success': False, 'native': native}}) is None


@pytest.mark.parametrize('payload', [None, [], 'valid non-object JSON'])
def test_non_object_native_response_is_checkpointed_and_not_replayed(tmp_path, payload):
    home = create(tmp_path / 'native-non-object')
    run = home / 'runs/native-non-object'
    method = 'crawl4ai-json'
    options = {'endpoint': 'https://extract.example', 'runtime_identity': {
        'engine': 'crawl4ai', 'version': 'synthetic', 'model': 'synthetic',
        'model_base': 'https://model.example', 'implementation_sha256': 'a' * 64,
        'environment_sha256': 'b' * 64,
    }}
    with collection_context(), patch.dict('os.environ', {'EXTRACTION_API_KEY': 'synthetic'}), \
            patch('harness.web_extract.pipeline.provider_call',
                  return_value={'http_status': 200, 'response': payload}) as call:
        probe(home, [method], full=True, run_dir=run, native_options=options)
        assert call.call_count == 3
    rows = load_run(run)[1]
    assert len(rows) == 3
    assert all(row['response'] == payload for row in rows)
    assert all(row['normalized_fields'] is None for row in rows)
    with collection_context(), patch.dict('os.environ', {'EXTRACTION_API_KEY': 'synthetic'}), \
            patch('harness.web_extract.pipeline.provider_call') as call:
        probe(home, [method], full=True, run_dir=run, native_options=options)
        call.assert_not_called()


def test_quotation_validation_failure_is_retained_without_stopping_or_retrying(tmp_path):
    home = create(tmp_path / 'quotation-failure')
    run = home / 'runs/quotation-failure'
    method = 'crawl4ai-json'
    options = {'endpoint': 'https://extract.example', 'runtime_identity': {
        'engine': 'crawl4ai', 'version': 'synthetic', 'model': 'synthetic',
        'model_base': 'https://model.example', 'implementation_sha256': 'a' * 64,
        'environment_sha256': 'b' * 64,
    }}
    failure = {'success': False, 'error':
               'Extract quotation marks. ValidationError: set_item_not_hashable'}
    success = {'success': True, 'data': {'sku': 'value'}}
    with collection_context(), patch.dict('os.environ', {'EXTRACTION_API_KEY': 'synthetic'}), \
            patch('harness.web_extract.pipeline.provider_call', side_effect=[
                {'http_status': 200, 'response': failure},
                {'http_status': 200, 'response': success},
                {'http_status': 200, 'response': success},
            ]) as call:
        probe(home, [method], full=True, run_dir=run, native_options=options)
        assert call.call_count == 3
    rows = load_run(run)[1]
    assert rows[0]['response'] == failure
    assert rows[0]['access_denial'] is None
    assert rows[0]['normalized_fields'] is None
    assert not (run / 'access-blocked.json').exists()
    with collection_context(), patch.dict('os.environ', {'EXTRACTION_API_KEY': 'synthetic'}), \
            patch('harness.web_extract.pipeline.provider_call') as call:
        probe(home, [method], full=True, run_dir=run, native_options=options)
        call.assert_not_called()


# Account denials pause collection; target-page, extraction and ambiguous 403 errors do not, even
# when their text mentions accounts, keys, plans or credits. Each row is one distinct wording rule.
@pytest.mark.parametrize(
    "status,response,expected",
    [
        (200, {"success": False, "error": "Target page blocked"}, None),
        (403, {"success": False, "error": "Download failed: forbidden"}, None),
        (429, {"success": False, "error": "Target page mentions credits"}, None),
        (200, {"success": False, "error": "session expired"}, None),
        (200, {"success": False, "error": "ValidationError after extracting quotation marks"},
         None),
        (200, {"success": False, "error": "Failed to extract quotations"}, None),
        (200, {"success": False, "error": "Failed to extract an aliquota field"}, None),
        (200, {"success": False, "error": "Quota exceeded"}, "quota_or_permission"),
        (429, {"error": "insufficient_quota"}, "quota_or_permission"),
        (429, {"error": "quota_exceeded"}, "quota_or_permission"),
        (429, {"error": "Account quotas exhausted"}, "quota_or_permission"),
        (
            200,
            {"success": False, "error": "page could not load",
             "content": "account balance upgrade credits"},
            None,
        ),
        (200, {"error": "Cannot extract credit card field"}, None),
        (403, {"error": "Cannot extract API key field"}, None),
        (429, {"error": "Cannot extract token field"}, None),
        (200, {"error": "Cannot extract plan field"}, None),
        (403, {"error": "API failed to fetch target URL: forbidden"}, None),
        (429, {"error": "Account API failed to fetch target URL: forbidden"}, None),
        (200, {"error": "Provider API response does not include required key"}, None),
        (403, {"error": "Failed to fetch target URL: access denied by target firewall"}, None),
        (429, {"error": "Target page has a plan field; forbidden by target firewall"}, None),
        (200, {"error": "The API key field was not included in the extracted response"}, None),
        (403, {"error": "Target page forbidden"}, None),
        (403, {"error": ""}, None),
        (403, {"error": "Forbidden"}, None),
        (403, {"error": "Access denied"}, None),
        (403, {"error": "Permission denied"}, None),
        (200, {"error": "Insufficient credits to fetch target URL"}, "quota_or_permission"),
        (200, {"error": "Invalid API key while fetching target page"}, "authentication"),
        (402, {"error": "Invalid API key while fetching target page"}, "quota_or_payment"),
        (401, {"error": "Failed to fetch target"}, "authentication"),
        (402, {"error": "Target page blocked"}, "quota_or_payment"),
        (429, {"error": "Your credit balance is too low"}, "quota_or_permission"),
        (403, {"error": "API access is not enabled for this account"}, "permission"),
        (403, {"error": "Your plan does not include this endpoint"}, "permission"),
        (403, {"error": "Permission denied: your key cannot fetch this resource"}, "permission"),
        (403, {"error": "Account is disabled"}, "permission"),
        (403, {"error": "Forbidden for your account"}, "permission"),
        (403, {"error": "API permissions are not enabled"}, "permission"),
        (403, {"error": "This token is not authorized to fetch this resource"}, "permission"),
    ],
)
def test_access_blocker_separates_account_denials_from_target_errors(status, response, expected):
    assert access_blocker({"http_status": status, "response": response}) == expected
