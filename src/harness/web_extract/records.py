"""Portable, source-qualified field cohorts using the maintained extraction pipeline.

Benchmark definitions and original references remain external inputs. This adapter
does not generate questions or answers and does not infer values from provider output.
"""

from __future__ import annotations

import re
import tempfile
from datetime import UTC
from pathlib import Path
from urllib.parse import urljoin

from harness.record_io import json_dumps


def source_text(node):
    """Preserve inline adjacency and structural value boundaries in source evidence."""
    return "".join(text for _, text in source_text_parts(node))


def source_text_parts(node):
    """Retain physical text-slot identities alongside the shared source projection."""
    # Ordinary inline markup preserves words. Blocks, controls and neighboring
    # labelled fields delimit values; comments do not contribute text.
    blocks = set(
        (
            "address article aside blockquote br caption dd details dialog div dl dt fieldset "
            "figcaption figure footer form h1 h2 h3 h4 h5 h6 header hr li main nav ol p pre "
            "section summary table tbody td text tfoot th thead tr ul"
        ).split()
    )

    def labelled(node):
        return (
            node is not None
            and node.tag == "span"
            and any(
                child.tag in {"strong", "label"} and child.text_content().strip().endswith(":")
                for child in node
            )
        )

    def visible(node):
        if not isinstance(node.tag, str) or node.tag in {"script", "style"}:
            return
        previous = node.getprevious()
        before = (
            node.tag in blocks
            or node.tag == "button"
            or (labelled(node) and labelled(previous) and not (previous.tail or ""))
        )
        after = (
            node.tag in blocks
            or node.tag == "button"
            or (labelled(node) and labelled(node.getnext()) and not (node.tail or ""))
        )
        if before:
            yield None, " "
        yield (node, "text"), node.text or ""
        for child in node:
            yield from visible(child)
            yield (child, "tail"), child.tail or ""
        if after:
            yield None, " "

    yield from visible(node)


def source_encoding(raw, encoding=None):
    """Use declared charsets, valid UTF-8, then the HTML parser's legacy fallback."""
    if encoding is not None or not raw.strip():
        return encoding or "utf-8"
    from lxml import html

    tree = html.fromstring(raw, parser=html.HTMLParser())
    detected = tree.getroottree().docinfo.encoding
    declared = any(
        node.get("charset", "").strip()
        or (node.get("http-equiv", "").casefold() == "content-type"
            and re.search(r"\bcharset\s*=", node.get("content", ""), re.I))
        for node in tree.xpath("//meta")
    )
    if declared or raw.startswith((b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff")):
        return detected
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        return detected
    return "utf-8"


class LiveSourceAccessError(ValueError):
    """The checker could not observe the page; task validity remains unresolved."""

    def __init__(self, case_id, attempts):
        self.case_id = case_id
        self.source_attempts = attempts
        self.validity = "unresolved"
        super().__init__(f"Live source unavailable: {case_id}; {attempts[-1]}")


def prepare(home: Path, source: Path, *, distribution=None, definition=None, benchmark="records",
            live_recheck=False):
    """Materialize both field-list and typed-JSON tasks through one source boundary."""
    from harness.web_extract.dataset import benchmark_config, case_input_relative
    from harness.web_extract.pipeline import digest, read_json, require_external_output, save_json

    require_external_output(home)
    definition = read_json(source) if definition is None else definition
    config = benchmark_config(name=benchmark)
    typed = config["benchmark"].reference_format == "json"
    version = "2" if typed else "1"
    if definition.get("schema") != "source-qualified-extraction-cohort/" + version:
        raise ValueError("A source-qualified cohort definition is required")
    mode = definition.get("input_mode")
    if mode not in {"live", "snapshot"}:
        raise ValueError("Declare live URLs or immutable hosted inputs")
    if live_recheck and (mode != "live" or not typed):
        raise ValueError("Live recheck requires typed live URL inputs")
    live_policy = definition.get("live_reference_policy")
    if live_policy is not None:
        if (
            mode != "live"
            or set(live_policy) != {"maximum_observation_age_seconds"}
            or type(live_policy["maximum_observation_age_seconds"]) is not int
            or not 0 < live_policy["maximum_observation_age_seconds"] <= 86400
        ):
            raise ValueError("Declare a bounded independent live reference observation window")
    cases = definition["cases"]
    if not cases or len({case["id"] for case in cases}) != len(cases):
        raise ValueError("The cohort must contain distinct cases")
    if not definition.get("source_versions") or not definition.get("selection"):
        raise ValueError("Source versions and sampling rules must be frozen")
    if "extraction_instructions" in definition and (
        not isinstance(definition["extraction_instructions"], str)
        or not definition["extraction_instructions"].strip()
    ):
        raise ValueError("Extraction instructions must be a nonempty string")
    target = home / "dataset"
    if target.exists():
        raise ValueError("Prepare a new cohort directory")
    home.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".records-", dir=home) as temporary:
        stage = Path(temporary)
        root = stage / "dataset"
        (root / "html").mkdir(parents=True)
        truth, schemas, provenance = {}, {}, {}
        for case in cases:
            cid = case["id"]
            if not re.fullmatch(r"[A-Za-z0-9_-]+", cid):
                raise ValueError("Unsafe case identity")
            media_type = case.get("source_media_type", "text/html")
            if live_recheck:
                raw = json_dumps({key: case[key] for key in ("url", "query", "schema")},
                                 sort_keys=True, ensure_ascii=False).encode("utf-8")
            else:
                raw = _source_bytes(source.parent, case["input"])
                if digest(raw) != case["input_sha256"]:
                    kind = "HTML" if media_type == "text/html" else "document"
                    raise ValueError("Source " + kind + " differs from qualification")
            if media_type != "text/html" and mode != "live":
                raise ValueError("Native document inputs currently require original live URLs")
            references = case["values"]
            schema = case["schema"]
            if not references or set(references) != set(schema.get("properties", {})):
                raise ValueError("Scored fields and requested fields differ")
            if not typed and any(
                not isinstance(values, list) or any(not isinstance(v, str) for v in values)
                for values in references.values()
            ):
                raise ValueError("References must be explicit string lists")
            if typed:
                from harness.web_extract.query_contract import Validator, scoring_schema

                Validator.check_schema(schema)
                Validator(scoring_schema(schema)).validate(references)
            else:
                validate_value_counts(case)
            receipt = case.get("qualification")
            if (
                not receipt
                or receipt.get("input_sha256") != case["input_sha256"]
                or receipt.get("reference_sha256")
                != digest(json_dumps(references, sort_keys=True, ensure_ascii=False).encode())
            ):
                raise ValueError("Every input needs its source qualification receipt")
            if live_policy is not None:
                from datetime import datetime

                observed = datetime.fromisoformat(
                    receipt.get("observed_at", "").replace("Z", "+00:00")
                )
                if observed.tzinfo is None or receipt.get("source_url") != case["url"]:
                    raise ValueError("Live observation must identify its time and original URL")
            from lexbench_webfetch.paths import validate_http_url

            validate_http_url(case["url"])
            from lxml import html

            encoding = receipt.get("encoding")
            if encoding is not None and (not isinstance(encoding, str) or not encoding.strip()):
                raise ValueError("Captured HTTP encoding must be a nonempty charset name")
            base = case["url"]
            input_case = case
            if live_recheck:
                receipt = {
                    **receipt, "input_sha256": digest(raw), "verification": "current_required"
                }
                input_case = {**case, "request_input": True}
            elif media_type == "text/html":
                encoding = source_encoding(raw, encoding)
                base = document_base_url(
                    html.fromstring(raw, parser=html.HTMLParser(encoding=encoding)),
                    case.get("final_url", case["url"]),
                )
            receipt = {**receipt, "encoding": encoding}
            relative = case_input_relative(cid, input_case)
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
            truth[cid] = {
                "url": case["url"],
                "domain": case["domain"],
                "site": case["site"],
                "values": references,
                "schema_id": cid,
                "value_kinds": case.get("value_kinds", {}),
                "source_value_counts": case.get("source_value_counts", {}),
                **({"source_media_type": media_type, "input_path": relative}
                   if media_type != "text/html" else {}),
                **({"request_input": True} if live_recheck else {}),
                **({"document_base_url": base} if base != case["url"] else {}),
                **({"query": case["query"]} if case.get("query") else {}),
                **({"task": case["task"]} if "task" in case else {}),
                **({"asset_scope": case["asset_scope"]} if "asset_scope" in case else {}),
            }
            schemas[cid] = schema
            provenance[cid] = {
                "qualification": receipt,
                "original_reference": case.get("original_reference", references),
                "unscored_fields": case.get("unscored_fields", {}),
            }
            for prefix, resources in (("assets", case.get("assets", [])),
                                      ("references", case.get("reference_files", []))):
                scope = case.get("asset_scope", cid) if prefix == "assets" else cid
                if not isinstance(scope, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", scope):
                    raise ValueError("Invalid source resource scope")
                for asset in resources:
                    name = Path(asset["path"])
                    if (name.is_absolute() or ".." in name.parts
                            or name.parts[:2] != (prefix, scope)):
                        raise ValueError("Source resources must belong to their declared scope")
                    blob = _source_bytes(source.parent, asset["input"])
                    if digest(blob) != asset["sha256"]:
                        raise ValueError("Source resource differs from qualification")
                    path = root / name
                    if path.exists() and path.read_bytes() != blob:
                        raise ValueError("Conflicting shared source resource")
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(blob)
        save_json(root / "dataset/ground-truth.json", truth)
        save_json(root / "schemas.json", schemas)
        save_json(root / "provenance.json", provenance)
        (root / "evaluate.py").write_bytes(config["adapter"].exported_evaluator())
        (root / "LICENSE").write_text(definition["source_license"], encoding="utf-8")
        save_json(root / "source-versions.json", definition["source_versions"])
        files = {
            path.relative_to(root).as_posix(): {
                "sha256": digest(path.read_bytes()),
                "bytes": path.stat().st_size,
            }
            for path in sorted(root.rglob("*"))
            if path.is_file()
        }
        commit = digest(json_dumps(definition["source_versions"], sort_keys=True).encode())
        manifest = {
            "benchmark": benchmark,
            "input_mode": mode,
            "commit": commit,
            "cases": len(cases),
            "selection": definition["selection"],
            "files": files,
            **({"task_unit": definition["task_unit"]} if "task_unit" in definition else {}),
            **({"live_reference_policy": live_policy}
               if live_policy is not None and not live_recheck else {}),
        }
        execution = {
            case["id"]: case["task"]["snapshot_execution"] for case in cases
            if case.get("task", {}).get("snapshot_execution") is not None
        }
        if execution:
            if mode != "snapshot":
                raise ValueError("Snapshot execution requires snapshot input mode")
            manifest["snapshot_execution"] = execution
        profile = {
            **({"source_distribution": distribution} if distribution is not None else {}),
            "name": definition["name"],
            "source_license": definition["source_license"],
            "dataset": {
                "id": definition["id"],
                "repository": definition["repository"],
                "commit": commit,
                "cases": len(cases),
                "files": {name: entry["sha256"] for name, entry in files.items()},
                "inventory_sha256": digest(
                    json_dumps(files, sort_keys=True, separators=(",", ":")).encode()
                ),
            },
            "scoring": definition.get("scoring", {
                "primary": "value_micro",
                "text_matching": "whitespace",
                "official_reproduction": False,
            }),
            "source_versions": definition["source_versions"],
            **(
                {"extraction_instructions": definition["extraction_instructions"]}
                if "extraction_instructions" in definition
                else {}
            ),
            **(
                {"snapshot_distribution": definition["snapshot_distribution"]}
                if definition.get("snapshot_distribution")
                else {}
            ),
        }
        save_json(root / "manifest.json", manifest)
        profile_path = home / "profile.json"
        if profile_path.exists():
            if profile_path.is_symlink() or read_json(profile_path) != profile:
                raise ValueError("Existing profile belongs to a different cohort")
        else:
            save_json(profile_path, profile, exclusive=True)
        root.rename(target)
    from harness.web_extract.pipeline import validate_dataset

    return validate_dataset(home)


def _source_bytes(base, name):
    """Definitions may refer to external approved inputs, never symlink substitutions."""
    from harness.web_extract.pipeline import unsafe_parents

    path = Path(name)
    path = path if path.is_absolute() else base / path
    if path.is_symlink() or unsafe_parents(path) or not path.is_file():
        raise ValueError("Missing or unsafe source input")
    return path.read_bytes()


def task_schema(home, case):
    from harness.web_extract.pipeline import read_json

    return read_json(home / "dataset/schemas.json")[case["schema_id"]]


def probe_cases(truth):
    from harness.web_extract.swde import probe_cases as select

    return select(truth)


def reference_policy(home=None):
    return {"text_matching": "whitespace", "unavailable_reference_groups": []}


def document_base_url(tree, source_url):
    """Match the document's first base href, including relative base URLs."""
    bases = tree.xpath("(//base[@href])[1]/@href")
    try:
        return urljoin(source_url, bases[0]) if bases else source_url
    except ValueError:
        return source_url


def validate_value_counts(reference):
    """Optional source multiplicities cannot hide or weaken a scored reference."""
    from collections import Counter

    overrides = reference.get("source_value_counts", {})
    if not isinstance(overrides, dict) or set(overrides) - set(reference["values"]):
        raise ValueError("Invalid source value counts")
    for field, counts in overrides.items():
        expected = Counter(reference["values"][field])
        if (
            not isinstance(counts, dict)
            or set(counts) != set(expected)
            or any(
                type(count) is not int or count < expected[value] for value, count in counts.items()
            )
        ):
            raise ValueError(
                "Source value counts must cover every reference with positive integers"
            )


def scoring_sources():
    from harness.web_extract import swde

    return (Path(swde.__file__),)


def exported_evaluator():
    """Keep a standalone implementation with this adapter's declared default."""
    return (
        scoring_sources()[0].read_bytes()
        + b"\n\n_record_score = score\ndef score(truth, predictions, **options):\n"
        b'    options.setdefault("text_matching", "whitespace")\n'
        b"    return _record_score(truth, predictions, **options)\n"
    )


def score(truth, predictions, **options):
    from harness.web_extract.swde import score as score_fields

    options.setdefault("text_matching", "whitespace")
    return score_fields(truth, predictions, **options)


def qualify_live(home, case_ids, *, timeout=30, source_check=None, captured_source_check=None,
                 source_responses=None, source_groups=None):
    """Check declared original values on the current source, independently of answers."""
    import time
    from collections import defaultdict
    from concurrent.futures import ThreadPoolExecutor
    from email.message import Message
    from http.client import IncompleteRead
    from urllib.parse import urlsplit

    from harness.http_client import request
    from harness.web_extract.pipeline import digest, read_json

    truth = read_json(home / "dataset/dataset/ground-truth.json")
    policy = read_json(home / "dataset/manifest.json").get("live_reference_policy")
    check = reference_support if source_check is None else source_check
    captured_check = check if captured_source_check is None else captured_source_check
    source_responses = {} if source_responses is None else source_responses
    if not isinstance(source_responses, dict) or set(source_responses) - set(case_ids):
        raise ValueError("Preacquired source responses must name selected cases")
    source_groups = ({cid: cid for cid in case_ids}
                     if source_groups is None else source_groups)
    if (not isinstance(source_groups, dict) or set(source_groups) != set(case_ids)
            or any(not isinstance(group, str) or not group for group in source_groups.values())):
        raise ValueError("Source groups must name every selected case")

    def value_count(value):
        if isinstance(value, dict):
            return sum(value_count(child) for child in value.values())
        if isinstance(value, list):
            return sum(map(value_count, value))
        return 1

    def unavailable(cid, attempts):
        if policy is None:
            raise LiveSourceAccessError(cid, attempts)
        from datetime import datetime

        reference = truth[cid]
        receipt = read_json(home / "dataset/provenance.json")[cid]["qualification"]
        observed = datetime.fromisoformat(receipt["observed_at"].replace("Z", "+00:00"))
        age = (datetime.now(UTC) - observed).total_seconds()
        from harness.web_extract.dataset import case_input_relative

        raw = (home / "dataset" / case_input_relative(cid, reference)).read_bytes()
        if (
            not 0 <= age <= policy["maximum_observation_age_seconds"]
            or receipt["source_url"] != reference["url"]
            or digest(raw) != receipt["input_sha256"]
            or access_interstitial(raw)
            or captured_check(
                reference,
                raw,
                encoding=receipt.get("encoding"),
                document_base=reference.get("document_base_url"),
            )
        ):
            raise LiveSourceAccessError(cid, attempts)
        return {
            "case_id": cid,
            "url": reference["url"],
            "source_state": "access_unavailable",
            "http_status": next(
                (a["http_status"] for a in reversed(attempts) if "http_status" in a), None
            ),
            "verification_mode": "independent_captured_reference",
            "reference_observed_at": receipt["observed_at"],
            "encoding": receipt.get("encoding"),
            "observed_html_sha256": digest(raw),
            "reference_sha256": digest(json_dumps(reference["values"], sort_keys=True).encode()),
            "reference_values_verified": value_count(reference["values"]),
            "source_attempts": attempts,
        }

    def acquire(url):
        attempts = []
        response = None
        for index in range(3):
            try:
                response = request(
                    url,
                    timeout=timeout,
                    max_bytes=8_000_000,
                    headers={"User-Agent": "Mozilla/5.0 (compatible; benchmark-source-check/1.0)"},
                )
            except (OSError, IncompleteRead) as error:
                attempts.append({"error": type(error).__name__})
                if index == 2:
                    return None, attempts
                delay = 2 ** (index + 1)
            else:
                attempts.append({"http_status": response.status})
                if response.status not in {408, 429, 500, 502, 503, 504} or index == 2:
                    break
                retry_after = getattr(response, "headers", {}).get("retry-after", "")
                delay = min(30, int(retry_after)) if retry_after.isdigit() else 2 ** (index + 1)
            time.sleep(delay)
        return response, attempts

    def one(cid, acquired=None):
        reference = truth[cid]
        if cid in source_responses:
            response = source_responses[cid]
            if response is None:
                return unavailable(cid, [{"source_observation_unavailable": True}])
            attempts = [{"http_status": response.status,
                         "route": "browser_navigation_response"}]
        else:
            response, attempts = acquire(reference["url"]) if acquired is None else acquired
            attempts = list(attempts)
            if response is None:
                return unavailable(cid, attempts)
        if response.status != 200:
            return unavailable(cid, attempts)
        native = reference.get("source_media_type", "text/html") != "text/html"
        content_type = Message()
        content_type["content-type"] = getattr(response, "headers", {}).get("content-type", "")
        html_response = content_type.get_content_type() in {"text/html", "application/xhtml+xml"}
        if (not native or html_response) and access_interstitial(response.body):
            attempts[-1]["access_interstitial"] = True
            return unavailable(cid, attempts)
        from lxml import html
        from lxml.etree import ParserError

        try:
            encoding = content_type.get_content_charset()
            if not native:
                encoding = source_encoding(response.body, encoding)
                html.fromstring(response.body, parser=html.HTMLParser(encoding=encoding))
        except (ParserError, LookupError) as error:
            attempts[-1]["error"] = type(error).__name__
            return unavailable(cid, attempts)
        try:
            missing = check(
                reference,
                response.body,
                source_url=response.url,
                encoding=encoding,
            )
        except LiveSourceAccessError as error:
            attempts.extend(error.source_attempts)
            return unavailable(cid, attempts)
        if missing:
            raise ValueError("Live reference no longer supported: " + cid + "; " + str(missing[:3]))
        return {
            "case_id": cid,
            "url": reference["url"],
            "http_status": response.status,
            "encoding": encoding,
            "observed_html_sha256": digest(response.body),
            "reference_sha256": digest(json_dumps(reference["values"], sort_keys=True).encode()),
            "reference_values_verified": value_count(reference["values"]),
            "source_attempts": attempts,
        }

    # One current response validates every case explicitly authored from that source page.
    sources = {}
    for cid in case_ids:
        url = truth[cid]["url"]
        source = sources.setdefault(source_groups[cid], {"url": url, "case_ids": []})
        if source["url"] != url:
            raise ValueError("A source group must use one URL")
        source["case_ids"].append(cid)
    # Keep distinct pages serial within an origin so validation itself does not trigger limits.
    origins = defaultdict(list)
    for source in sources.values():
        origins[urlsplit(source["url"]).netloc].append(source)

    def origin_cases(sources):
        rows = []
        for index, source in enumerate(sources):
            url, ids = source["url"], source["case_ids"]
            pending = [cid for cid in ids if cid not in source_responses]
            if index and pending:
                time.sleep(1)
            acquired = acquire(url) if pending else None
            for cid in ids:
                rows.append(one(cid, acquired if cid in pending else None))
        return rows

    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = [row for group in pool.map(origin_cases, origins.values()) for row in group]
    return sorted(rows, key=lambda row: row["case_id"])


def access_interstitial(raw):
    """Classify source-observation markup, never task acceptance.

    A gate leaves current source validity unresolved; it does not prove stale
    references or authorize dropping a task. Native answers use the independent
    scorer regardless of this source diagnostic.
    """
    from lxml import html
    from lxml.etree import ParserError

    try:
        tree = html.fromstring(
            raw, parser=html.HTMLParser(encoding=source_encoding(raw))
            if isinstance(raw, bytes) else None,
        )
    except (ParserError, ValueError):
        return False
    title = " ".join(tree.xpath("//title/text()")).strip().lower()
    challenge_title = title in {
        "just a moment...",
        "attention required! | cloudflare",
        "verify you are human",
        "access denied",
    }
    markers = tree.xpath(
        "//*[@id='challenge-form' or @id='cf-challenge-running'] | "
        "//script[contains(@src, '/cdn-cgi/challenge-platform/')]"
    )
    login = title in {"sign in", "log in", "login", "authentication required"} and tree.xpath(
        "//form//input[@type='password']"
    )
    anubis_version = tree.xpath("//script[@id='anubis_version']")
    anubis = anubis_version and (
        tree.xpath("//script[contains(@src, '/anubis/static/js/')]")
        or all(
            tree.xpath(f"//script[@id='{runtime_id}' and @type='application/json']")
            for runtime_id in (
                "anubis_challenge",
                "anubis_base_prefix",
                "anubis_public_url",
            )
        )
    )
    slider = tree.xpath(
        "//*[@id='capture-container'][.//*[@id='tips_title'] and .//*[@id='tips_message']]"
        "//*[@id='captcha-element']//*[starts-with(@id, 'aliyunCaptcha-')]"
    )
    request_block = (
        tree.xpath("//script[not(@src) and contains(., 'window.EO_REQ_ID')]")
        and tree.xpath("//form//input[@type='hidden' and @name='reqid']")
        and tree.xpath("//*[@id='requestId']")
        and "您的访问被阻止了" in source_text(tree)
    )
    cerberus = tree.xpath(
        "//script[@id='challenge-script' and @x-challenge "
        "and contains(@src, '/.cerberus/')]"
    )
    wechat = tree.xpath("//a[@id='js_verify']") and tree.xpath(
        "//script[not(@src) and contains(., 'PAGE_MID') "
        "and contains(., 'mmbizwap:secitptpage/verify.html')]"
    )
    return bool(
        (challenge_title and markers) or login or anubis or slider or request_block
        or cerberus or wechat
    )


def reference_support(reference, raw, *, source_url=None, encoding=None, document_base=None):
    """Ground complete values, not numeric substrings of years or a page shell.

    Repeated source values must have enough occurrences. URL evidence comes from
    native attributes, not incidental URL strings in scripts or page text.
    """
    from collections import Counter

    from lxml import html

    from harness.web_extract.swde import canonical_text, record_value_key

    validate_value_counts(reference)
    media_type = reference.get("source_media_type", "text/html")
    if media_type != "text/html":
        from harness.document_text import document_view

        raw, _ = document_view(raw, media_type, encoding=encoding or "utf-8")
        encoding = "utf-8"

    def text_key(value):
        return canonical_text(value)

    from lxml.etree import ParserError

    try:
        tree = html.fromstring(raw, parser=html.HTMLParser(encoding=source_encoding(raw, encoding)))
    except ParserError:
        return [
            {"field": field, "reason": "empty or invalid webpage"} for field in reference["values"]
        ]
    for node in tree.xpath("//script|//style"):
        node.drop_tree()
    text = text_key(source_text(tree))
    base = (
        document_base
        if document_base is not None
        else document_base_url(tree, source_url or reference["url"])
    )
    links = []
    for value in tree.xpath("//@href|//@src|//@data-src|//@poster"):
        try:
            links.append(urljoin(base, value))
        except ValueError:
            continue
    url_context = {
        **reference,
        "document_base_url": reference.get("document_base_url", reference["url"]),
    }
    missing = []
    for field, values in reference["values"].items():
        counts = reference.get("source_value_counts", {}).get(field) or dict(Counter(values))
        if reference.get("value_kinds", {}).get(field) == "url":
            actual = Counter(record_value_key(url_context, field, u, "whitespace") for u in links)
            required = Counter()
            for value, count in counts.items():
                required[record_value_key(url_context, field, value, "whitespace")] += count
            for key, count in required.items():
                if actual[key] < count:
                    missing.append({"field": field, "value": key})
        else:
            required = Counter()
            for value, count in counts.items():
                required[text_key(value)] += count
            for key, count in required.items():
                pattern = r"(?<!\w)" + re.escape(key) + r"(?!\w)"
                if re.fullmatch(r"[+-]?\d+(?:[.,]\d+)*", key):
                    pattern = r"(?<![\w.,+\-])" + re.escape(key) + r"(?!\w|[.,+\-]\d)"
                observed = len(re.findall(pattern, text))
                if not key or observed < count:
                    missing.append({"field": field, "value": key})
    return missing
