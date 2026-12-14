"""Implementation language and localized content have different boundaries."""
from pathlib import Path

import pytest

from harness.reporting.source_policy import check_public_workflow_references, check_source_languages


def test_public_workflow_guidance_is_self_contained():
    assert check_public_workflow_references(Path(__file__).resolve().parents[1]) == []


@pytest.mark.parametrize("relative,text", [
    ("docs/workflow.md", "See the internal benchmark production repository for annotation."),
    (".agents/skills/example/SKILL.md", "Use the private GitHub repository to prepare inputs."),
    ("CONTRIBUTING.md", "Continue in the `Internal Repository` after this step."),
    ("docs/setup.md", "Use the **private**\nrepository for input preparation."),
    ("configs/workflow.json", '{"help": "Use the staff-only runbook for setup"}'),
])
def test_unavailable_workflow_references_fail_without_an_address(tmp_path, relative, text):
    path = tmp_path / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    assert len(check_public_workflow_references(tmp_path)) == 1


def test_public_extensions_and_local_evidence_are_supported(tmp_path):
    (tmp_path / "README.md").write_text(
        "Use the public dataset proposal API with independently prepared inputs.\n"
        "Keep credentials and private run data outside Git.\n"
        "A local WebArena site may return an internal server error.\n",
        encoding="utf-8")
    evidence = tmp_path / "evaluation" / "source.json"
    evidence.parent.mkdir()
    evidence.write_text('{"original_text": "a private repository"}', encoding="utf-8")
    assert check_public_workflow_references(tmp_path) == []


def test_repository_implementation_language():
    assert check_source_languages(Path(__file__).resolve().parents[1]) == []


def test_comments_identifiers_and_docstrings_fail_but_source_text_survives(tmp_path):
    source = tmp_path / 'harness'
    source.mkdir()
    path = source / 'adapter.py'
    path.write_text('"""维护说明"""\n# 实现注释\n结果 = "原文引述"\n', encoding='utf-8')
    findings = check_source_languages(tmp_path)
    assert len(findings) == 3
    path.write_text('"""Read source evidence."""\n# Preserve the original text.\nvalue = "原文引述"\n', encoding="utf-8")
    assert check_source_languages(tmp_path) == []


@pytest.mark.parametrize("relative", ["harness/lexbench/template/app.js", "harness/web_fetch/methods.py"])
def test_catalog_renderer_rejects_inline_messages_without_banning_chinese_catalogs(tmp_path, relative):
    path = tmp_path / relative
    path.parent.mkdir(parents=True)
    prefix = 'const ' if path.suffix == '.js' else ''
    path.write_text(prefix + 'label = "结果";', encoding="utf-8")
    assert len(check_source_languages(tmp_path)) == 1
    path.write_text(prefix + 'label = messages.result;', encoding="utf-8")
    path.with_name('messages.json').write_text('{"zh": {"result": "结果"}}', encoding="utf-8")
    assert check_source_languages(tmp_path) == []


def test_report_instances_stay_external_but_task_definitions_remain_versioned(tmp_path):
    inputs = tmp_path / "evaluation/example"
    inputs.mkdir(parents=True)
    (inputs / "tasks.json").write_text('{"cases": []}', encoding="utf-8")
    assert check_source_languages(tmp_path) == []
    (inputs / "current-report.json").write_text('{}', encoding="utf-8")
    assert check_source_languages(tmp_path) == [
        "evaluation/example/current-report.json: keep report instances outside Git"]


@pytest.mark.parametrize("schema", ["web-search/1", "search-legacy-evidence/1", "web-search-independent-review/1"])
def test_search_instance_detection_uses_contract_not_filename(tmp_path, schema):
    import json
    path = tmp_path / "evaluation/renamed-instance.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"schema": schema}), encoding="utf-8")
    assert check_source_languages(tmp_path) == ["evaluation/renamed-instance.json: keep report instances outside Git"]
    path.write_text(json.dumps({"schema": "local-task-definition/1", "cases": []}), encoding="utf-8")
    assert check_source_languages(tmp_path) == []


def test_search_dataset_copy_is_rejected_but_compact_binding_is_allowed(tmp_path):
    import json
    path = tmp_path / "evaluation/search-inputs.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"schema": "lexbench-websearch-dataset/1", "cases": []}), encoding="utf-8")
    assert check_source_languages(tmp_path) == [
        "evaluation/search-inputs.json: keep Search datasets in lexbench-websearch"]
    path.write_text(json.dumps({"kind": "external_benchmark_binding", "datasets": {
        "custom": {"path": "datasets/custom.json", "sha256": "a" * 64, "count": 1}}}), encoding="utf-8")
    assert check_source_languages(tmp_path) == []
