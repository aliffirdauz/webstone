"""Publish a diagnostic view of complete live Web Extract query measurements."""

import json
import zipfile
from collections import Counter
from html import escape, unescape
from pathlib import Path

from bs4 import BeautifulSoup

from harness.record_io import json_dumps
from harness.reporting.links import check as check_links
from harness.reporting.presentation import check_presentation
from harness.reporting.release_check import check_report_identity
from harness.web_extract import report
from harness.web_extract.dataset import benchmark_config, case_input_relative
from harness.web_extract.pipeline import digest, read_json, save_json, validate_dataset

MODE = "query-diagnostic"
DATA = "data/query-results.json"
STYLE = Path(__file__).parent / "assets/query-leaderboard.css"
SIDEBAR = (
    '<aside class="query-sidebar" aria-label="Webstone">'
    '<a class="query-brand" href="https://webstone.lexmount.io/">Webstone</a>'
    '<p>Web Tools</p><a class="query-track" href="index.html">Web Extract</a>'
    '<a class="query-leaderboard" '
    'href="https://webstone.lexmount.io/?track=webextract">官方总榜 ↗</a>'
    "</aside>"
)
NOTICE = {
    "en": "Live diagnostic · frozen references · machine scoring",
    "zh": "线上诊断实测 · 冻结参考答案 · 机器评分",
}
PRIMARY_ROUTES = ("index", "results", "dataset", "protocol", "interpretation", "review")


def page_label(route):
    return "审计与修正" if route == "review" else report.page_label(route, "zh")


def selected_content(profile, content=None):
    instance = read_json(profile)
    binding = instance["research_report"]["content"]
    relative = Path(binding["path"])
    path = profile.parent / relative
    if (
        relative.is_absolute()
        or ".." in relative.parts
        or path.is_symlink()
        or digest(path.read_bytes()) != binding["sha256"]
        or (content is not None and content.resolve() != path.resolve())
    ):
        raise ValueError("Query report content differs from the selected profile")
    if instance.get("independent_result_review_scope") not in (None, "none"):
        raise ValueError("The query diagnostic has no independent result review")
    return read_json(path), path


def verified_matrix(home, profile, model):
    """Use the same source and scoring verification that feeds the total board."""
    dataset = validate_dataset(
        home, profile, require_runtime_evaluator=bool(model.get("evidence_runs"))
    )
    if (
        dataset.get("input_mode") != "live"
        or benchmark_config(home)["benchmark"].reference_format != "json"
    ):
        raise ValueError("The query diagnostic requires live JSON queries")
    manifest = home / "dataset/manifest.json"
    source_manifest = Path(model["dataset_manifest"])
    if source_manifest.is_symlink() or digest(source_manifest.read_bytes()) != digest(
        manifest.read_bytes()
    ):
        raise ValueError("Query report dataset binding differs")
    truth = read_json(home / "dataset/dataset/ground-truth.json")
    cases = {}
    for cid, value in truth.items():
        request = read_json(home / "dataset" / case_input_relative(cid, value))
        cases[cid] = {
            "page_id": value["task"]["page_id"],
            "query_id": value["task"]["queries"][0]["id"],
            "domain": value["domain"],
            "site": value["site"],
            "url": request["url"],
            "query": request["query"],
            "schema": request["schema"],
            "reference": value["values"],
        }
    if any(len(value["task"]["queries"]) != 1 for value in truth.values()):
        raise ValueError("Query report requires one query per case")
    methods = {}
    for selection in model["evidence_runs"]:
        source = report.resolve_run_path(home, selection["run"])
        contract, rows, receipt = report.cohort_source(source, selection, home, truth)
        method = contract["methods"][0]
        if method in methods or not receipt.get("measurement_sha256") or receipt["certified"]:
            raise ValueError("Query report requires distinct, complete live measurements")
        scores = receipt["scores"][method]
        verdicts = {item["id"]: item for item in scores["requests"]}
        if set(verdicts) != set(truth):
            raise ValueError("Query scoring does not cover the bound population")
        results = {}
        for row in rows:
            cid = row["case_id"]
            if (
                row["input_sha256"]
                != dataset["files"][case_input_relative(cid, truth[cid])]["sha256"]
            ):
                raise ValueError("Query request binding differs from the measured call")
            results[cid] = {
                "accepted": verdicts[cid]["accepted"],
                "schema_valid": verdicts[cid]["schema_valid"],
                "http_status": row.get("http_status"),
                "elapsed_seconds": row.get("elapsed_seconds"),
                "structured": row.get("compatibility") == "structured_output",
                "failure_stage": report.failure_stage(row),
            }
        methods[method] = {
            "results": results,
            "page_all_correct": scores["page_all_correct"],
            "plan_sha256": selection["plan_sha256"],
            "measurement_sha256": receipt["measurement_sha256"],
            "execution_policy": contract["execution_policy"],
            "physical_calls": sum(len(row.get("physical_attempts", [row])) for row in rows),
            "retry_seconds": sum(row.get("retry_execution_seconds", 0) for row in rows),
            **(
                {"resource_admission": receipt["resource_admission"]}
                if receipt.get("resource_admission")
                else {}
            ),
            **(
                {"admission_correction": receipt["admission_correction"]}
                if receipt.get("admission_correction")
                else {}
            ),
        }
        if receipt.get("assessment"):
            original = read_json(source / "scores.json")["scores"][method]
            original_verdicts = {item["id"]: item["accepted"] for item in original["requests"]}
            methods[method]["revision"] = {
                "assessment_sha256": receipt["assessment"]["sha256"],
                "previous_accepted": sum(original_verdicts.values()),
                "changed_cases": [
                    cid for cid in truth if original_verdicts[cid] != results[cid]["accepted"]
                ],
            }
    for binding in model.get("saved_query_runs", []):
        from harness.web_extract.saved_query_evidence import load_calls, load_report, load_subagent

        loader = {
            "native-subagent": load_subagent,
            "saved-calls": load_calls,
            "saved-report": load_report,
        }[binding["kind"]]
        options = {"scoring": read_json(profile)["scoring"]} if loader is load_report else {}
        method, value = loader(Path(binding["path"]), binding, home, truth, **options)
        participant = binding.get("participant", method)
        if not isinstance(participant, str) or not participant.strip():
            raise ValueError("Saved query participant must have a nonempty identity")
        if participant in methods:
            raise ValueError("Duplicate saved query participant")
        if binding.get("revised"):
            from harness.web_extract.query_details import read_bound, revised_measurement

            detail = model["query_details"]
            relative = Path(detail["path"])
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError("Unsafe query detail index")
            content = read_json(profile)["research_report"]["content"]["path"]
            path = (profile.parent / content).parent / relative
            _, index = read_bound({**detail, "path": str(path)}, {})
            spec = index["methods"][participant]
            if spec["kind"] != "calls" or spec["method"] != method:
                raise ValueError("Revised participant and detail method differ")
            value = revised_measurement(home, truth, value, spec)
        methods[participant] = value
    if not methods or set(methods) != set(model["participants"]):
        raise ValueError("Query report must bind every declared method exactly once")
    matrix = {"cases": cases, "methods": methods}
    instructions = read_json(profile).get("extraction_instructions")
    if instructions:
        matrix["instructions"] = instructions
    if model.get("dataset_edition"):
        matrix["dataset_edition"] = model["dataset_edition"]
        matrix["result_reviews"] = model.get("result_reviews", {})
    if model.get("leaderboard_reports"):
        matrix["leaderboard_reports"] = archived_leaderboard_reports(model)
    return matrix


def archived_leaderboard_reports(model):
    """Retain a published edition's scores without applying another edition's tasks."""
    from harness.reporting.publication import archive_inventory

    assets = {item["path"]: item for item in model.get("assets", [])}
    sources = []
    participants = set(model["participants"])
    for binding in model.get("leaderboard_reports", []):
        asset = assets[binding["archive"]]
        path = Path(asset["source"])
        if (not path.is_absolute() or path.is_symlink()
                or digest(path.read_bytes()) != asset["sha256"]):
            raise ValueError("Archived leaderboard requires an immutable absolute asset source")
        with zipfile.ZipFile(path) as bundle:
            raw = bundle.read("report-manifest.json")
            manifest = json.loads(raw)
            if digest(raw) != binding["manifest_sha256"] or manifest["mode"] != MODE:
                raise ValueError("Archived leaderboard report identity differs")
            expected = {**manifest["files"], "report-manifest.json": digest(raw)}
            if archive_inventory(path) != expected:
                raise ValueError("Archived leaderboard files differ from their frozen report")
            matrix = json.loads(bundle.read(DATA))
        if (not matrix["cases"] or not binding["methods"]
                or len(matrix["cases"]) != manifest["case_count"]):
            raise ValueError("Archived leaderboard task population differs")
        source = {"archive": binding["archive"], "manifest_sha256": digest(raw),
                  "methods": {}, "labels": {}, "prices": {}}
        for method, selection in binding["methods"].items():
            participant = selection["participant"]
            value = matrix["methods"][method]
            if participant in participants or set(value["results"]) != set(matrix["cases"]):
                raise ValueError("Archived leaderboard participant or population differs")
            participants.add(participant)
            pages = {}
            for cid, case in matrix["cases"].items():
                pages.setdefault(case["page_id"], []).append(value["results"][cid]["accepted"])
            if (value["page_all_correct"]["accepted"] != sum(all(v) for v in pages.values())
                    or value["page_all_correct"]["total"] != len(pages)):
                raise ValueError("Archived leaderboard page scores differ")
            if manifest["method_labels"][method] != selection["source_label"]:
                raise ValueError("Archived leaderboard source method differs")
            if not isinstance(selection.get("replace_current", False), bool):
                raise ValueError("replace_current must be a boolean")
            if selection.get("replace_current"):
                if method not in model["participants"]:
                    raise ValueError("Replacement requires the same original method")
                source.setdefault("replaces", {})[participant] = method
                if model.get("result_reviews"):
                    if method not in matrix.get("result_reviews", {}):
                        raise ValueError("Replacement requires its own review coverage")
                    source.setdefault("reviews", {})[participant] = matrix["result_reviews"][method]
            if matrix.get("dataset_edition"):
                source["dataset_edition"] = matrix["dataset_edition"]
            source["methods"][participant] = value
            source["labels"][participant] = selection["label"]
            source["prices"][participant] = manifest["prices"][method]
        sources.append(source)
    return sources


def leaderboard_view(matrix, labels, prices):
    """Compose summary rows only; each edition keeps its original case-detail authority."""
    methods, labels, prices = dict(matrix["methods"]), dict(labels), dict(prices)
    editions = dict.fromkeys(methods, matrix.get("dataset_edition"))
    for source in matrix.get("leaderboard_reports", []):
        for participant, previous in source.get("replaces", {}).items():
            if previous not in methods or participant not in source["methods"]:
                raise ValueError("Missing or duplicate leaderboard replacement")
            for mapping in (methods, labels, prices, editions):
                mapping.pop(previous)
        editions.update(dict.fromkeys(source["methods"], source.get("dataset_edition")))
        methods.update(source["methods"])
        labels.update(source["labels"])
        prices.update(source["prices"])
    if any(editions.values()) and not all(
        isinstance(v, str) and v.strip() for v in editions.values()
    ):
        raise ValueError("Each ranked configuration needs a dataset edition")
    return {**matrix, "methods": methods, "editions": editions}, labels, prices


def metric_table(matrix, labels):
    records = []
    for method, value in matrix["methods"].items():
        results = value["results"].values()
        total = len(value["results"])
        accepted = sum(row["accepted"] for row in results)
        pages = value["page_all_correct"]
        label = escape(labels[method])
        edition = matrix.get("editions", {}).get(method)
        if edition:
            label = (
                f'<span class="edition-label"><span>{label}</span> '
                f'<sup class="dataset-edition" title="题集版本">{escape(edition)}</sup></span>'
            )
        records.append(
            (
                accepted / total,
                [
                    label,
                    f"{accepted} / {total}",
                    f"{accepted / total:.2%}",
                    str(sum(row["structured"] for row in results)),
                    f"{pages['accepted']} / {pages['total']}",
                    str(sum(row["http_status"] is None for row in results))
                    if value.get("http_status_applicable", True)
                    else "—",
                ],
            )
        )
    records.sort(key=lambda item: (-item[0], unescape(item[1][0]).strip()))
    return report.record_comparison(
        [
            "方法",
            "正确 / 全部",
            "查询准确率 ↑",
            "采集时识别的结构化回包",
            "全对网页 / 全部",
            "无 HTTP 回应",
        ],
        [row for _, row in records],
        {2: ("query-accuracy", "max", [n for n, _ in records])},
        pin_method=True,
        rank_column=2,
    )


def timing_rows(matrix):
    return [
        {"method": method, "elapsed_seconds": row["elapsed_seconds"]}
        for method, measurements in matrix["methods"].items()
        for row in measurements["results"].values()
    ]


def timing_table(matrix, labels, prices):
    return report.operating_metrics(
        list(labels),
        timing_rows(matrix),
        prices,
        "zh",
        {key: f"{name} · {edition}" if (edition := matrix.get("editions", {}).get(key)) else name
         for key, name in labels.items()},
        compared=(),
    )


def revision_table(matrix, labels):
    total = len(matrix["cases"])
    rows = []
    for method, value in matrix["methods"].items():
        if "revision" not in value:
            continue
        revision = value["revision"]
        before = revision["previous_accepted"]
        after = sum(row["accepted"] for row in value["results"].values())
        rows.append(
            [
                escape(labels[method]),
                f"{before} / {total} ({before / total:.2%})",
                f"{after} / {total} ({after / total:.2%})",
                "、".join(f"<code>{escape(cid)}</code>" for cid in revision["changed_cases"])
                or "无",
            ]
        )
    if not rows:
        return ""
    return "<h2>评分修正</h2>" + report.table(
        ["方法", "原评分", "修正后", "判定变化的案例"], rows, attrs="data-query-revision"
    )


def assemble(output, content, *, home, run, language, profile):
    report.require_external_output(output)
    if language != "zh" or (output.exists() and any(output.iterdir())):
        raise ValueError("The query diagnostic needs an empty output directory and Chinese edition")
    model, content = selected_content(profile, content)
    matrix = verified_matrix(home, profile, model)
    labels = {m: item["label"] for m, item in model["participants"].items()}
    output.mkdir(parents=True, exist_ok=True)
    (output / "style.css").write_text(
        report.CSS + "\n" + STYLE.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (output / "app.js").write_text(report.JS, encoding="utf-8")
    report.copy_report_assets(output, content, model)
    profile_view = report.copy_input_profile(output, profile)
    save_json(output / DATA, matrix)
    from harness.web_extract import query_details

    detail_pages, detail_receipts = query_details.assemble(
        matrix, model, content, home, output=output
    )
    navigation = [
        {"route": route, "label": page_label(route), "primary": route in PRIMARY_ROUTES}
        for route in (
            *PRIMARY_ROUTES,
            *(route for route in report.PAGES if route not in PRIMARY_ROUTES),
        )
    ]
    return report.ExtractEvidence(
        output=output,
        mode=MODE,
        model=model,
        content=content,
        profile=profile,
        home=home,
        language=language,
        languages=(language,),
        methods=list(labels),
        labels=labels,
        truth=matrix["cases"],
        rows=[],
        prices=model["prices"],
        audit=None,
        completion=None,
        input_profile=profile_view,
        public_receipts=[profile_view, *detail_receipts],
        observations=len(matrix["cases"]) * len(labels),
        planned_methods=list(labels),
        title=model["title"],
        details={**matrix, "detail_pages": detail_pages},
        manifest={
            "query_detail_renderer_sha256": digest(Path(query_details.__file__).read_bytes()),
            "query_detail_cases": {cid: query_details.case_route(cid) for cid in detail_pages}
            if detail_pages
            else {},
        },
        page_options={"notice": NOTICE[language], "sidebar": SIDEBAR, "navigation": navigation},
    )


def dataset_page(cases, detail_pages=()):
    """Expose the frozen tasks through the shared searchable inventory and native details."""

    def details(label, value, attribute):
        text = escape(json_dumps(value, ensure_ascii=False, indent=2))
        return f"<details {attribute}><summary>{label}</summary><pre>{text}</pre></details>"

    rows = []
    for cid, case in cases.items():
        url = escape(case["url"], quote=True)
        rows.append(
            [
                ('<a href="' + detail_pages[cid] + '.html">' + f"<code>{escape(cid)}</code></a>")
                if cid in detail_pages
                else f"<code>{escape(cid)}</code>",
                escape(case["page_id"]) + "<br><small>" + escape(case["domain"]) + "</small>",
                f'<a href="{url}" target="_blank" rel="noopener noreferrer">{url}</a>',
                "<code>"
                + escape(case["query_id"])
                + "</code>"
                + "<details data-query-text><summary>"
                + report.message("query_dataset_view_query", "zh")
                + "</summary><p>"
                + escape(case["query"])
                + "</p></details>",
                details(
                    report.message("query_dataset_view_schema", "zh"),
                    case["schema"],
                    "data-query-schema",
                )
                + details(
                    report.message("query_dataset_view_reference", "zh"),
                    case["reference"],
                    "data-query-reference",
                ),
            ]
        )
    return (
        "<section data-query-dataset>"
        + "<p>"
        + report.message(
            "query_dataset_summary",
            "zh",
            cases=len(cases),
            pages=len({c["page_id"] for c in cases.values()}),
        )
        + "</p>"
        + report.dataset_controls("zh")
        + report.table(
            report.message("query_dataset_headers", "zh"),
            rows,
            inventory=True,
            attrs="data-dataset-inventory data-sortable",
        )
        + '<p><a href="../data/query-results.json">'
        + report.message("query_dataset_download", "zh")
        + "</a></p>"
        + "</section>"
    )


def check_dataset_page(document, cases, detail_pages=()):
    expected = BeautifulSoup(
        report.page(
            "zh",
            "dataset",
            page_label("dataset"),
            dataset_page(cases, detail_pages),
            state=MODE,
        ),
        "html.parser",
    )
    if document.select("[data-query-dataset]") != expected.select("[data-query-dataset]"):
        raise ValueError("Query dataset inventory or task details differ from frozen inputs")


def home_reviews(model, matrix, labels):
    """Keep historical reviews on the audit page and show the selected run on the home page."""
    reviews = dict(model.get("result_reviews") or {})
    methods = dict(matrix["methods"])
    labels = dict(labels)
    for source in matrix.get("leaderboard_reports", []):
        for current, previous in source.get("replaces", {}).items():
            if reviews:
                reviews.pop(previous)
                reviews[current] = source["reviews"][current]
            methods.pop(previous)
            labels.pop(previous)
            methods[current] = source["methods"][current]
            labels[current] = source["labels"][current]
    return review_table({"result_reviews": reviews}, labels, methods)


def review_table(model, labels, methods):
    reviews = model.get("result_reviews")
    if not reviews:
        return ""
    if set(reviews) != set(labels):
        raise ValueError("Review coverage must name every participant")
    rows = []
    for method, label in labels.items():
        item = reviews[method]
        if (
            type(item["total"]) is not int
            or type(item["reviewed"]) is not int
            or item["total"] != len(methods[method]["results"])
            or not 0 <= item["reviewed"] <= item["total"]
        ):
            raise ValueError("Invalid review coverage")
        rows.append(
            [
                escape(label),
                escape(item["status"]),
                f"{item['reviewed']} / {item['total']}",
                escape(item["scope"]),
                escape(item["remaining"]),
            ]
        )
    return (
        "<section data-query-reviews><h2>结果审核状态</h2>"
        + report.table(report.message("query_review_headers", "zh"), rows)
        + "</section>"
    )


def result_cell(result, *, http_status_applicable=True):
    verdict = "正确" if result["accepted"] else "未通过"
    http = (result["http_status"] or "无回应") if http_status_applicable else "原生子任务"
    seconds = result["elapsed_seconds"]
    timer = f"{seconds:.2f} 秒" if seconds is not None else "—"
    stage = result["failure_stage"] if not result["accepted"] else ""
    return f"{verdict} · {http} · {timer}" + (f" · {escape(stage)}" if stage else "")


def result_table(matrix, labels, detail_pages=()):
    from harness.web_extract.query_details import method_anchor

    table = BeautifulSoup(
        report.table(
            ["案例 ID", "查询", *map(escape, labels.values())],
            [
                [
                    f"<code>{escape(cid)}</code>",
                    escape(case["query_id"]),
                    *(
                        (
                            '<a data-query-detail-link href="'
                            + detail_pages[cid]
                            + ".html#"
                            + method_anchor(method)
                            + '">'
                            if cid in detail_pages
                            else ""
                        )
                        + result_cell(
                            matrix["methods"][method]["results"][cid],
                            http_status_applicable=matrix["methods"][method].get(
                                "http_status_applicable", True
                            ),
                        )
                        + ("</a>" if cid in detail_pages else "")
                        for method in labels
                    ),
                ]
                for cid, case in matrix["cases"].items()
            ],
            inventory=True,
            attrs="data-query-inventory data-sortable",
        ),
        "html.parser",
    )
    for (cid, _case), row in zip(matrix["cases"].items(), table.select("tbody tr"), strict=True):
        row["data-case"] = cid
        for method, cell in zip(labels, row.select("td")[2:], strict=True):
            cell["data-case"] = cid
            cell["data-method"] = method
            cell["data-status"] = (
                "pass" if matrix["methods"][method]["results"][cid]["accepted"] else "fail"
            )
    return (
        '<form data-query-controls class="controls"><label>'
        + report.message("dataset_search", "zh")
        + '<input type="search"></label>'
        + report.case_comparison_controls(list(labels), labels, "zh")
        + "<output></output></form>"
        + str(table)
    )


def pages(evidence, language, write):
    matrix, labels, model = evidence.details, evidence.labels, evidence.model
    methods = matrix["methods"]
    board, board_labels, board_prices = leaderboard_view(matrix, labels, evidence.prices)
    comparison = metric_table(board, board_labels)
    cases = matrix["cases"]
    detail_pages = evidence.manifest.get("query_detail_cases", {})

    bodies = {
        "index": "<section data-core-metrics>"
        + comparison
        + "</section>"
        + "<p>准确率越高越好。耗时以秒计，包含失败请求，越低越好。"
        "同一网页的查询全部通过才计为全对网页。</p>"
        + timing_table(board, board_labels, board_prices)
        + home_reviews(model, matrix, labels),
        "dataset": dataset_page(cases, detail_pages),
        "results": result_table(matrix, labels, detail_pages),
        "protocol": report.table(
            ["方法", "并发", "实际调用", "恢复重试耗时（秒）"],
            [
                [
                    escape(labels[m]),
                    item["execution_policy"]["max_in_flight"],
                    item["physical_calls"],
                    f"{item['retry_seconds']:.3f}",
                ]
                for m, item in methods.items()
            ],
        ),
        "candidates": "<ul>"
        + "".join(f"<li>{escape(name)}</li>" for name in labels.values())
        + "</ul>",
        "research": "<p>HTTP 状态、Schema 合法性和评分结果可在逐条数据中查询。</p>"
        '<p><a href="interpretation.html">查看结果解读</a> · '
        '<a href="review.html">查看审计与评分修正</a></p>',
        "accounts": report.price_table(list(labels), evidence.prices, language, labels),
        "review": f"<p>机器评分 {evidence.observations:,} 条。</p>"
        + review_table(model, labels, methods)
        + revision_table(matrix, labels),
        "interpretation": "<section data-interpretation-comparison>"
        + comparison
        + "</section>"
        + failure_table(matrix, labels),
    }
    for route in report.PAGES:
        addition = model.get("pages", {}).get(route, {}).get("body", "")
        heading = evidence.title if route == "index" else page_label(route)
        write(language, route, heading, bodies[route] + addition)
    if matrix.get("detail_pages"):
        from harness.web_extract.query_details import case_body

        for cid, record in matrix["detail_pages"].items():
            write(
                language,
                "results",
                report.message("query_detail_title", language, query=cases[cid]["query_id"]),
                case_body(cid, cases[cid], record, labels, instructions=matrix.get("instructions")),
                detail_file=detail_pages[cid],
            )


def failure_table(matrix, labels):
    statuses = {
        method: Counter(row["http_status"] for row in item["results"].values())
        for method, item in matrix["methods"].items()
    }
    columns = sorted({status for counts in statuses.values() for status in counts if status})
    return "<h2>HTTP 回应分布</h2>" + report.table(
        ["方法", "无回应", *map(str, columns)],
        [
            [escape(labels[m]), counts[None], *(counts[status] for status in columns)]
            if matrix["methods"][m].get("http_status_applicable", True)
            else [escape(labels[m]), "—", *("—" for _ in columns)]
            for m, counts in statuses.items()
        ],
        attrs="data-query-http-statuses",
    )


def build(output, content, *, home, run, language, profile):
    body = report.ReportBody(
        assemble,
        pages,
        report._record_entry,
        (*report.RECORD_BODY.manifest_keys, "query_detail_cases", "query_detail_renderer_sha256"),
    )
    return report.render(
        body, output, content, home=home, run=run, language=language, profile=profile
    )


def verify_authority(output, profile, home):
    manifest = read_json(output / "report-manifest.json")
    if home is None:
        raise ValueError("Query report verification requires the benchmark home")
    model, content = selected_content(profile)
    if manifest["method_labels"] != {
        method: item["label"] for method, item in model["participants"].items()
    }:
        raise ValueError("Query report method labels differ from the selected profile")
    matrix = verified_matrix(home, profile, model)
    if (
        manifest["content_sha256"] != digest(content.read_bytes())
        or manifest["dataset_manifest_sha256"]
        != digest((home / "dataset/manifest.json").read_bytes())
        or read_json(output / DATA) != matrix
    ):
        raise ValueError("Query report results or population differ from frozen measurements")
    for route in ("index", "review"):
        document = BeautifulSoup(
            (output / "zh" / (route + ".html")).read_text(encoding="utf-8"), "html.parser"
        )
        expected = BeautifulSoup(
            home_reviews(model, matrix, manifest["method_labels"])
            if route == "index"
            else review_table(model, manifest["method_labels"], matrix["methods"]),
            "html.parser",
        )
        if document.select("[data-query-reviews]") != expected.select("[data-query-reviews]"):
            raise ValueError("Query review status differs from bound review evidence")
    from harness.web_extract import query_details

    details, receipts = query_details.assemble(read_json(output / DATA), model, content, home)
    if details is not None:
        for cid, record in details.items():
            path = output / (
                "public-evidence/query-details/" + query_details.case_route(cid) + ".json"
            )
            if read_json(path) != record:
                raise ValueError("Query detail answer or evidence differs from frozen sources")
        declared = [
            r
            for r in manifest["public_evidence_views"]
            if r["path"].startswith("public-evidence/query-details/")
        ]
        if declared != receipts:
            raise ValueError("Query detail public views differ from frozen evidence")
    elif manifest.get("query_detail_cases"):
        raise ValueError("Query detail pages have no frozen source authority")
    for asset in model.get("assets", []):
        if manifest["files"].get(asset["path"]) != asset["sha256"]:
            raise ValueError("Public report asset differs from its frozen content")


def file_risk(name, raw):
    """Frozen task definitions retain public documentation examples.

    Frozen public task text is checked byte-for-byte against bound inputs separately.
    The ordinary publication scanner still owns every other field and file.
    """
    if name == DATA:
        value = read_json_bytes(raw)
        value["cases"] = {
            cid: {
                key: item
                for key, item in case.items()
                if key not in {"query", "schema", "reference"}
            }
            for cid, case in value["cases"].items()
        }
        raw = json_dumps(value, ensure_ascii=False).encode()
    elif name == "zh/dataset.html" or name.startswith("zh/case-"):
        page = BeautifulSoup(raw, "html.parser")
        if name == "zh/dataset.html":
            section = page.select_one("[data-query-dataset]")
            fields = "[data-query-text], [data-query-schema], [data-query-reference]"
        else:
            section = page.select_one("[data-query-detail]")
            fields = "[data-task-query], [data-task-schema], [data-task-reference]"
        if section:
            for detail in section.select(fields):
                detail.decompose()
        raw = str(page).encode()
    return report.public_risk(raw)


def read_json_bytes(raw):
    from harness.web_extract.query_contract import strict_json

    return strict_json(raw.decode("utf-8"))


def check(output, *, release=False, visual_receipt=None):
    manifest = read_json(output / "report-manifest.json")
    check_report_identity(output, manifest, "web-extract")
    report.report_editions(manifest)
    report.check_template_pages(output, manifest)
    report.check_page_titles(output, manifest)
    report.check_input_profile(output, manifest)
    if any(manifest.get(key) != value for key, value in report.report_dependencies().items()):
        raise ValueError("Query report assets changed; rebuild required")
    if (output / "style.css").read_text(encoding="utf-8") != report.CSS + "\n" + STYLE.read_text(
        encoding="utf-8"
    ):
        raise ValueError("Query report leaderboard styles changed; rebuild required")
    matrix = read_json(output / DATA)
    labels = manifest["method_labels"]
    report.check_cost_disclosures(
        output,
        manifest,
        plans={method: [value["plan_sha256"]] for method, value in matrix["methods"].items()},
    )
    report.check_price_coverage(output, list(labels), manifest["prices"], "zh", labels)
    if (
        set(labels) != set(matrix["methods"])
        or len(matrix["cases"]) != manifest["case_count"]
        or manifest["observations"] != len(labels) * len(matrix["cases"])
        or any(
            set(value["results"]) != set(matrix["cases"]) for value in matrix["methods"].values()
        )
    ):
        raise ValueError("Query report has an incomplete comparison")
    files = {path.relative_to(output).as_posix() for path in output.rglob("*") if path.is_file()}
    if files != set(manifest["files"]) | {"report-manifest.json"}:
        raise ValueError("Query report has undeclared or missing files")
    for name in files:
        path = output / name
        raw = path.read_bytes()
        if (
            path.is_symlink()
            or file_risk(name, raw)
            or (name in manifest["files"] and digest(raw) != manifest["files"][name])
        ):
            raise ValueError("Unsafe or changed query report file: " + name)
    board, board_labels, board_prices = leaderboard_view(matrix, labels, manifest["prices"])
    comparison = BeautifulSoup(metric_table(board, board_labels), "html.parser").table
    check_links(output)
    for route, selector in (
        ("index", "[data-core-metrics]"),
        ("interpretation", "[data-interpretation-comparison]"),
    ):
        document = BeautifulSoup(
            (output / "zh" / (route + ".html")).read_text(encoding="utf-8"), "html.parser"
        )
        if document.select_one(selector + " table") != comparison:
            raise ValueError("Query report comparison differs from the measured results")
    home = BeautifulSoup((output / "zh/index.html").read_text(encoding="utf-8"), "html.parser")
    timings = BeautifulSoup(timing_table(board, board_labels, board_prices), "html.parser")
    for anchor in timings.select('a[href="accounts.html"]'):
        anchor["href"] = "zh/accounts.html"
    if home.select_one("[data-operating-metrics]") != timings.select_one(
        "[data-operating-metrics]"
    ):
        raise ValueError("Query report latency table differs from the measured results")
    review = BeautifulSoup((output / "zh/review.html").read_text(encoding="utf-8"), "html.parser")
    revision_selector = "[data-query-revision]"
    expected_revision = BeautifulSoup(revision_table(matrix, labels), "html.parser")
    if review.select(revision_selector) != expected_revision.select(revision_selector):
        raise ValueError("Query report revision table differs from frozen scoring")
    expected_failures = BeautifulSoup(failure_table(matrix, labels), "html.parser")
    if document.select_one("[data-query-http-statuses]") != expected_failures.select_one(
        "[data-query-http-statuses]"
    ):
        raise ValueError("Query report HTTP counts differ from the measured results")
    results = BeautifulSoup((output / "zh/results.html").read_text(encoding="utf-8"), "html.parser")
    expected_results = BeautifulSoup(
        report.page(
            "zh",
            "results",
            page_label("results"),
            result_table(matrix, labels, manifest.get("query_detail_cases", {})),
            state=MODE,
        ),
        "html.parser",
    )
    selector = "[data-query-inventory]"
    if results.select(selector) != expected_results.select(selector):
        raise ValueError("Query report result table differs from the measured results")
    check_dataset_page(
        BeautifulSoup((output / "zh/dataset.html").read_text(encoding="utf-8"), "html.parser"),
        matrix["cases"],
        manifest.get("query_detail_cases", {}),
    )
    for route in report.PAGES:
        path = output / "zh" / (route + ".html")
        document = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
        notice = document.select_one('[data-evidence-state="query-diagnostic"]')
        if notice is None or notice.get_text(strip=True) != NOTICE["zh"]:
            raise ValueError("Query report diagnostic notice is missing")
        if document.select_one(".query-sidebar .query-track") is None:
            raise ValueError("Query report leaderboard navigation is missing")
        check_presentation(document)
    if manifest.get("query_detail_cases"):
        from harness.web_extract import query_details
        from harness.web_extract.query_details import case_route, check_pages

        if manifest.get("query_detail_renderer_sha256") != digest(
            Path(query_details.__file__).read_bytes()
        ):
            raise ValueError("Query detail renderer changed; rebuild required")
        if manifest["query_detail_cases"] != {cid: case_route(cid) for cid in matrix["cases"]}:
            raise ValueError("Query detail route inventory differs")
        check_pages(output, matrix, labels)
    if release:
        report.check_visual_receipt(output, manifest, visual_receipt)
    return manifest
