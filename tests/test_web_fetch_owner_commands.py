"""Web Fetch, WCXB and WebMainBench stages reach their owners through the one entry point."""
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.distribution import repository_root
from harness.reporting.templates import resolve_template
from harness.web_fetch import webmainbench_latency_correction as latency
from harness.cli import main, root_commands
from harness.web_fetch.cli import OWNER_COMMANDS, build_parser

ROOT = Path(__file__).resolve().parents[1]
PROG = build_parser().prog
# Every command the public `webstone` entry point routes to an owner.
COMMANDS = {**root_commands(), **OWNER_COMMANDS}
DOCUMENTED_COMMAND_FILES = ("Makefile", "docs/benchmarks.md", "docs/architecture.md",
                            "src/harness/web_fetch/README.md", "src/harness/web_fetch/WEBMAINBENCH.md",
                            "src/harness/web_fetch/HEADLESS.md")
COMMAND_INDEX_FILES = (*DOCUMENTED_COMMAND_FILES, "docs/agent-workflows.md", "configs/report-templates.json")
# A distinctive option each owner declares, so the help cannot come from the router.
OWNER_OPTIONS = {
    "tracks": "--help",
    "skills": "install",
    "datasets": "propose",
    "webfetch": "validate",
    "web-search": "run",
    "web-extract": "prepare",
    "trajectory-replay": "run",
    "browser-use": "run",
    "captcha": "run",
    "workflow": "--profile",
    "results": "--repo",
    "headless-run": "--cohort",
    "headless-observations": "--observation-scope",
    "headless-assemble": "--certificates",
    "headless-check": "--rescore",
    "headless-resources": "--run",
    "review-headless": "--reviewer",
    "review-anomalies": "--reviewer",
    "review-merge": "--supplemental-evidence",
    "review-rebase": "--reviewed-evidence",
    "content-rescore": "source",
    "scoring-revision": "--root-cause",
    "reference-revision": "--root-cause",
    "reference-finalize": "--observations",
    "dynamic-append": "--source",
    "dynamic-merge": "--reference",
    "native-dns": "destination",
    "report-revision-check": "--authority-root",
    "diagnostic-check": "--deployed-archive",
    "site-bundle-check": "archive",
    "site-package": "--cached-content",
    "site-publish": "--operation-journal",
    "site-verify": "--expected-archive",
    "import-env": "--target",
    "wcxb-select": "--qualified-test",
    "wcxb-latency": "--candidate",
    "wcxb-visual": "--browser-binary",
    "wcxb-publish": "--package-only",
    "webmainbench-select": "--seed",
    "webmainbench-review": "--single-shard",
    "webmainbench-assemble": "--review",
    "webmainbench-check": "--profile",
    "webmainbench-audit": "--source-dataset",
    "webmainbench-case-correction": "--correction",
    "webmainbench-case-rescore": "--corrected-dataset",
    "webmainbench-scoring-correction": "--manifest",
    "webmainbench-teds-correction": "--prior-corrected",
    "webmainbench-teds-review": "--corrected",
    "webmainbench-latency-correction": "--cohort",
    "webmainbench-content-review": "--work",
    "webmainbench-full-assemble": "--variants",
    "webmainbench-full-check": "--authority-root",
}


def run_module(*arguments, cwd):
    path = os.pathsep.join(filter(None, [str(ROOT / "src"), os.environ.get("PYTHONPATH")]))
    return subprocess.run([sys.executable, "-m", "harness.cli", *arguments], cwd=cwd,
                          env={**os.environ, "PYTHONPATH": path}, text=True, capture_output=True)


def test_every_owner_command_is_covered_and_listed_by_top_level_help(tmp_path):
    assert set(OWNER_OPTIONS) == set(COMMANDS)
    result = run_module("--help", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    listed = " ".join(result.stdout.split())
    for name, (_, _, summary) in COMMANDS.items():
        assert name in listed and " ".join(summary.split()) in listed
    for name in ("run", "report", "score", "validate", "accounts", "check", "package", "publish"):
        assert name in listed


def test_command_help_comes_from_its_owner_under_the_public_name(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["caller"])
    for command, option in OWNER_OPTIONS.items():
        with pytest.raises(SystemExit) as stopped:
            main([command, "--help"])
        assert stopped.value.code == 0, command
        printed = capsys.readouterr().out
        assert " ".join(printed.split()).startswith(f"usage: {PROG} {command} "), command
        assert option in printed, command
        assert sys.argv == ["caller"]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(("selection", "option"), [
    (["--benchmark", "webmainbench"], "--scorer-repo"),
    (["--benchmark", "webmainbench", "--certified"], "--cohort"),
    (["--benchmark", "wcxb"], "--evidence-root"),
    ([], "--dataset"),
])
def test_score_stage_reaches_the_selected_benchmark_scorer(selection, option, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as stopped:
        main(["score", *selection, "--help"])
    assert stopped.value.code == 0
    printed = " ".join(capsys.readouterr().out.split())
    assert printed.startswith(f"usage: {PROG} score {' '.join(selection)}".rstrip())
    assert option in printed


def test_router_and_owners_reject_unknown_commands_and_options(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    for arguments, message in (
        (["webmainbench-full-check", str(tmp_path), "--not-an-option"], "--not-an-option"),
        (["validate", "--not-an-option"], "--not-an-option"),
        (["webmainbench-unknown"], "invalid choice"),
    ):
        with pytest.raises(SystemExit) as stopped:
            main(arguments)
        assert stopped.value.code == 2, arguments
        assert message in capsys.readouterr().err, arguments


def test_nested_certify_stage_reaches_the_wcxb_certifier(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as stopped:
        main(["wcxb-latency", "certify", "--help"])
    assert stopped.value.code == 0
    assert "--sample-manifest" in capsys.readouterr().out


def test_sample_selection_forwards_arguments_and_requires_an_output(monkeypatch, capsys, tmp_path):
    calls = []

    def build_manifest(*arguments):
        calls.append(arguments)
        return {"cases": [{}, {}]}

    monkeypatch.setattr("harness.web_fetch.public_benchmark_sample.build_manifest", build_manifest)
    output = tmp_path / "sample.json"
    main(["webmainbench-select", "--source", "parent.jsonl", "--output", str(output), "--size", "2", "--seed", "fixed"])
    assert calls == [(Path("parent.jsonl"), output, 2, "fixed")]
    assert f"{output}: 2 cases" in capsys.readouterr().out

    with pytest.raises(SystemExit) as stopped:
        main(["webmainbench-select", "--source", "parent.jsonl"])
    assert stopped.value.code == 2
    assert "--output" in capsys.readouterr().err
    assert len(calls) == 1


def test_latency_guard_sees_the_runner_through_each_current_entry(monkeypatch):
    listing = "\n".join([
        "101 /venv/bin/python scripts/run_webmainbench_benchmark.py --provider chromium",
        "102 /venv/bin/python -m harness.web_fetch run --benchmark webmainbench --providers chromium",
        "103 /venv/bin/python -m harness.web_fetch webmainbench-score --evidence shard",
        "104 zsh -c python scripts/run_webmainbench_benchmark.py --provider chromium",
        "105 /venv/bin/python -m harness.trajectory_replay run --benchmark curated --suite fixture.json",
        "106 /venv/bin/python -m harness.trajectory_replay.public_webarena.cli --suite fixture.json",
        "107 /venv/bin/python3 /venv/bin/webstone run --benchmark wcxb --providers chromium",
        "108 /venv/bin/python3 /venv/bin/webstone webfetch run --benchmark webmainbench --providers chromium",
        "109 /venv/bin/python3 /venv/bin/webstone trajectory-replay run --benchmark curated",
    ])
    monkeypatch.setattr(latency.subprocess, "run",
                        lambda *args, **kwargs: SimpleNamespace(stdout=listing))
    assert latency.competing_benchmark_pids() == [101, 102, 105, 106, 107, 108, 109]


def frozen_certifier_scripts():
    certifiers = (ROOT / "src/harness/web_fetch/data/latency-certifiers").glob("*.py.txt")
    return sorted({name for path in certifiers
                   for name in re.findall(r"scripts/\w*(?:wcxb|webmainbench)\w*\.py",
                                          path.read_text(encoding="utf-8"))})


def test_scripts_named_by_frozen_certifiers_still_exist_and_run(tmp_path):
    certifiers = list((ROOT / "src/harness/web_fetch/data/latency-certifiers").glob("*.py.txt"))
    assert certifiers
    for script in ("run_benchmark.py", "build_report.py", "check_report.py", "check_report_links.py"):
        assert all(f"scripts/{script}" in path.read_text(encoding="utf-8") for path in certifiers)
        assert (ROOT / "scripts" / script).is_file()
    options = {"scripts/diagnose_webmainbench_moli_tail.py": "--older-version",
               "scripts/run_webmainbench_benchmark.py": "--case-ids-file"}
    assert frozen_certifier_scripts() == sorted(options)
    path = os.pathsep.join(filter(None, [str(ROOT / "src"), os.environ.get("PYTHONPATH")]))
    for script, option in options.items():
        result = subprocess.run([sys.executable, str(ROOT / script), "--help"], cwd=tmp_path,
                                env={**os.environ, "PYTHONPATH": path}, text=True, capture_output=True)
        assert result.returncode == 0, result.stderr
        assert option in result.stdout


def test_reference_finalization_exit_status_reports_an_unverified_result(monkeypatch, capsys):
    monkeypatch.setattr("harness.web_fetch.reference_lifecycle.finalize_reference_checks",
                        lambda *_: {"status": "failed"})
    with pytest.raises(SystemExit) as stopped:
        main(["reference-finalize", "--run-dir", "run", "--observations", "observations.json"])
    assert stopped.value.code == 1
    assert '"failed"' in capsys.readouterr().out


def test_diagnostic_check_requires_exactly_one_output(capsys):
    for arguments in ([], ["first", "--output", "second"]):
        with pytest.raises(SystemExit) as stopped:
            main(["diagnostic-check", *arguments])
        assert stopped.value.code == 2
        assert "one output directory" in capsys.readouterr().err


def named_commands(text):
    return {name for name in COMMANDS if re.search(rf"(?<![\w-]){name}(?![\w-])", text)}


def test_every_owner_command_is_shown_by_a_guide_or_listed_as_kept():
    shown = named_commands("\n".join((ROOT / path).read_text(encoding="utf-8") for path in COMMAND_INDEX_FILES))
    inventory = (ROOT / "scripts/README.md").read_text(encoding="utf-8")
    kept = named_commands(inventory.split("## Kept as is (#151)")[1].split("\n## ")[0])
    assert kept | shown == set(COMMANDS)


def test_command_inventory_runs_track_stages_through_the_locked_runtime():
    inventory = (ROOT / "scripts/README.md").read_text(encoding="utf-8")
    commands = re.findall(r"(?:uv run --frozen(?: --extra \S+)* )?python -m harness", inventory)
    assert commands
    assert [command for command in commands if not command.startswith("uv run --frozen")] == []


def test_template_registry_names_the_public_package_command():
    template = resolve_template("webfetch")
    assert template["wcxb_package"].startswith(
        "uv run --frozen python -m harness.web_fetch wcxb-publish --package-only ")


def test_documented_uv_commands_name_the_extra_their_stage_imports():
    root = repository_root()
    texts = [(root / path).read_text(encoding="utf-8") for path in DOCUMENTED_COMMAND_FILES]
    for command, extra in (("wcxb-visual", "headless-eval"),
                           *((name, "webmainbench-eval") for name in (
                               "score --benchmark webmainbench", "webmainbench-review",
                               "webmainbench-scoring-correction", "webmainbench-case-rescore",
                               "webmainbench-teds-correction", "score --benchmark webmainbench --certified"))):
        invocation = re.compile(
            r"(?:\buv|\$\(UV\)) run\b(?:(?!\brun\b)[^`\n]|\\\n)*?-m harness\.web_fetch " + re.escape(command) + r"(?![\w-])")
        found = [match.group(0) for text in texts for match in invocation.finditer(text)]
        assert found, f"no uv invocation of {command} is documented"
        assert all(f"--extra {extra} " in text for text in found), found
