"""A pinned BrowserArena adapter; acquisition never changes its upstream protocol."""

from __future__ import annotations

import json
import math
import os
import re
import signal
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from harness.captcha.contract import pinned_contract, validate_protocol
from harness.env_file import parse_env_file
from harness.record_io import file_sha256, read_json, write_json
from harness.safety import reject_evidence_symlinks

SCHEMA = "webstone-captcha/1"
SUCCESS = {
    "server_acceptance": "verified",
    "page_check": "page_passed",
    "page_reached": "page_passed",
}
STATUSES = {*SUCCESS.values(), "timeout", "rejected", "error", "interrupted"}


def accepted_receipt(fixture, row):
    """Check evidence behind a claimed upstream success without calling a browser."""
    kind = fixture["type"]
    verdict, state = row.get("verification") or {}, row.get("final") or {}
    backend = verdict.get("httpStatus") == 200 and verdict.get("success") is True
    if kind == "turnstile":
        return (
            backend
            and verdict.get("testSecret") is False
            and verdict.get("hostname") == "zerocaptcha.io"
            and verdict.get("widget") == "managed"
        )
    if kind in {"recaptcha", "hcaptcha"}:
        receipt = row.get("external_receipt") or {}
        posted = (
            receipt.get("method") == "POST"
            and receipt.get("httpStatus") == 200
            and receipt.get("url") == fixture["url"]
        )
        if kind == "recaptcha":
            return posted and state.get("accepted") is True and state.get("formPresent") is False
        result = state.get("siteverify") or {}
        return (
            posted
            and result.get("success") is True
            and result.get("hostname") == fixture["hostname"]
        )
    if kind == "recaptcha-v3":
        return (
            backend
            and verdict.get("hostname") == fixture["hostname"]
            and verdict.get("action") == fixture["action"]
            and finite(verdict.get("score"))
            and verdict["score"] >= fixture["minScore"]
        )
    if kind == "geetest":
        init = row.get("geetest_init") or {}
        return backend and init.get("online") is True and init.get("gt") == fixture["gt"]
    if kind == "text":
        return state.get("passed") is True and state.get("failed") is False
    if kind == "perimeterx":
        url, target = urlsplit(state.get("url", "")), urlsplit(fixture["url"])
        return (
            state.get("challenge") is False
            and state.get("searchReady") is True
            and state.get("appId") == fixture["appId"]
            and url.scheme == target.scheme
            and url.netloc == target.netloc
            and url.path == target.path
            and parse_qs(url.query).get("q") == parse_qs(target.query).get("q")
        )
    raise ValueError("Unknown BrowserArena v5 fixture")


def load_profile(path):
    profile = read_json(path)
    if profile.get("schema") != SCHEMA or profile.get("adapter") != "browserarena-v5":
        raise ValueError("Expected a browserarena-v5 CAPTCHA profile")
    if not re.fullmatch(r"[a-f0-9]{40}", profile.get("revision", "")):
        raise ValueError("Pin the full upstream revision")
    providers = profile.get("providers")
    if not isinstance(providers, list) or not providers or len(set(providers)) != len(providers):
        raise ValueError("Declare distinct providers")
    if any(not re.fullmatch(r"[a-z][a-z0-9-]*", p) for p in providers):
        raise ValueError("Invalid provider identifier")
    for key, high in (("rounds", 20), ("concurrency", 3)):
        value = profile.get(key)
        if type(value) is not int or not 1 <= value <= high:
            raise ValueError(f"Invalid {key}")
    excluded = profile.get("excluded_types", {})
    if not isinstance(excluded, dict) or any(
        not k or not isinstance(v, str) or not v.strip() for k, v in excluded.items()
    ):
        raise ValueError("Every excluded fixture needs an independent source reason")
    if not isinstance(profile.get("methods"), dict) or set(profile["methods"]) != set(providers):
        raise ValueError("Declare every method's tested configuration")
    for method in profile["methods"].values():
        if any(
            not isinstance(method.get(k), str) or not method[k].strip()
            for k in ("name", "configuration", "cost_note")
        ):
            raise ValueError("Method needs name, configuration and cost disclosure")
    return profile


def run(profile_path, checkout, output, *, preflight=False):
    profile = load_profile(profile_path)
    pinned_contract(profile)
    checkout, output = Path(checkout).resolve(), Path(output).resolve()
    if output.exists():
        raise ValueError("Use a new run directory; never overwrite physical calls")
    revision = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=checkout, text=True
    ).strip()
    dirty = subprocess.check_output(
        ["git", "status", "--porcelain", "--untracked-files=no"], cwd=checkout, text=True
    )
    if revision != profile["revision"] or dirty:
        raise ValueError("Upstream checkout differs from the pinned clean revision")
    output.mkdir(parents=True)
    write_json(output / "profile.json", profile)
    # Evaluation credentials come from Webstone's own .env. Never source shell text.
    from harness.distribution import repository_root

    env = {
        k: v
        for k, v in os.environ.items()
        if not re.search(r"KEY|TOKEN|SECRET|PASSWORD|PROJECT_ID", k)
    }
    credentials = parse_env_file(repository_root() / ".env")
    env.update(credentials)
    # Disable upstream dotenv discovery; inherited configuration cannot select another account.
    env["DOTENV_CONFIG_PATH"] = os.devnull
    args = [
        "node",
        "dist/cli.js",
        "--benchmark=captcha",
        "--provider=" + ",".join(profile["providers"]),
        "--runs=" + str(profile["rounds"]),
        "--concurrency=" + str(profile["concurrency"]),
        "--out=" + str(output / "native"),
    ]
    if profile.get("excluded_types"):
        args.append("--exclude-type=" + ",".join(profile["excluded_types"]))
    if preflight:
        args.append("--preflight")
    subprocess.run(["npm", "run", "build"], cwd=checkout, env=env, check=True, timeout=180)
    # Upstream owns session admission, cooldown, cancellation and draining. A hard deadline
    # first requests its cooperative shutdown, retaining its journal and cleanup records.
    process = subprocess.Popen(args, cwd=checkout, env=env, start_new_session=True)
    budget = profile["rounds"] * len(profile["providers"]) * 7 * 300 + 180
    try:
        code = process.wait(timeout=budget)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=360)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        raise RuntimeError(
            "Collection interrupted; reconcile owned sessions before another run"
        ) from None
    if code:
        raise RuntimeError(
            f"Upstream collection exited {code}; retained evidence must be inspected"
        )


def finite(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def score(run_dir):
    root = Path(run_dir)
    reject_evidence_symlinks(root)
    profile = load_profile(root / "profile.json")
    native = root / "native"
    config = read_json(native / "configuration.json")
    summary = read_json(native / "summary.json")
    preflight = read_json(native / "preflight.json")
    if preflight.get("skipped") or config.get("preflight_skipped"):
        raise ValueError("Skipped fixture validation cannot enter a measured release")
    if config.get("browserarena_sha") != profile["revision"] or config.get("version") != 5:
        raise ValueError("Upstream revision/protocol drift")
    for key in ("providers", "rounds", "concurrency"):
        if config.get(key) != profile[key]:
            raise ValueError(f"Collection disagrees with frozen {key}")
    if set(config.get("excluded_types", [])) != set(profile.get("excluded_types", {})):
        raise ValueError("Exclusions changed after collection")
    for name, digest in config["sources"].items():
        if Path(name).name != name or file_sha256(native / "source" / name) != digest:
            raise ValueError("Acquisition source hash mismatch")
    validate_protocol(profile, config, preflight)
    if summary.get("halted") or summary.get("interrupted"):
        raise ValueError("Interrupted or halted campaign")
    fixtures = config["fixtures"]
    types = {f["type"]: f for f in fixtures}
    if len(types) != len(fixtures) or not set(profile.get("excluded_types", {})) <= types.keys():
        raise ValueError("Invalid fixture inventory")
    active = {k: v for k, v in types.items() if k not in profile.get("excluded_types", {})}
    if not active:
        raise ValueError("Empty evaluated scope")
    plan = read_json(native / "plan.json")
    expected = {
        (p, t, r)
        for p in profile["providers"]
        for t in active
        for r in range(1, profile["rounds"] + 1)
    }
    entries = [x for x in plan if x["type"] in active]
    keys = [(x["provider"], x["type"], x["round"]) for x in entries]
    if len(entries) != len(expected) or len(set(keys)) != len(entries):
        raise ValueError("Plan contains repeated or missing active entries")
    planned = dict(zip(keys, (x["id"] for x in entries), strict=True))
    if set(planned) != expected or len(set(planned.values())) != len(expected):
        raise ValueError("Plan differs from the declared matrix")
    raw = [
        json.loads(line)
        for line in (native / "attempts.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    seen, rows = set(), []
    for row in raw:
        key = (row["provider"], row["type"], row["round"])
        if key not in expected or key in seen or row["id"] != planned[key]:
            raise ValueError("Duplicate, missing or unplanned attempt")
        seen.add(key)
        signal_name = active[row["type"]]["signal"]
        if signal_name not in SUCCESS or row["status"] not in STATUSES:
            raise ValueError("Unknown success signal or result status")
        if row["status"] in SUCCESS.values() and row["status"] != SUCCESS[signal_name]:
            raise ValueError(
                "Page access, local answer checks and server acceptance cannot be interchanged"
            )
        cleanup = row.get("cleanup", {})
        if (
            row.get("halt_campaign")
            or row.get("ownership_unknown")
            or row.get("fixture_drift")
            or (row.get("session_id") and cleanup.get("released") is not True)
            or cleanup.get("disconnect_error")
        ):
            raise ValueError("Unreconciled session or invalid fixture")
        if not finite(row.get("total_ms")):
            raise ValueError("Every physical call needs all-call elapsed time")
        success = row["status"] == SUCCESS[signal_name]
        if success and not accepted_receipt(active[row["type"]], row):
            raise ValueError("Claimed success lacks independent acceptance evidence")
        timer = {"verified": "accepted_ms", "page_passed": "passed_ms"}.get(row["status"])
        if success and not finite(row.get(timer)):
            raise ValueError("Successful outcome lacks its completion clock")
        # Only PerimeterX has challenge-observation instrumentation in upstream v5.
        # No emitted positive event is not proof that no challenge ever appeared.
        challenge = "seen" if row.get("challenge_seen") is True else "unknown"
        rows.append(
            {
                "id": row["id"],
                "provider": row["provider"],
                "type": row["type"],
                "round": row["round"],
                "signal": signal_name,
                "status": row["status"],
                "stage": row["stage"],
                "success": success,
                "total_ms": row["total_ms"],
                "success_ms": row.get(timer) if timer else None,
                "challenge": challenge,
                "error": row.get("error") or None,
            }
        )
    if seen != expected:
        raise ValueError("Incomplete declared matrix; do not turn missing attempts into zero")
    bindings = {
        str(p.relative_to(root)): file_sha256(p)
        for p in [
            root / "profile.json",
            native / "configuration.json",
            native / "summary.json",
            native / "plan.json",
            native / "preflight.json",
            native / "attempts.jsonl",
        ]
    }
    return {
        "schema": SCHEMA,
        "profile": profile,
        "started_at": config["started_at"],
        "finished_at": summary["finished_at"],
        "fixtures": list(active.values()),
        "excluded_types": profile.get("excluded_types", {}),
        "rows": rows,
        "bindings": bindings,
        "source_hashes": config["sources"],
        "sdk_versions": config["sdk_versions"],
    }


def interval(passed, total):
    if not total:
        return None
    z = 1.959963984540054
    p, z2 = passed / total, z * z
    center = (p + z2 / (2 * total)) / (1 + z2 / total)
    radius = z * math.sqrt(p * (1 - p) / total + z2 / (4 * total * total)) / (1 + z2 / total)
    return [max(0, center - radius), min(1, center + radius)]


def write_scored(run_dir):
    """Persist the score stage separately from report assembly."""
    root = Path(run_dir)
    if (root / "scored.json").exists() or (root / "score-receipt.json").exists():
        raise ValueError("Use a new scored evidence view; never replace a saved score")
    model = score(root)
    write_json(root / "scored.json", model)
    write_json(
        root / "score-receipt.json",
        {
            "schema": SCHEMA,
            "scored_sha256": file_sha256(root / "scored.json"),
            "scorer_sha256": file_sha256(__file__),
            "scorer_sources": {
                name: file_sha256(Path(__file__).with_name(name))
                for name in (
                    "pipeline.py",
                    "contract.py",
                    "browserarena-v5.json",
                    "browserarena-v5-no-proxy.json",
                )
            },
        },
    )
    return model


def read_scored(run_dir):
    """Verify saved score and input bindings; presentation never rescores calls."""
    root = Path(run_dir)
    reject_evidence_symlinks(root)
    receipt = read_json(root / "score-receipt.json")
    if receipt.get("schema") != SCHEMA or receipt.get("scored_sha256") != file_sha256(
        root / "scored.json"
    ):
        raise ValueError("Saved score changed")
    model = read_json(root / "scored.json")
    for name, digest in model["source_hashes"].items():
        if Path(name).name != name or file_sha256(root / "native/source" / name) != digest:
            raise ValueError("Scored acquisition source changed")
    if model.get("schema") != SCHEMA:
        raise ValueError("Unsupported scored artifact")
    for relative, digest in model["bindings"].items():
        path = root / relative
        if not path.resolve().is_relative_to(root.resolve()) or file_sha256(path) != digest:
            raise ValueError("Scored input binding changed")
    validate_protocol(
        model["profile"],
        read_json(root / "native/configuration.json"),
        read_json(root / "native/preflight.json"),
    )
    if model["profile"] != load_profile(root / "profile.json"):
        raise ValueError("Scored profile changed")
    return model


def summarize(model):
    cells = []
    for provider in model["profile"]["providers"]:
        for fixture in model["fixtures"]:
            rows = [
                r
                for r in model["rows"]
                if r["provider"] == provider and r["type"] == fixture["type"]
            ]
            passed = sum(r["success"] for r in rows)
            times = sorted(r["total_ms"] / 1000 for r in rows)
            cells.append(
                {
                    "provider": provider,
                    "type": fixture["type"],
                    "signal": fixture["signal"],
                    "passed": passed,
                    "total": len(rows),
                    "rate": passed / len(rows),
                    "interval": interval(passed, len(rows)),
                    "errors": sum(r["status"] == "error" for r in rows),
                    "mean": sum(times) / len(times),
                    "p50": (times[(len(times) - 1) // 2] + times[len(times) // 2]) / 2,
                    "p95": times[math.ceil(0.95 * len(times)) - 1],
                }
            )
    return cells
