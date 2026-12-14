"""Frozen native answers feed the existing leaderboard without HTTP fabrication."""

import copy
import json

import pytest
from bs4 import BeautifulSoup

from harness.web_extract import queries, query_report
from harness.web_extract import saved_query_evidence as subagent_evidence
from harness.web_extract.pipeline import digest, read_json, save_json
from harness.web_extract.query_contract import score
from tests.web_extract.test_queries import catalog


def saved_native(tmp_path):
    catalog_path = catalog(tmp_path)
    value = read_json(catalog_path)
    value["pages"] = value["pages"][:1]
    value["pages"][0]["queries"] = value["pages"][0]["queries"][:1]
    value["input_mode"] = "live"
    save_json(catalog_path, value)
    home = tmp_path / "home"
    queries.prepare(home, catalog_path, unit="query", live_recheck=True)
    truth = read_json(home / "dataset/dataset/ground-truth.json")
    cid, case = next(iter(truth.items()))
    root = tmp_path / "native"
    folder = root / "cases/0001"
    folder.mkdir(parents=True)
    request = (home / "dataset/requests" / (cid + ".json")).read_bytes()
    (folder / "request.json").write_bytes(request)
    answer = json.dumps(case["values"]).encode()
    (folder / "answer.json").write_bytes(answer)
    contract = {
        "model": "gpt-6-luna",
        "reasoning_effort": "low",
        "cases": [{"case_id": cid, "slot": "0001", "request_sha256": digest(request)}],
        "execution_policy": {"max_in_flight": 1},
    }
    save_json(root / "contract.json", contract)
    save_json(root / "summary.json", {"extraction_usage": {"total_tokens": 10}})
    save_json(root / "scores.json", score(truth, {cid: case["values"]}))
    frozen = root / "frozen-inputs"
    frozen.mkdir()
    (frozen / "ground-truth.json").write_bytes(
        (home / "dataset/dataset/ground-truth.json").read_bytes()
    )
    save_json(
        folder / "metadata.json",
        {
            "case_id": cid,
            "subagent_id": "child",
            "source": {"subagent": {"thread_spawn": {"depth": 1}}},
            "model": "gpt-6-luna",
            "reasoning_effort": "low",
            "model_responses_after_completion": 0,
            "extraction_seconds": 1,
        },
    )
    save_json(
        folder / "completion.json",
        {
            "child_id": "child",
            "followup_messages_sent_to_child": 0,
            "answer_saved": True,
            "answer_sha256": digest(answer),
            "child_turn": {"status": "completed", "durationMs": 1000},
            "child_started_event_at": "2026-12-07T00:00:00Z",
            "child_completed_event_at": "2026-12-07T00:00:01Z",
        },
    )
    files = [
        {"path": p.relative_to(root).as_posix(), "sha256": digest(p.read_bytes())}
        for p in root.rglob("*")
        if p.is_file()
    ]
    save_json(root / "inventory.json", {"files": files})
    binding = {"sha256": digest((root / "inventory.json").read_bytes()), "method": "codex"}
    return root, binding, home, truth


def test_native_answers_reproduce_and_http_is_not_applicable(tmp_path):
    source, binding, home, truth = saved_native(tmp_path)
    method, value = subagent_evidence.load_subagent(source, binding, home, truth)
    assert method == "codex" and value["http_status_applicable"] is False
    assert sum(r["accepted"] for r in value["results"].values()) == 1
    matrix = {"cases": truth, "methods": {method: value}}
    table = BeautifulSoup(query_report.metric_table(matrix, {method: "Codex"}), "html.parser")
    assert table.select_one("tbody tr td:last-child").get_text(strip=True) == "—"
    statuses = BeautifulSoup(query_report.failure_table(matrix, {method: "Codex"}), "html.parser")
    assert statuses.select_one("tbody tr td:last-child").get_text(strip=True) == "—"


@pytest.mark.parametrize("artifact", ["answer.json", "request.json", "metadata.json"])
def test_tampered_native_evidence_is_rejected(tmp_path, artifact):
    source, binding, home, truth = saved_native(tmp_path)
    (source / "cases/0001" / artifact).write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="changed"):
        subagent_evidence.load_subagent(source, binding, home, truth)


def test_native_does_not_change_existing_api_transport_counts():
    rows = {"a": {"accepted": True, "structured": True, "http_status": 200}}
    native = {
        "results": rows,
        "page_all_correct": {"accepted": 1, "total": 1},
        "http_status_applicable": False,
    }
    api = copy.deepcopy(native)
    api.pop("http_status_applicable")
    matrix = {"cases": {"a": {}}, "methods": {"api": api, "native": native}}
    document = BeautifulSoup(
        query_report.metric_table(matrix, {"api": "API", "native": "Codex"}), "html.parser"
    )
    assert [row.select("td")[-1].get_text(strip=True) for row in document.select("tbody tr")] == [
        "0",
        "—",
    ]


def test_saved_presentation_keeps_acquisition_evaluator_guard(tmp_path, monkeypatch):
    from harness.web_extract.pipeline import validate_dataset

    _, _, home, _ = saved_native(tmp_path)
    monkeypatch.setattr(queries, "exported_evaluator", lambda: b"different evaluator")
    with pytest.raises(ValueError, match="evaluator differs"):
        validate_dataset(home)
    assert validate_dataset(home, require_runtime_evaluator=False)["cases"] == 1


def test_frozen_report_keeps_values_and_rejects_changed_input(tmp_path):
    source = tmp_path / "source"
    home = tmp_path / "home"
    (home / "dataset").mkdir(parents=True)
    truth = {"case": {"request_input": "requests/case.json"}}
    scoring = {"primary": "query_accuracy"}
    files = {
        "evaluate.py": "d" * 64,
        "requests/case.json": "a" * 64,
        "dataset/ground-truth.json": "b" * 64,
    }
    save_json(
        home / "dataset/manifest.json",
        {"files": {key: {"sha256": value} for key, value in files.items()}},
    )
    frozen = {
        "cases": {"case": {}},
        "methods": {
            "one": {
                "results": {"case": {"accepted": False, "elapsed_seconds": 1.5}},
                "page_all_correct": {"accepted": 0, "total": 1},
            }
        },
    }
    save_json(source / "data/query-results.json", frozen)
    save_json(source / "profile.json", {"dataset": {"files": files}, "scoring": scoring})
    manifest = {
        "files": {
            name: digest((source / name).read_bytes())
            for name in ("data/query-results.json", "profile.json")
        },
        "input_profile": {"path": "profile.json"},
        "method_labels": {"one": "One"},
    }
    save_json(source / "report-manifest.json", manifest)
    binding = {
        "method": "one",
        "source_label": "One",
        "sha256": digest((source / "report-manifest.json").read_bytes()),
    }
    assert subagent_evidence.load_report(source, binding, home, truth, scoring=scoring) == (
        "one",
        frozen["methods"]["one"],
    )
    with pytest.raises(ValueError, match="scoring authority"):
        subagent_evidence.load_report(
            source, binding, home, truth, scoring={**scoring, "revision": 2}
        )
    selected = read_json(home / "dataset/manifest.json")
    selected["files"]["evaluate.py"]["sha256"] = "e" * 64
    save_json(home / "dataset/manifest.json", selected)
    with pytest.raises(ValueError, match="scoring authority"):
        subagent_evidence.load_report(source, binding, home, truth, scoring=scoring)
    manifest["files"]["data/query-results.json"] = "c" * 64
    save_json(source / "report-manifest.json", manifest)
    binding["sha256"] = digest((source / "report-manifest.json").read_bytes())
    with pytest.raises(ValueError, match="file changed"):
        subagent_evidence.load_report(source, binding, home, truth, scoring=scoring)


@pytest.mark.parametrize("second_participant", ["codex-new", "codex-old", ""])
def test_saved_configurations_keep_distinct_report_participants(tmp_path, second_participant):
    source, binding, home, truth = saved_native(tmp_path)
    saved = {"kind": "native-subagent", "path": str(source), **binding}
    model = {
        "dataset_manifest": str(home / "dataset/manifest.json"),
        "evidence_runs": [],
        "saved_query_runs": [
            {**saved, "participant": "codex-old"},
            {**saved, "participant": second_participant},
        ],
        "participants": {"codex-old": {"label": "Old"}, second_participant: {"label": "New"}},
    }
    if second_participant != "codex-new":
        with pytest.raises(ValueError, match="participant"):
            query_report.verified_matrix(home, home / "profile.json", model)
        return
    matrix = query_report.verified_matrix(home, home / "profile.json", model)
    assert set(matrix["methods"]) == {"codex-old", "codex-new"}
    _, original = subagent_evidence.load_subagent(source, binding, home, truth)
    assert matrix["methods"]["codex-old"] == original
    assert matrix["methods"]["codex-new"] == original
    document = BeautifulSoup(
        query_report.metric_table(matrix, {"codex-old": "Old", "codex-new": "New"}),
        "html.parser",
    )
    assert {row.select_one("td").get_text(strip=True) for row in document.select("tbody tr")} == {
        "Old",
        "New",
    }


@pytest.mark.parametrize("name", ["strict_json", "score"])
def test_native_replay_uses_saved_evaluator(tmp_path, name):
    source, binding, home, truth = saved_native(tmp_path)
    evaluator = home / "dataset/evaluate.py"
    with evaluator.open("a", encoding="utf-8") as stream:
        stream.write(f"\ndef {name}(*args):\n    raise RuntimeError('historical evaluator')\n")
    with pytest.raises(RuntimeError, match="historical evaluator"):
        subagent_evidence.load_subagent(source, binding, home, truth)


def test_saved_call_rejects_changed_dataset_even_before_score_comparison(tmp_path):
    _, _, home, truth = saved_native(tmp_path)

    def bind(name, value):
        path = tmp_path / name
        save_json(path, value)
        return {"path": name, "sha256": digest(path.read_bytes())}

    inventory = bind("inventory.json", {"calls": []})
    binding = {
        "method": "api",
        "inventory": inventory["path"],
        "sha256": inventory["sha256"],
        "summary": bind("summary.json", {}),
        "scores": bind("scores.json", {"api": {}}),
        "contracts": [bind("contract.json", {"dataset_manifest_sha256": "a" * 64})],
    }
    with pytest.raises(ValueError, match="dataset manifest differs"):
        subagent_evidence.load_calls(tmp_path, binding, home, truth)
