"""Revision-bound upstream fixtures and their recorded preflight protocol."""

from datetime import datetime
from pathlib import Path

from harness.record_io import read_json


def pinned_contract(profile):
    for name in ("browserarena-v5.json", "browserarena-v5-no-proxy.json"):
        contract = read_json(Path(__file__).with_name(name))
        if profile.get("revision") == contract["revision"]:
            return contract
    raise ValueError("Unsupported BrowserArena revision; register its verified protocol first")


def validate_preflight(record, active, excluded):
    try:
        checked = datetime.fromisoformat(record["checked_at"].replace("Z", "+00:00"))
        observations = record["observations"]
        if checked.tzinfo is None or not isinstance(observations, list):
            raise ValueError
        if len(observations) != len(active) or {r["type"] for r in observations} != set(active):
            raise ValueError
        if set(record["excluded_types"]) != set(excluded):
            raise ValueError
        for row in observations:
            status = row["httpStatus"]
            if type(status) is not int:
                raise ValueError
            if row["type"] == "perimeterx":
                if not (status == 200 or (300 <= status < 400 and row.get("blocked") is True)):
                    raise ValueError
            elif not 200 <= status < 300:
                raise ValueError
        if "turnstile" in active and record.get("turnstile_invalid_token") != {
            "httpStatus": 200,
            "success": False,
            "testSecret": False,
        }:
            raise ValueError
        if "geetest" in active and record.get("geetest_online") is not True:
            raise ValueError
        if "hcaptcha" in active:
            result = record.get("hcaptcha_test_token") or {}
            if result.get("success") is not False or "not-using-dummy-secret" not in result.get(
                "errorCodes", []
            ):
                raise ValueError
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        raise ValueError(
            "Preflight is incomplete or disagrees with the active fixture contract"
        ) from error


def validate_protocol(profile, config, preflight):
    sources = config.get("sources")
    if not isinstance(sources, dict) or not sources:
        raise ValueError("Source inventory is required")
    if profile.get("synthetic"):
        # This explicit offline contract is never eligible for measured export.
        from hashlib import sha256

        expected = [
            {
                "type": "turnstile",
                "url": "https://example.com/server",
                "signal": "server_acceptance",
            },
            {
                "type": "perimeterx",
                "url": "https://example.com/page",
                "signal": "page_reached",
                "appId": "synthetic-app",
            },
        ]
        source = b"Synthetic example; no browser or provider was called.\n"
        if sources != {"fixture.txt": sha256(source).hexdigest()}:
            raise ValueError("Source inventory differs from the synthetic contract")
        if preflight != {"synthetic": True}:
            raise ValueError("Preflight differs from the synthetic contract")
        if config.get("fixtures") != expected:
            raise ValueError("Fixture inventory differs from the synthetic contract")
        return
    contract = pinned_contract(profile)
    if sources != contract["sources"]:
        raise ValueError("Source inventory differs from the pinned adapter")
    if config.get("fixtures") != contract["fixtures"]:
        raise ValueError("Fixture inventory or acceptance settings differ from the pinned adapter")
    if any(config.get(key) != value for key, value in contract["settings"].items()):
        raise ValueError("Collection settings differ from the pinned adapter")
    active = {f["type"] for f in contract["fixtures"]} - set(profile.get("excluded_types", {}))
    validate_preflight(preflight, active, profile.get("excluded_types", {}))
