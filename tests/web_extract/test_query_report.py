import pytest
from bs4 import BeautifulSoup

from harness.reporting.presentation import check_presentation
from harness.web_extract import query_report


def test_archived_edition_enters_board_without_replacing_current_tasks(tmp_path):
    import json
    import zipfile

    from harness.web_extract.pipeline import digest

    source = {
        "cases": {"new-a": {"page_id": "page"}, "new-b": {"page_id": "page"}},
        "methods": {"engine": {
            "page_all_correct": {"accepted": 0, "total": 1, "rate": 0},
            "results": {
                cid: {"accepted": cid == "new-a", "structured": True, "http_status": 200}
                for cid in ("new-a", "new-b")
            },
        }},
    }
    raw = json.dumps(source).encode()
    manifest = {"mode": "query-diagnostic", "case_count": 2,
                "files": {query_report.DATA: digest(raw)},
                "method_labels": {"engine": "Source engine"},
                "prices": {"engine": {"usd_per_1000": "Unavailable"}}}
    manifest_raw = json.dumps(manifest).encode()
    archive = tmp_path / "source.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("report-manifest.json", manifest_raw)
        bundle.writestr(query_report.DATA, raw)
    model = {"participants": {"current": {}},
             "assets": [{"path": "assets/source.zip", "source": str(archive),
                         "sha256": digest(archive.read_bytes())}],
             "leaderboard_reports": [{"archive": "assets/source.zip",
                                      "manifest_sha256": digest(manifest_raw),
                                      "methods": {"engine": {
                                          "participant": "other-edition",
                                          "label": "Engine · other edition",
                                          "source_label": "Source engine"}}}]}
    current = {"cases": {"old": {}}, "methods": {"current": {
        "results": {"old": {"accepted": False, "structured": False, "http_status": None}},
        "page_all_correct": {"accepted": 0, "total": 1}}}}
    selection = model["leaderboard_reports"][0]["methods"]["engine"]
    selection["replace_current"] = "false"
    with pytest.raises(ValueError, match="replace_current"):
        query_report.archived_leaderboard_reports(model)
    del selection["replace_current"]
    current["leaderboard_reports"] = query_report.archived_leaderboard_reports(model)
    board, labels, _ = query_report.leaderboard_view(current, {"current": "Current"}, {})
    document = BeautifulSoup(query_report.metric_table(board, labels), "html.parser")
    rows = [[c.get_text(strip=True) for c in row.select("td")]
            for row in document.select("tbody tr")]
    assert rows[0][:3] == ["Engine · other edition", "1 / 2", "50.00%"]
    assert rows[1][:3] == ["Current", "0 / 1", "0.00%"]
    assert set(current["methods"]) == {"current"}
    assert board["cases"] == current["cases"]
    check_presentation(document)
    source_view = current["leaderboard_reports"][0]
    current["dataset_edition"] = "v1.0"
    with pytest.raises(ValueError, match="dataset edition"):
        query_report.leaderboard_view(current, {"current": "Current"}, {})
    source_view["dataset_edition"] = "v2.0"
    source_view["replaces"] = {"other-edition": "current"}
    board, labels, prices = query_report.leaderboard_view(
        current, {"current": "Current"}, {"current": {}}
    )
    assert set(board["methods"]) == set(labels) == set(prices) == {"other-edition"}
    assert set(current["methods"]) == {"current"}
    document = BeautifulSoup(query_report.metric_table(board, labels), "html.parser")
    assert document.select_one("sup.dataset-edition").get_text() == "v2.0"
    assert len(document.select("tbody tr")) == 1
    source_view["reviews"] = {"other-edition": {
        "reviewed": 0, "total": 2, "scope": "Machine only", "status": "New", "remaining": "All"
    }}
    model["result_reviews"] = {"current": {"status": "Obsolete"}}
    review = query_report.home_reviews(model, current, {"current": "Current"})
    assert "Machine only" in review and "Obsolete" not in review
    model["leaderboard_reports"][0]["methods"]["engine"]["participant"] = "current"
    with pytest.raises(ValueError, match="participant or population"):
        query_report.archived_leaderboard_reports(model)
    model["leaderboard_reports"][0]["methods"]["engine"]["participant"] = "other-edition"
    with zipfile.ZipFile(archive, "a") as bundle:
        bundle.writestr("undeclared.txt", "unbound file")
    model["assets"][0]["sha256"] = digest(archive.read_bytes())
    with pytest.raises(ValueError, match="files differ"):
        query_report.archived_leaderboard_reports(model)


def test_query_comparison_ranks_exact_acceptance_and_keeps_transport_count():
    cases = {"one": {"page_id": "page"}, "two": {"page_id": "page"}}

    def method(accepted, statuses):
        return {
            "page_all_correct": {"accepted": 0, "total": 1},
            "results": {
                case: {
                    "accepted": case in accepted,
                    "structured": status == 200,
                    "http_status": status,
                }
                for case, status in zip(cases, statuses, strict=True)
            },
        }

    matrix = {
        "cases": cases,
        "methods": {
            "no-answer": method(set(), [200, None]),
            "accepted": method({"one"}, [200, 200]),
        },
    }
    labels = {"no-answer": "No correct answer", "accepted": "One correct answer"}
    document = BeautifulSoup(query_report.metric_table(matrix, labels), "html.parser")
    check_presentation(document)
    rows = [
        [cell.get_text(strip=True) for cell in row.select("td")]
        for row in document.select("tbody tr")
    ]
    assert rows == [
        ["One correct answer", "1 / 2", "50.00%", "2", "0 / 1", "0"],
        ["No correct answer", "0 / 2", "0.00%", "1", "0 / 1", "1"],
    ]
    assert [cell.get_text(strip=True) for cell in document.select(".comparison-winner")] == [
        "50.00%"
    ]


def test_revision_shows_frozen_and_recalculated_acceptance():
    matrix = {
        "cases": {"one": {}, "two": {}},
        "methods": {
            "corrected": {
                "results": {"one": {"accepted": True}, "two": {"accepted": False}},
                "revision": {"previous_accepted": 0, "changed_cases": ["one"]},
            },
            "unrevised": {},
        },
    }
    labels = {"corrected": "Corrected", "unrevised": "Unrevised"}
    document = BeautifulSoup(query_report.revision_table(matrix, labels), "html.parser")
    rows = document.select("[data-query-revision] tbody tr")
    assert [[cell.get_text(strip=True) for cell in row.select("td")] for row in rows] == [
        ["Corrected", "0 / 2 (0.00%)", "1 / 2 (50.00%)", "one"],
    ]


@pytest.fixture
def synthetic_query_report(tmp_path, monkeypatch):
    """Use real rendering/checks with an independently frozen synthetic matrix."""
    from harness.web_extract import report
    from harness.web_extract.example import create
    from harness.web_extract.pipeline import digest, read_json, save_json

    home = create(tmp_path / "initial", mode="field-extraction-cohort")
    content = home / "content.json"
    model = read_json(content)
    cases = {
        "case-1": {"page_id": "page", "query_id": "title"},
        "case-2": {"page_id": "page", "query_id": "authors"},
    }
    for case in cases.values():
        case.update(
            url="https://example.com/",
            domain="example.com",
            site="Example",
            query="Extract the title",
            schema={"type": "object"},
            reference={"title": "Example"},
        )
    methods = {}
    for number, method in enumerate(model["participants"]):
        methods[method] = {
            "results": {
                cid: {
                    "accepted": index == 0 and number == 0,
                    "schema_valid": True,
                    "structured": index == 0,
                    "http_status": 200 if index == 0 else 503,
                    "elapsed_seconds": 1.25 + index,
                    "failure_stage": "navigation" if index else "",
                }
                for index, cid in enumerate(cases)
            },
            "page_all_correct": {"accepted": 0, "total": 1},
            "execution_policy": {"max_in_flight": 1},
            "physical_calls": 2,
            "retry_seconds": 0,
            "plan_sha256": model["evidence_runs"][number]["plan_sha256"],
        }
    frozen = tmp_path / "frozen-matrix.json"
    save_json(frozen, {"cases": cases, "methods": methods})
    monkeypatch.setattr(query_report, "verified_matrix", lambda *_: read_json(frozen))
    model["mode"] = "query-diagnostic"
    save_json(content, model)
    profile = home / "profile.json"
    instance = read_json(profile)
    instance["research_report"]["content"] = {
        "path": "content.json",
        "sha256": digest(content.read_bytes()),
    }
    save_json(profile, instance)
    output = tmp_path / "report"
    report.build(output, content, home=home, profile=profile, language="zh")
    report.check(output, profile=profile, home=home)
    return output, profile, home


def test_release_rejects_hidden_archived_leaderboard_row(synthetic_query_report):
    from copy import deepcopy

    from harness.web_extract import report
    from harness.web_extract.pipeline import digest, read_json, save_json

    previous, profile, home = synthetic_query_report
    frozen = previous.parent / "frozen-matrix.json"
    matrix = read_json(frozen)
    method = next(iter(matrix["methods"]))
    model = read_json(profile.parent / "content.json")
    matrix["leaderboard_reports"] = [{
        "methods": {"another-edition": deepcopy(matrix["methods"][method])},
        "labels": {"another-edition": "Another edition"},
        "prices": {"another-edition": model["prices"][method]},
    }]
    save_json(frozen, matrix)
    output = previous.parent / "extended-report"
    report.build(output, profile.parent / "content.json", home=home, profile=profile, language="zh")
    report.check(output, profile=profile, home=home)
    path = output / "zh/index.html"
    document = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
    rows = document.select("[data-core-metrics] tbody tr")
    row = next(row for row in rows if "Another edition" in row.get_text())
    row.decompose()
    path.write_text(str(document), encoding="utf-8")
    manifest = read_json(output / "report-manifest.json")
    manifest["files"]["zh/index.html"] = digest(path.read_bytes())
    save_json(output / "report-manifest.json", manifest)
    with pytest.raises(ValueError, match="comparison differs"):
        report.check(output, profile=profile, home=home)


@pytest.mark.parametrize("release", [False, True])
@pytest.mark.parametrize(
    "damage",
    [
        "query",
        "verdict",
        "http",
        "elapsed",
        "failure-stage",
        "method-label",
        "case-id",
        "missing-row",
        "duplicate-table",
    ],
)
def test_release_rejects_changed_result_table_even_with_refreshed_file_hashes(
    synthetic_query_report, damage, release
):
    from copy import deepcopy

    from harness.web_extract import report
    from harness.web_extract.pipeline import digest, read_json, save_json

    output, profile, home = synthetic_query_report
    path = output / "zh/results.html"
    document = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
    table = document.select_one("[data-query-inventory]")
    rows = table.select("tbody tr")
    if damage == "duplicate-table":
        table.insert_after(deepcopy(table))
    elif damage == "missing-row":
        rows[0].decompose()
    elif damage == "method-label":
        table.select("thead th")[2].string = "Different method"
    else:
        row = rows[1] if damage == "failure-stage" else rows[0]
        column = 0 if damage == "case-id" else 1 if damage == "query" else 2
        cell = row.select("td")[column]
        if damage in ("case-id", "query"):
            cell.string = "different-identifier"
        else:
            before, after = {
                "verdict": ("正确", "未通过"),
                "http": ("200", "403"),
                "elapsed": ("1.25", "99.99"),
                "failure-stage": ("navigation", "extraction"),
            }[damage]
            assert before in cell.get_text()
            cell.string = cell.get_text().replace(before, after)
    path.write_text(str(document), encoding="utf-8")
    manifest_path = output / "report-manifest.json"
    manifest = read_json(manifest_path)
    manifest["files"]["zh/results.html"] = digest(path.read_bytes())
    save_json(manifest_path, manifest)
    with pytest.raises(ValueError, match="result table differs"):
        report.check(output, profile=profile, home=home, release=release)


def test_authority_rejects_swapped_labels_even_when_all_tables_and_hashes_match(
    synthetic_query_report,
):
    from harness.web_extract import report
    from harness.web_extract.pipeline import digest, read_json, save_json

    output, profile, home = synthetic_query_report
    manifest_path = output / "report-manifest.json"
    manifest = read_json(manifest_path)
    first, second = manifest["method_labels"]
    before, after = manifest["method_labels"][first], manifest["method_labels"][second]
    manifest["method_labels"][first], manifest["method_labels"][second] = after, before
    for path in output.rglob("*.html"):
        text = path.read_text(encoding="utf-8")
        text = (
            text.replace(before, "TEMP_LABEL").replace(after, before).replace("TEMP_LABEL", after)
        )
        path.write_text(text, encoding="utf-8")
        manifest["files"][path.relative_to(output).as_posix()] = digest(path.read_bytes())
    save_json(manifest_path, manifest)
    with pytest.raises(ValueError, match="method labels differ"):
        report.check(output, profile=profile, home=home, release=True)


def test_tied_query_accuracy_obeys_shared_method_name_order():
    from harness.web_extract.report import check_ranked_comparisons

    matrix = {
        "cases": {"one": {}},
        "methods": {
            method: {
                "results": {"one": {"accepted": False, "structured": False, "http_status": None}},
                "page_all_correct": {"accepted": 0, "total": 1},
            }
            for method in ("z", "a")
        },
    }
    document = BeautifulSoup(
        query_report.metric_table(matrix, {"z": "Zeta", "a": "Alpha"}), "html.parser"
    )
    check_ranked_comparisons(document)
    assert [cell.get_text(strip=True) for cell in document.select("tbody td:first-child")] == [
        "Alpha",
        "Zeta",
    ]


@pytest.mark.parametrize("damage", ["query", "schema", "reference", "remove-row"])
def test_query_dataset_release_gate_rejects_changed_tasks(synthetic_query_report, damage):
    from harness.web_extract import report
    from harness.web_extract.pipeline import digest, read_json, save_json

    output, profile, home = synthetic_query_report
    path = output / "zh/dataset.html"
    page = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
    if damage == "remove-row":
        page.select_one("[data-dataset-inventory] tbody tr").decompose()
    else:
        page.select_one(
            "[data-query-" + ("text" if damage == "query" else damage) + "]"
        ).string = "changed"
    path.write_text(str(page), encoding="utf-8")
    manifest = read_json(output / "report-manifest.json")
    manifest["files"]["zh/dataset.html"] = digest(path.read_bytes())
    save_json(output / "report-manifest.json", manifest)
    with pytest.raises(ValueError, match="dataset inventory"):
        report.check(output, profile=profile, home=home)


def test_review_scope_requires_every_participant_and_valid_counts():
    model = {
        "result_reviews": {
            "one": {
                "status": "Reviewed",
                "reviewed": 2,
                "total": 2,
                "scope": "Known-verdict audit",
                "remaining": "Source scope",
            }
        }
    }
    methods = {"one": {"results": {"a": {}, "b": {}}}}
    with pytest.raises(ValueError, match="Invalid review"):
        query_report.review_table(model, {"one": "One"}, {"one": {"results": [{}] * 3}})
    assert "2 / 2" in query_report.review_table(model, {"one": "One"}, methods)
    with pytest.raises(ValueError, match="every participant"):
        query_report.review_table(model, {"one": "One", "two": "Two"}, methods)
    model["result_reviews"]["one"]["reviewed"] = 3
    with pytest.raises(ValueError, match="Invalid review"):
        query_report.review_table(model, {"one": "One"}, methods)


@pytest.mark.parametrize("field", ["query", "schema", "reference"])
def test_release_scans_task_content_even_with_refreshed_hash(synthetic_query_report, field):
    from harness.web_extract.pipeline import digest, read_json, save_json

    output, profile, home = synthetic_query_report
    path = output / query_report.DATA
    data = read_json(path)
    case = data["cases"]["case-1"]
    secret = "/Users/fixture/.config/private-input.txt"
    if field == "query":
        case[field] = secret
    else:
        case[field]["description"] = secret
    save_json(path, data)
    manifest_path = output / "report-manifest.json"
    manifest = read_json(manifest_path)
    manifest["files"][query_report.DATA] = digest(path.read_bytes())
    save_json(manifest_path, manifest)
    with pytest.raises(ValueError, match="Unsafe or changed query report file"):
        query_report.check(output, release=True)


def test_task_projection_is_verified_without_changing_original_scores(synthetic_query_report):
    from harness.web_extract import report
    from harness.web_extract.pipeline import read_json, save_json

    previous, profile, home = synthetic_query_report
    frozen = previous.parent / "frozen-matrix.json"
    matrix = read_json(frozen)
    matrix["cases"]["case-1"]["reference"] = {"api_key": "PRIVATE_CANARY"}
    save_json(frozen, matrix)
    output = previous.parent / "safe"
    report.build(output, profile.parent / "content.json", home=home, profile=profile, language="zh")
    report.check(output, profile=profile, home=home)
    public = read_json(output / query_report.DATA)
    assert public["methods"] == matrix["methods"]
    assert public["cases"]["case-1"]["reference"]["api_key"] == "[REDACTED]"
    assert read_json(frozen) == matrix
    assert all(b"PRIVATE_CANARY" not in p.read_bytes() for p in output.rglob("*") if p.is_file())
    matrix["cases"]["case-1"]["reference"]["api_key"] = "DIFFERENT_CANARY"
    save_json(frozen, matrix)
    with pytest.raises(ValueError, match="task public views differ"):
        report.check(output, profile=profile, home=home)
