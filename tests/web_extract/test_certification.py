"""Public certified entry-point contracts and native-interface scope."""

import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from harness.cli import certified_main as main
from harness.web_extract.certification import create_plan
from harness.web_extract.example import create
from harness.web_extract.pipeline import read_json

pytestmark = pytest.mark.usefixtures("stubbed_serial_collection")


@pytest.mark.parametrize("options,expected", [([], 1), (["--concurrency", "4"], 4)])
def test_public_plan_defaults_to_isolation_and_keeps_explicit_quality_parallelism(
    tmp_path, monkeypatch, options, expected
):
    from harness.web_extract import certification, cli

    received = {}

    def capture(*args, **kwargs):
        received.update(kwargs)

    monkeypatch.setattr(certification, "create_plan", capture)
    cli.main(["--home", str(tmp_path), "plan", "--methods", "firecrawl-json",
              "--output", str(tmp_path / "plan.json"), *options])
    assert received["concurrency"] == expected
    assert received["serial_reason"].strip()
    assert received["execution_purpose"] == "quality"


@pytest.mark.parametrize("arguments", [
    ["web-extract", "--home", "HOME", "run", "--method", "m"],
    ["web-extract", "run", "--home", "HOME", "--method", "m"],
])
def test_run_stage_forwards_home_and_arguments_to_certified_collection(
    tmp_path, monkeypatch, arguments
):
    from harness.cli import main as webstone
    from harness.web_extract import certification

    received = []
    monkeypatch.setattr(certification, "main", received.append)
    webstone([str(tmp_path) if value == "HOME" else value for value in arguments])
    assert received == [["--home", str(tmp_path), "--method", "m"]]


def test_track_help_lists_the_run_stage(capsys):
    from harness.cli import main as webstone

    with pytest.raises(SystemExit) as stopped:
        webstone(["web-extract", "--help"])
    assert stopped.value.code == 0
    assert "run" in capsys.readouterr().out.split("{", 1)[1].split("}", 1)[0].split(",")


def test_certified_default_keeps_webfetch_arguments():
    with patch("harness.web_fetch.certification.main", return_value="legacy") as run:
        assert main(["--profile", "external.json"]) == "legacy"
    run.assert_called_once_with(["--profile", "external.json"])


def test_certified_extract_routes_to_native_track():
    with patch("harness.web_extract.certification.main", return_value="native") as run:
        assert main(["--track", "web-extract", "--profile", "external.json"]) == "native"
    run.assert_called_once_with(["--profile", "external.json"])


@pytest.mark.parametrize("method", ["brightdata-scrapers", "browserbase-stagehand"])
def test_site_specific_extractor_is_not_an_archived_html_participant(method):
    with tempfile.TemporaryDirectory() as d:
        with pytest.raises(ValueError, match="complete extraction interfaces"):
            create_plan(Path(d), [method], Path(d) / "plan.json")
        assert not (Path(d) / "plan.json").exists()


def test_default_example_generates_chinese_and_english_notice():
    with tempfile.TemporaryDirectory() as d:
        output = Path(d) / "report"
        create(output)
        manifest = read_json(output / "report-manifest.json")
        assert manifest["languages"] == ["zh"]
        assert manifest["primary_language"] == "zh"
        assert "data-language-notice" in (output / "en/index.html").read_text(encoding="utf-8")
        assert not (output / "en/results.html").exists()


@pytest.mark.parametrize(
    ("native", "expected"),
    [("available", "InStock"), ("sold_out", "OutOfStock"), ("unavailable", "OutOfStock")],
    ids=["scrapfly-available-is-in-stock", "scrapfly-sold-out-is-out-of-stock", "unavailable"],
)
def test_native_stock_labels_preserve_both_stock_directions(native, expected):
    from harness.web_extract.pipeline import normalize

    result = normalize("scrapfly-product", {"data": {"offers": [{"availability": native}]}})
    assert result["availability"] == expected
    assert result[expected] == expected
    assert ({"InStock", "OutOfStock"} - {expected}).isdisjoint(result)


def test_scrapfly_unknown_stock_stays_unknown():
    from harness.web_extract.pipeline import normalize

    result = normalize("scrapfly-product", {"data": {"offers": [{"availability": "preorder"}]}})
    assert not {"InStock", "OutOfStock"} & result.keys()


def test_transport_failure_retains_elapsed_time(tmp_path):
    from harness.web_extract.pipeline import load_run, probe

    home = create(tmp_path / "example")
    clock = [0.0]

    def timeout(*args, **kwargs):
        clock[0] += 5
        raise TimeoutError("Synthetic transport timeout")

    with (
        patch("harness.web_extract.pipeline.validate_dataset"),
        patch("harness.web_extract.pipeline.load_runtime_env"),
        patch("harness.web_extract.pipeline.time.monotonic", side_effect=lambda: clock[0]),
        patch("harness.web_extract.pipeline.provider_call", side_effect=timeout),
        patch.dict(
            "os.environ",
            {"CLOUDFLARE_ACCOUNT_ID": "synthetic", "CLOUDFLARE_API_TOKEN": "synthetic"},
        ),
    ):
        run = probe(home, ["cloudflare-json"], full=True)
    _, rows = load_run(run)
    assert len(rows) == 3
    assert all(r["state"] == "call_error" and r["elapsed_seconds"] == 5 for r in rows)


@pytest.mark.parametrize("payload", [None, [], "invalid", 42])
def test_unexpected_native_envelope_retains_no_fabricated_fields(payload):
    from harness.web_extract.pipeline import normalize

    assert normalize("scrapfly-product", payload) is None


@pytest.mark.parametrize("method", ["firecrawl-json", "oxylabs-json", "browserbase-json"])
def test_certification_rejects_missing_url_fixture_before_dispatch(tmp_path, method):
    from harness.web_extract.certification import run
    from harness.web_extract.pipeline import save_json

    plan = tmp_path / "plan.json"
    save_json(
        plan,
        {
            "participants": {method: {}},
            "timeout_seconds": 120,
            "quality_retries": 0,
            "access_retries_after_repair": 1,
        },
    )
    with patch("harness.web_extract.certification.probe") as calls:
        with pytest.raises(ValueError, match="requires frozen HTTPS fixtures"):
            run(tmp_path, plan, method, tmp_path / "run")
    calls.assert_not_called()
    assert not (tmp_path / "run").exists()


@pytest.mark.parametrize("argv", [["--t", "120"], ["--t120"]])
def test_certified_dispatch_does_not_consume_backend_abbreviations(argv):
    with patch("harness.web_fetch.certification.main", return_value="legacy") as run:
        assert main(argv) == "legacy"
    run.assert_called_once_with(argv)


def test_plan_cli_freezes_common_deadline_and_start_spacing(tmp_path, monkeypatch):
    from harness.web_extract.cli import main as extract
    received = {}
    monkeypatch.setattr("harness.web_extract.certification.create_plan",
                        lambda *args, **kwargs: received.update(kwargs))
    extract(["--home", str(tmp_path), "plan", "--methods", "cloudflare-json",
             "--output", str(tmp_path / "plan.json"), "--timeout-seconds", "180",
             "--minimum-call-interval-seconds", "2"])
    assert received["timeout_seconds"] == 180
    assert received["min_call_interval"] == 2


@pytest.mark.parametrize("seconds", [0, -1, True, 1.5, 3601])
def test_invalid_deadline_fails_before_creating_a_plan(tmp_path, seconds):
    with pytest.raises(ValueError, match="Timeout"):
        create_plan(tmp_path, ["cloudflare-json"], tmp_path / "plan.json",
                    timeout_seconds=seconds)
    assert not (tmp_path / "plan.json").exists()


def test_plan_persists_deadline_and_start_spacing(tmp_path):
    home = create(tmp_path / "example")
    output = tmp_path / "plan.json"
    with (patch("harness.web_extract.certification.validate_dataset"),
          patch("harness.web_extract.certification.input_mode", return_value="live")):
        create_plan(home, ["cloudflare-json"], output,
                    timeout_seconds=180, min_call_interval=2)
    plan = read_json(output)
    assert plan["timeout_seconds"] == 180
    assert plan["participants"]["cloudflare-json"]["minimum_call_interval_seconds"] == 2
