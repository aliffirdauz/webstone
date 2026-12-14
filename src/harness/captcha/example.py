"""Create synthetic acceptance, rejection and setup-failure evidence without accounts."""

import argparse
import json
from pathlib import Path

from harness.captcha.pipeline import SCHEMA, write_scored
from harness.record_io import file_sha256, write_json


def example(output):
    root = Path(output)
    root.mkdir(parents=True, exist_ok=False)
    native = root / "native"
    (native / "source").mkdir(parents=True)
    source = native / "source" / "fixture.txt"
    source.write_text("Synthetic example; no browser or provider was called.\n", encoding="utf-8")
    profile = {
        "synthetic": True,
        "schema": SCHEMA,
        "adapter": "browserarena-v5",
        "revision": "a" * 40,
        "providers": ["sample-a", "sample-b"],
        "rounds": 2,
        "concurrency": 2,
        "excluded_types": {},
        "methods": {
            p: {
                "name": p,
                "configuration": "Synthetic example",
                "cost_note": "No provider calls; this example is not measured evidence.",
            }
            for p in ["sample-a", "sample-b"]
        },
    }
    fixtures = [
        {"type": "turnstile", "url": "https://example.com/server", "signal": "server_acceptance"},
        {
            "type": "perimeterx",
            "url": "https://example.com/page",
            "signal": "page_reached",
            "appId": "synthetic-app",
        },
    ]
    config = {
        **profile,
        "version": 5,
        "browserarena_sha": profile["revision"],
        "excluded_types": [],
        "fixtures": fixtures,
        "sources": {"fixture.txt": file_sha256(source)},
        "sdk_versions": {},
        "started_at": "2026-01-01T00:00:00Z",
        "solveTimeoutMs": 180000,
        "cooldownMs": 5000,
        "navigationTimeoutMs": 30000,
        "viewport": {"width": 1920, "height": 1080},
        "retries": 0,
    }
    plan, rows = [], []
    for p in profile["providers"]:
        for f in fixtures:
            for r in (1, 2):
                identity = f"r{r:02}-{p}-{f['type']}"
                plan.append({"id": identity, "provider": p, "type": f["type"], "round": r})
                status = (
                    ("verified" if f["type"] == "turnstile" else "page_passed")
                    if p == "sample-a"
                    else ("rejected" if r == 1 else "error")
                )
                rows.append(
                    {
                        **plan[-1],
                        "status": status,
                        "stage": "verify" if r == 1 or p == "sample-a" else "create",
                        "total_ms": 1000 * r,
                        "accepted_ms": 500 if status == "verified" else None,
                        "passed_ms": 700 if status == "page_passed" else None,
                        "cleanup": {"released": True},
                        "session_id": "synthetic",
                        "error": "Synthetic setup failure" if status == "error" else None,
                        "verification": {
                            "httpStatus": 200,
                            "success": True,
                            "testSecret": False,
                            "hostname": "zerocaptcha.io",
                            "widget": "managed",
                        },
                        "final": {
                            "challenge": False,
                            "searchReady": True,
                            "appId": "synthetic-app",
                            "url": f["url"],
                        },
                    }
                )
    write_json(root / "profile.json", profile)
    write_json(native / "configuration.json", config)
    write_json(native / "plan.json", plan)
    write_json(native / "preflight.json", {"synthetic": True})
    write_json(
        native / "summary.json",
        {"halted": False, "interrupted": False, "finished_at": "2026-01-01T00:01:00Z"},
    )
    (native / "attempts.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8"
    )
    write_scored(root)
    return root


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    example(parser.parse_args().output)


if __name__ == "__main__":
    main()
