"""Reader scenarios: unlike populations, uncertainty, sources and altered graphics."""

import pytest
from bs4 import BeautifulSoup

from harness.captcha.example import example
from harness.captcha.report import build, check
from harness.captcha.study import render
from harness.record_io import file_sha256, read_json, write_json


def study():
    return {
        "schema": 1,
        "panels": [
            {
                "title": {"en": "Family coverage", "zh": "题型分布"},
                "unit": {"en": "Independent items", "zh": "独立题目"},
                "note": {"en": "Two families; repeats excluded.", "zh": "两个题型，不计重复访问。"},
                "maximum": 10,
                "total": 12,
                "rows": [
                    {"label": {"en": "Click", "zh": "点击"}, "value": 9},
                    {"label": {"en": "Drag", "zh": "拖动"}, "value": 3},
                ],
                "sources": [{"label": "Dataset", "url": "https://example.org/data"}],
            }
        ],
    }


def test_chart_preserves_counts_units_and_language():
    for lang, unit in [("en", "Independent items"), ("zh", "独立题目")]:
        html = BeautifulSoup(render(study(), lang), "html.parser")
        assert unit in html.get_text()
        assert [x.get_text() for x in html.select("b")] == ["9", "3"]
        assert [x["style"] for x in html.select("i")] == ["width:90.0000%", "width:30.0000%"]


@pytest.mark.parametrize("damage", ["total", "axis", "nan", "source", "interval"])
def test_misleading_chart_is_rejected(damage):
    data = study()
    panel = data["panels"][0]
    if damage == "total":
        panel["total"] = 11
    if damage == "axis":
        panel["maximum"] = 8
    if damage == "nan":
        panel["rows"][0]["value"] = float("nan")
    if damage == "source":
        panel["sources"][0]["url"] = "javascript:alert(1)"
    if damage == "interval":
        panel["rows"][0]["interval"] = [0, 8]
    with pytest.raises(ValueError):
        render(data, "en")


def test_changed_visible_chart_is_rejected_even_with_refreshed_file_hashes(tmp_path):
    run = example(tmp_path / "run")
    content = tmp_path / "content"
    content.mkdir()
    for lang in ("en", "zh"):
        (content / f"{lang}.md").write_text("Evidence-based selection.", encoding="utf-8")
    write_json(content / "study.json", study())
    root = build(run, tmp_path / "report", content=content)
    assert check(root)["identity"]
    page = root / "zh-research.html"
    page.write_text(
        page.read_text(encoding="utf-8").replace("width:90.0000%", "width:99.0000%"),
        encoding="utf-8",
    )
    manifest = read_json(root / "report-manifest.json")
    manifest["files"][page.name] = file_sha256(page)
    write_json(root / "report-manifest.json", manifest)
    with pytest.raises(ValueError, match="Displayed study"):
        check(root)


def test_external_labels_cannot_inject_markup():
    data = study()
    data["panels"][0]["rows"][0]["label"]["en"] = "<script>alert(1)</script>"
    assert "<script>" not in render(data, "en")


def test_registered_no_proxy_revision_does_not_replace_historical_contract():
    from harness.captcha.contract import pinned_contract

    old = pinned_contract({"revision": "77b48923eef493769d79476dfead3e69ba4e487e"})
    new = pinned_contract({"revision": "659ed43d0d6a2ecf7172916483b5a27e6f5257f0"})
    assert old["fixtures"] == new["fixtures"]
    assert old["settings"] == new["settings"]
    assert old["sources"] != new["sources"]
    with pytest.raises(ValueError, match="Unsupported"):
        pinned_contract({"revision": "f" * 40})


def test_fractional_totals_allow_roundoff_but_not_changed_populations():
    data = study()
    panel = data["panels"][0]
    panel["rows"][0]["value"], panel["rows"][1]["value"] = 0.1, 0.2
    panel["total"] = 0.3
    render(data, "en")
    panel["total"] = 0.31
    with pytest.raises(ValueError, match="population"):
        render(data, "en")


@pytest.mark.parametrize("articles", [(), ("en",), ("zh",)])
def test_study_charts_do_not_require_either_optional_language_article(tmp_path, articles):
    run = example(tmp_path / "run")
    content = tmp_path / "content"
    content.mkdir()
    write_json(content / "study.json", study())
    for lang in articles:
        (content / f"{lang}.md").write_text("Selection analysis.", encoding="utf-8")
    root = build(run, tmp_path / "report", content=content)
    for prefix in ("", "zh-"):
        page = BeautifulSoup(
            (root / (prefix + "research.html")).read_text(encoding="utf-8"), "html.parser"
        )
        assert len(page.select("[data-benchmark-study]")) == 1
    assert check(root)["identity"]


@pytest.mark.parametrize(
    "url",
    [
        "https://user:token@example.org/data",
        "https://127.0.0.1/data",
        "https://10.0.0.1/data",
        "https://169.254.169.254/data",
        "https://192.0.2.1/data",
        "https://[::1]/data",
        "https://[fd00::1]/data",
        "https://localhost/data",
        "https://source/data",
        "https://source.local/data",
        "https://source.internal/data",
        "https://example.org/data?api_key=private-credential",
        "https://example.org:bad/data",
        "https://%31%32%37.0.0.1/data",
        "https://0x7f.0.0.1/data",
        "https://example.org/data?X-Amz-Signature=private-signature",
    ],
)
def test_private_or_credentialed_sources_fail_before_any_report_file(tmp_path, url):
    run = example(tmp_path / "run")
    content = tmp_path / "content"
    content.mkdir()
    data = study()
    data["panels"][0]["sources"][0]["url"] = url
    write_json(content / "study.json", data)
    output = tmp_path / "report"
    with pytest.raises(ValueError):
        build(run, output, content=content)
    assert not output.exists()
