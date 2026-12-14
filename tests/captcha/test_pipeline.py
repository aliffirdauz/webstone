"""User-facing boundaries: unlike outcomes, missing work and corrupted evidence."""

import json

import pytest
from bs4 import BeautifulSoup

from harness.captcha.example import example
from harness.captcha.pipeline import score, summarize
from harness.captcha.report import build, check
from harness.record_io import file_sha256, read_json, write_json


@pytest.fixture
def run(tmp_path):
    return example(tmp_path / "run")


def change_rows(run, change):
    path = run / "native/attempts.jsonl"
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
    change(rows)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def test_backend_acceptance_and_site_access_have_distinct_denominators(run):
    model = score(run)
    cells = summarize(model)
    assert [(c["provider"], c["type"], c["passed"], c["total"]) for c in cells] == [
        ("sample-a", "turnstile", 2, 2),
        ("sample-a", "perimeterx", 2, 2),
        ("sample-b", "turnstile", 0, 2),
        ("sample-b", "perimeterx", 0, 2),
    ]
    assert cells[2]["errors"] == 1  # setup failures stay in the denominator
    assert all(c["mean"] == 1.5 and c["p50"] == 1.5 and c["p95"] == 2 for c in cells)
    assert all(r["challenge"] == "unknown" for r in model["rows"])
    assert cells[0]["interval"][0] < 1  # 2/2 is not proof of universal reliability


@pytest.mark.parametrize(
    "mutate",
    [
        lambda rows: rows.pop(),
        lambda rows: rows.append(rows[0]),
        lambda rows: rows[0].update(status="page_passed"),
        lambda rows: rows[0].update(accepted_ms=None),
        lambda rows: rows[0].update(total_ms=float("nan")),
        lambda rows: rows[0].update(cleanup={"released": False}),
        lambda rows: rows[0].update(fixture_drift=True),
    ],
)
def test_invalid_or_incomplete_receipts_cannot_become_a_release(run, mutate):
    change_rows(run, mutate)
    with pytest.raises(ValueError):
        score(run)


def test_positive_observation_does_not_turn_other_attempts_into_avoidance(run):
    change_rows(run, lambda rows: rows[0].update(challenge_seen=True))
    rows = score(run)["rows"]
    assert rows[0]["challenge"] == "seen"
    assert all(r["challenge"] == "unknown" for r in rows[1:])


def test_fixture_source_and_preflight_must_remain_valid(run):
    (run / "native/source/fixture.txt").write_text("Changed", encoding="utf-8")
    with pytest.raises(ValueError, match="hash mismatch"):
        score(run)


def test_skipped_preflight_is_never_a_measurement(run):
    write_json(run / "native/preflight.json", {"skipped": True})
    with pytest.raises(ValueError, match="Skipped"):
        score(run)


def test_report_uses_same_saved_values_in_both_languages_and_has_working_links(run, tmp_path):
    report = build(run, tmp_path / "report")
    assert check(report)["identity"] is True
    for prefix in ("", "zh-"):
        soup = BeautifulSoup(
            (report / (prefix + "index.html")).read_text(encoding="utf-8"), "html.parser"
        )
        assert [c["data-sort"] for c in soup.select('td[data-metric="rate"]')] == [
            "1.0",
            "0.0",
            "1.0",
            "0.0",
        ]
        assert len(soup.select('td[data-metric="rate"] .comparison-winner')) == 2
    public = read_json(report / "results.json")
    assert all("error" not in row and "session_id" not in row for row in public["rows"])


@pytest.mark.parametrize("damage", ["highlight", "link", "summary", "attempt"])
def test_release_gate_rejects_plausible_publication_damage(run, tmp_path, damage):
    report = build(run, tmp_path / "report")
    page = report / ("attempts.html" if damage == "attempt" else "index.html")
    text = page.read_text(encoding="utf-8")
    if damage == "highlight":
        text = text.replace('class="comparison-winner"', 'class="lost"', 1)
    elif damage == "link":
        text = text.replace('href="datasets.html"', 'href="missing.html"', 1)
    elif damage == "attempt":
        soup = BeautifulSoup(text, "html.parser")
        soup.select("tr[data-attempt]")[-1].decompose()
        text = str(soup)
    else:
        text = text.replace('data-slot="core-comparison"', 'data-slot="summary"')
    page.write_text(text, encoding="utf-8")
    # Recompute bytes to exercise semantic checks independently of the integrity check.
    manifest = read_json(report / "report-manifest.json")
    manifest["files"][page.name] = file_sha256(page)
    write_json(report / "report-manifest.json", manifest)
    with pytest.raises(ValueError):
        check(report)


@pytest.mark.parametrize("damage", ["score", "input"])
def test_saved_scoring_cannot_silently_change_during_reporting(run, tmp_path, damage):
    if damage == "score":
        saved = read_json(run / "scored.json")
        saved["rows"][0]["success"] = False
        write_json(run / "scored.json", saved)
    else:
        change_rows(run, lambda rows: rows[0].update(total_ms=999))
    with pytest.raises(ValueError):
        build(run, tmp_path / "report")


def test_token_or_success_label_without_real_backend_receipt_is_rejected(run):
    change_rows(run, lambda rows: rows[0].update(verification={}))
    with pytest.raises(ValueError):
        score(run)


def test_export_never_presents_synthetic_data_as_a_provider_measurement(run):
    from harness.captcha.export import export

    with pytest.raises(ValueError, match="Synthetic"):
        export(run, benchmark="lexbench-captcha-services")


def test_export_keeps_unmeasured_services_null_and_errors_in_the_denominator(run, monkeypatch):
    from harness.captcha.export import export

    model = score(run)
    model["profile"].pop("synthetic")
    monkeypatch.setattr("harness.captcha.export.read_scored", lambda _: model)
    exported = export(run, benchmark="lexbench-captcha-services")
    methods = exported["benchmarks"][0]["providers"]
    assert methods[0]["scores"]["turnstile"] == 100
    assert methods[1]["scores"]["turnstile"] == 0
    assert methods[1]["counts"]["turnstile"] == {"count": 0, "total": 2}
    assert methods[0]["scores"]["hcaptcha"] is None
    assert methods[0]["scores"]["costPer1000"] is None


@pytest.mark.parametrize("conflicting", [False, True])
def test_repeated_plan_entry_is_rejected_even_when_journal_is_complete(run, conflicting):
    plan = read_json(run / "native/plan.json")
    duplicate = dict(plan[0])
    if conflicting:
        duplicate["id"] = "different-id"
    plan.insert(0, duplicate)
    write_json(run / "native/plan.json", plan)
    with pytest.raises(ValueError, match="Plan"):
        score(run)


@pytest.mark.parametrize("deleted", [False, True])
def test_post_scoring_source_changes_block_reports_and_exports(run, tmp_path, deleted):
    from harness.captcha.pipeline import read_scored

    path = run / "native/source/fixture.txt"
    if deleted:
        path.unlink()
    else:
        path.write_text("Changed source", encoding="utf-8")
    with pytest.raises((ValueError, FileNotFoundError)):
        read_scored(run)


@pytest.mark.parametrize("missing", ["attempts.html", "results.json", "all"])
def test_manifest_cannot_drop_required_evidence_from_its_hash_inventory(run, tmp_path, missing):
    report = build(run, tmp_path / "report")
    manifest = read_json(report / "report-manifest.json")
    if missing == "all":
        manifest["files"] = {}
    else:
        manifest["files"].pop(missing)
    write_json(report / "report-manifest.json", manifest)
    with pytest.raises(ValueError, match="inventory"):
        check(report)


@pytest.mark.parametrize("record", [{}, {"observations": []}])
def test_incomplete_preflight_record_is_rejected(run, record):
    write_json(run / "native/preflight.json", record)
    with pytest.raises(ValueError, match="[Pp]reflight"):
        score(run)


@pytest.mark.parametrize("removed", [True, False])
def test_source_inventory_cannot_be_dropped_or_replaced(run, removed):
    config = read_json(run / "native/configuration.json")
    if removed:
        config["sources"] = {}
    else:
        config["sources"] = {"unbound.txt": config["sources"]["fixture.txt"]}
        (run / "native/source/unbound.txt").write_bytes(
            (run / "native/source/fixture.txt").read_bytes()
        )
    write_json(run / "native/configuration.json", config)
    with pytest.raises(ValueError, match="[Ss]ource"):
        score(run)


def test_omitting_a_fixture_and_its_calls_cannot_silently_shrink_the_scope(run):
    config = read_json(run / "native/configuration.json")
    config["fixtures"] = [f for f in config["fixtures"] if f["type"] != "perimeterx"]
    write_json(run / "native/configuration.json", config)
    plan = read_json(run / "native/plan.json")
    write_json(run / "native/plan.json", [x for x in plan if x["type"] != "perimeterx"])
    change_rows(
        run,
        lambda rows: rows.__setitem__(slice(None), [r for r in rows if r["type"] != "perimeterx"]),
    )
    with pytest.raises(ValueError, match="[Ff]ixture"):
        score(run)


@pytest.mark.parametrize("kind", ["chart", "display"])
def test_release_compares_rendered_numbers_and_bars_with_saved_scores(run, tmp_path, kind):
    report = build(run, tmp_path / "report")
    page = report / "index.html"
    text = page.read_text(encoding="utf-8")
    if kind == "chart":
        text = text.replace('style="width:100.0%"', 'style="width:1.0%"', 1)
    else:
        text = text.replace("2/2 (100.0%)", "0/2 (0.0%)", 1)
    page.write_text(text, encoding="utf-8")
    manifest = read_json(report / "report-manifest.json")
    manifest["files"][page.name] = file_sha256(page)
    write_json(report / "report-manifest.json", manifest)
    with pytest.raises(ValueError):
        check(report)


def measured_contract_inputs():
    from harness.captcha.contract import pinned_contract

    profile = {
        "revision": "77b48923eef493769d79476dfead3e69ba4e487e",
        "excluded_types": {"hcaptcha": "Broken test fixture"},
    }
    contract = pinned_contract(profile)
    config = {
        "fixtures": contract["fixtures"],
        "sources": contract["sources"],
        **contract["settings"],
    }
    active = [f["type"] for f in contract["fixtures"] if f["type"] != "hcaptcha"]
    preflight = {
        "checked_at": "2026-01-01T00:00:00Z",
        "excluded_types": ["hcaptcha"],
        "observations": [{"type": t, "httpStatus": 200} for t in active],
        "turnstile_invalid_token": {"httpStatus": 200, "success": False, "testSecret": False},
        "geetest_online": True,
    }
    return profile, config, preflight


def test_registered_measured_contract_accepts_complete_preflight_and_fixed_threshold():
    from harness.captcha.contract import validate_protocol

    validate_protocol(*measured_contract_inputs())


@pytest.mark.parametrize("damage", ["empty", "missing", "threshold", "fixture", "source", "secret"])
def test_measured_contract_rejects_incomplete_validation_and_changed_acceptance(damage):
    from harness.captcha.contract import validate_protocol

    profile, config, preflight = measured_contract_inputs()
    if damage == "empty":
        preflight = {}
    elif damage == "missing":
        preflight["observations"].pop()
    elif damage == "threshold":
        next(f for f in config["fixtures"] if f["type"] == "recaptcha-v3")["minScore"] = 0
    elif damage == "fixture":
        config["fixtures"].pop()
    elif damage == "source":
        config["sources"].pop("protocol.mjs")
    else:
        preflight["turnstile_invalid_token"]["testSecret"] = True
    with pytest.raises(ValueError):
        validate_protocol(profile, config, preflight)


def test_export_labels_solver_disabled_baseline_without_relabeling_native_solvers(run, monkeypatch):
    from harness.captcha.export import export

    model = score(run)
    model["profile"].pop("synthetic")
    model["profile"]["methods"]["sample-b"]["mode"] = "Free browser baseline; solver disabled"
    monkeypatch.setattr("harness.captcha.export.read_scored", lambda _: model)
    methods = export(run, benchmark="lexbench-captcha-services")["benchmarks"][0]["providers"]
    assert methods[0]["mode"] == "native solver"
    assert methods[1]["mode"] == "Free browser baseline; solver disabled"
