"""Render saved CAPTCHA evidence through the common report shell and page roles."""

from pathlib import Path

from bs4 import BeautifulSoup
from markdown_it import MarkdownIt

from harness.captcha.pipeline import SCHEMA, read_scored, summarize
from harness.captcha.study import render as render_study
from harness.record_io import file_sha256, read_json, write_json
from harness.reporting import shell
from harness.reporting.charts import Bar, ranked_bars
from harness.reporting.charts import charts as chart_group
from harness.reporting.presentation import esc
from harness.reporting.release_check import ReleaseRules, validate_release
from harness.reporting.templates import Page, TrackTemplate, Variant, check_page, compose
from harness.safety import reject_evidence_symlinks

PAGES = tuple(
    Page(key, key, route, title)
    for key, route, title in (
        ("home", "index.html", "Results"),
        ("datasets", "datasets.html", "Test pages"),
        ("methodology", "methodology.html", "Methodology"),
        ("results", "attempts.html", "Attempts"),
        ("interpretation", "research.html", "Benchmark selection"),
        ("reproduce", "reproduce.html", "Reproduce"),
    )
)
TEMPLATE = TrackTemplate(
    "captcha", 1, (Variant("native-services", 1, PAGES, frozenset({"review", "changes"})),)
)
STYLE = (Path(__file__).parent / "assets/report.css").read_text(encoding="utf-8")
SCRIPT = (Path(__file__).parent / "assets/report.js").read_text(encoding="utf-8")


def build(run_dir, output, *, content=None):
    model = read_scored(run_dir)
    content_root = Path(content) if content else None
    content_hashes = {}
    study = None
    if content_root and (content_root / "study.json").is_file():
        study = read_json(content_root / "study.json")
        for language in ("en", "zh"):
            render_study(study, language)
        content_hashes["study"] = file_sha256(content_root / "study.json")
    root = Path(output)
    root.mkdir(parents=True, exist_ok=False)
    if study:
        write_json(root / "study.json", study)
    cells = summarize(model)
    write_json(
        root / "results.json",
        {
            **model,
            "rows": [{k: v for k, v in row.items() if k != "error"} for row in model["rows"]],
        },
    )
    for language in ("en", "zh"):
        zh = language == "zh"
        translations = read_json(Path(__file__).with_name("messages.json"))

        def t(value, chinese=zh, messages=translations):
            if isinstance(value, list):
                return [t(item) for item in value]
            return messages[value] if chinese else value

        prefix = "zh-" if zh else ""
        destination = root
        destination.mkdir(exist_ok=True)
        labels = dict(
            zip(
                (p.key for p in PAGES),
                t(
                    [
                        "Results",
                        "Test pages",
                        "Methodology",
                        "Attempts",
                        "Benchmark selection",
                        "Reproduce",
                    ]
                ),
                strict=True,
            )
        )
        fills = {}
        tables, charts = [], []
        for fixture in model["fixtures"]:
            selected = [c for c in cells if c["type"] == fixture["type"]]
            winners = shell.numeric_winners(
                selected, {"rate": "max", "mean": "min", "p50": "min", "p95": "min"}
            )
            rows = []
            for cell in selected:
                method = model["profile"]["methods"][cell["provider"]]
                bounds = cell["interval"]
                row = (
                    '<tr><td data-sort-text="'
                    + esc(method["name"])
                    + '">'
                    + esc(method["name"])
                    + "</td>"
                )
                for metric, value, label, direction in (
                    (
                        "rate",
                        cell["rate"],
                        f"{cell['passed']}/{cell['total']} ({cell['rate'] * 100:.1f}%)",
                        "max",
                    ),
                    ("mean", cell["mean"], f"{cell['mean']:.2f}", "min"),
                    ("p50", cell["p50"], f"{cell['p50']:.2f}", "min"),
                    ("p95", cell["p95"], f"{cell['p95']:.2f}", "min"),
                ):
                    row += shell.numeric_cell(
                        label, value, metric, direction, winners.get(metric) == value
                    )
                row += (
                    f"<td>{bounds[0] * 100:.1f}% / {bounds[1] * 100:.1f}%</td>"
                    f'<td data-sort="{cell["errors"]}">{cell["errors"]}</td></tr>'
                )
                rows.append(row)
            tables.append(
                "<section><h2>"
                + esc(fixture["type"])
                + "</h2><p>"
                + esc(fixture["signal"])
                + "</p>"
                + shell.table(
                    t(
                        [
                            "Method",
                            "Passed / total",
                            "Mean (s)",
                            "P50 (s)",
                            "P95 (s)",
                            "95% interval",
                            "Errors",
                        ]
                    ),
                    rows,
                    primary_column=1,
                    action_columns=(5,),
                )
                + "</section>"
            )
            charts.append(
                ranked_bars(
                    [
                        Bar.rate(
                            esc(model["profile"]["methods"][c["provider"]]["name"]),
                            c["passed"],
                            c["total"],
                        )
                        for c in selected
                    ],
                    title=esc(fixture["type"]),
                    caption=t("Passes / all attempted sessions"),
                )
            )
        note = t(
            "Each test page is a separate population. All attempted sessions, including setup "
            "errors, "
            "count in the pass denominator. Timings include session setup, navigation, solving, "
            "evidence capture and cleanup for successes and failures. P50 is the median; P95 uses "
            "the nearest-rank percentile. Wilson intervals describe repeated visits to this "
            "fixture, "
            "not generalization across sites. Stars mark unique column extrema, not significance."
        )
        fills["home"] = {
            "lead": (
                "<p>" + t("Synthetic example; no provider was called.") + "</p>"
                if model["profile"].get("synthetic")
                else ""
            )
            + f"<p>{esc(note)}</p>",
            "core-comparison": "".join(tables),
            "findings": chart_group(*charts),
        }
        inventory = [
            [
                esc(f["type"]),
                '<a href="' + esc(f["url"]) + '">' + esc(f["url"]) + "</a>",
                esc(f["signal"]),
            ]
            for f in model["fixtures"]
        ]
        exclusions = "".join(
            "<li>" + esc(k) + ": " + esc(v) + "</li>" for k, v in model["excluded_types"].items()
        )
        fills["datasets"] = {
            "definition": shell.table(
                t(["Type", "Test page", "Success signal"]),
                [shell.cells(r) for r in inventory],
                sortable=False,
            ),
            "notes": "<h2>" + t("Excluded fixtures") + "</h2><ul>" + exclusions + "</ul>",
        }
        settings = [
            {"method": p, **model["profile"]["methods"][p]} for p in model["profile"]["providers"]
        ]
        protocol = t(
            "Provider-native handling; the harness never supplies an answer. "
            "Solver-disabled baselines are labeled separately. Acceptance can "
            "include automatic clearance. Risk scoring, protected-page access and fixed local text "
            "checks remain separate from interactive puzzle accuracy. Challenge incidence and "
            "conditional solving accuracy are unavailable: this acquisition protocol does not "
            "observe every challenge. Remote CPU and memory are not exposed by the providers. "
            "No independent result review is recorded in these acquisition receipts."
        )
        fills["methodology"] = {
            "protocol": "<p>"
            + esc(protocol)
            + "</p><dl>"
            + "".join(
                "<dt>"
                + esc(x["name"])
                + "</dt><dd>"
                + esc(x["configuration"])
                + "<br>"
                + esc(x["cost_note"])
                + "</dd>"
                for x in settings
            )
            + "</dl>",
            "notes": "<p>"
            + esc(model["started_at"])
            + " / "
            + esc(model["finished_at"])
            + "</p><p>"
            + esc(model["profile"]["revision"])
            + "</p>",
        }
        attempts = []
        for row in model["rows"]:
            attempts.append(
                "<tr data-attempt><td>"
                + esc(row["id"])
                + "</td><td>"
                + esc(row["status"])
                + "</td><td>"
                + esc(row["stage"])
                + "</td><td>"
                + esc(row["challenge"])
                + "</td><td>"
                + f"{row['total_ms'] / 1000:.2f}"
                + "</td></tr>"
            )
        fills["results"] = {
            "inventory": "<label>"
            + t("Find an attempt")
            + ' <input type="search"></label>'
            + shell.table(
                t(["Attempt", "Outcome", "Stage", "Challenge observed", "Total (s)"]),
                attempts,
                sortable=False,
            ),
            "notes": "<p>"
            + t(
                "Unknown challenge observations are not zero incidence. Raw provider error "
                "messages "
                "and screenshots are retained in the private run directory; public receipts omit "
                "session credentials and tokens."
            )
            + "</p>",
        }
        research = content_root / f"{language}.md" if content_root else None
        if research and research.is_file():
            text = research.read_text(encoding="utf-8")
            content_hashes[language] = file_sha256(research)
            article = BeautifulSoup(
                MarkdownIt("commonmark", {"html": False}).enable("table").render(text),
                "html.parser",
            )
            for table in article.find_all("table"):
                table.wrap(article.new_tag("div", attrs={"class": "scroll", "tabindex": "0"}))
            fills["interpretation"] = {
                "findings": (render_study(study, language) if study else "")
                + "<article>"
                + str(article)
                + "</article>"
            }
        else:
            fills["interpretation"] = {
                "notes": "<p>"
                + t("No benchmark-selection article is bound to this report.")
                + "</p>"
            }
        if study and not (research and research.is_file()):
            fills["interpretation"]["findings"] = render_study(study, language)
        fills["reproduce"] = {
            "commands": (
                "<pre>webstone captcha run --help\nwebstone captcha score --help\n"
                "webstone captcha report --help\nwebstone captcha check --help</pre>"
            ),
            "notes": '<a href="' + "" + 'results.json">' + t("Download public receipts") + "</a>",
        }
        for page in PAGES:
            document = shell.page(
                lang=language,
                base=None,
                title=labels[page.key],
                heading=labels[page.key],
                style=STYLE,
                script=SCRIPT,
                header=shell.header(
                    language=language,
                    brand="CAPTCHA",
                    home=prefix + "index.html",
                    current=prefix + page.route,
                    links=[(prefix + p.route, labels[p.key]) for p in PAGES],
                    switch=(("" if zh else "zh-") + page.route, "en" if zh else "zh"),
                ),
                eyebrow="Webstone",
                notice="",
                role=page.role,
                body=compose(page.role, fills[page.key]),
                dialog="",
            )
            (destination / (prefix + page.route)).write_text(document, encoding="utf-8")
    manifest = {
        "schema": SCHEMA,
        "template": TEMPLATE.record("native-services"),
        "content_hashes": content_hashes,
        "files": {str(p.relative_to(root)): file_sha256(p) for p in root.rglob("*") if p.is_file()},
    }
    write_json(root / "report-manifest.json", manifest)
    check(root)
    return root


def check(root):
    root = Path(root)
    reject_evidence_symlinks(root)
    manifest = read_json(root / "report-manifest.json")
    if manifest.get("schema") != SCHEMA or manifest.get("template") != TEMPLATE.record(
        "native-services"
    ):
        raise ValueError("Report template mismatch")

    def identity(directory):
        required = {
            "results.json",
            *(prefix + page.route for prefix in ("", "zh-") for page in PAGES),
        }
        actual = {p.relative_to(directory).as_posix() for p in directory.rglob("*") if p.is_file()}
        if set(manifest["files"]) != actual - {"report-manifest.json"} or not required <= set(
            manifest["files"]
        ):
            raise ValueError("Report hash inventory is incomplete")
        for relative, digest in manifest["files"].items():
            path = directory / relative
            if (
                not path.resolve().is_relative_to(directory.resolve())
                or file_sha256(path) != digest
            ):
                raise ValueError("Report evidence or presentation bytes changed")
        for prefix in ("", "zh-"):
            for page in PAGES:
                document = BeautifulSoup(
                    (directory / (prefix + page.route)).read_text(encoding="utf-8"), "html.parser"
                )
                check_page(document, page)
                if page.key == "interpretation":
                    study_path = directory / "study.json"
                    actual_study = document.select_one("[data-benchmark-study]")
                    if study_path.is_file():
                        expected_study = BeautifulSoup(
                            render_study(read_json(study_path), "zh" if prefix else "en"),
                            "html.parser",
                        ).select_one("[data-benchmark-study]")
                        if actual_study != expected_study:
                            raise ValueError("Displayed study disagrees with bound observations")
                    elif actual_study:
                        raise ValueError("Study chart has no bound observations")
                if page.key == "results":
                    expected = read_json(directory / "results.json")["rows"]
                    actual = [r.find_all("td") for r in document.select("tr[data-attempt]")]
                    if [[c.get_text() for c in r[:3]] for r in actual] != [
                        [r["id"], r["status"], r["stage"]] for r in expected
                    ]:
                        raise ValueError("Attempt inventory or failure evidence changed")
                if page.key == "home":
                    model = read_json(directory / "results.json")
                    tables = document.select('[data-slot="core-comparison"] table')
                    if len(tables) != len(model["fixtures"]) or len(
                        document.select("[data-report-charts] figure[data-chart]")
                    ) != len(model["fixtures"]):
                        raise ValueError("Every fixture needs its own comparison and checked chart")
                    for fixture, table in zip(model["fixtures"], tables, strict=True):
                        cells = [c for c in summarize(model) if c["type"] == fixture["type"]]
                        actual = table.select("tbody tr")
                        if len(actual) != len(cells):
                            raise ValueError("Comparison population changed")
                        for cell, row in zip(cells, actual, strict=True):
                            expected = [
                                model["profile"]["methods"][cell["provider"]]["name"],
                                f"{cell['passed']}/{cell['total']} ({cell['rate'] * 100:.1f}%)",
                                *(f"{cell[k]:.2f}" for k in ("mean", "p50", "p95")),
                                (
                                    f"{cell['interval'][0] * 100:.1f}% / "
                                    f"{cell['interval'][1] * 100:.1f}%"
                                ),
                                str(cell["errors"]),
                            ]
                            shown = [
                                td.get_text(" ", strip=True).removeprefix("★ ")
                                for td in row.find_all("td")
                            ]
                            if shown != expected:
                                raise ValueError("Displayed comparison disagrees with saved scores")
        return True

    return validate_release(root, ReleaseRules(identity=identity, languages=None))
