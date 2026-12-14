"""Map scored fixture populations to independent leaderboard submissions."""

from harness.captcha.pipeline import read_scored, summarize
from harness.results.export import distribution, submission

BENCHMARKS = {
    "lexbench-captcha-services": ("turnstile", "recaptcha", "hcaptcha", "geetest"),
    "lexbench-captcha-risk": ("recaptcha-v3",),
    "lexbench-captcha-access": ("perimeterx",),
    "lexbench-captcha-text": ("text",),
}


def export(run_dir, receipt=None, *, benchmark=None):
    model = read_scored(run_dir)
    if model["profile"].get("synthetic"):
        raise ValueError("Synthetic examples cannot be exported as measured results")
    if benchmark not in BENCHMARKS:
        raise ValueError("Select a CAPTCHA benchmark: " + ", ".join(BENCHMARKS))
    types = BENCHMARKS[benchmark]
    active = {f["type"] for f in model["fixtures"]} & set(types)
    if not active:
        raise ValueError("No measured fixtures for this benchmark")
    cells = summarize(model)
    methods = []
    for provider in model["profile"]["providers"]:
        info = model["profile"]["methods"][provider]
        selected = [c for c in cells if c["provider"] == provider and c["type"] in active]
        scores = {t: None for t in types}
        counts, intervals = {}, {}
        for cell in selected:
            name = cell["type"]
            scores[name] = round(cell["rate"] * 100, 1)
            counts[name] = {"count": cell["passed"], "total": cell["total"]}
            intervals[name] = {
                "level": 0.95,
                "lower": cell["interval"][0] * 100,
                "upper": cell["interval"][1] * 100,
            }
        timing = distribution(
            r["total_ms"] / 1000
            for r in model["rows"]
            if r["provider"] == provider and r["type"] in active
        )
        scores.update(
            {
                "meanSeconds": timing["mean"],
                "p50Seconds": timing["p50"],
                "p95Seconds": timing["p95"],
                "costPer1000": None,
            }
        )
        methods.append(
            {
                "id": provider,
                "name": info["name"],
                "description": info["configuration"],
                "mode": info.get("mode", "native solver"),
                "scores": scores,
                "counts": counts,
                "confidenceIntervals": intervals,
                "passed": None,
                "pricing": {"min": None, "max": None, "description": info["cost_note"]},
            }
        )
    scope = (
        "BrowserArena v5 browser-handling fixtures, grouped by outcome semantics. "
        "Fresh sessions; no harness answers or retries. Active fixtures: "
        + ", ".join(sorted(active))
        + ". Excluded fixtures: "
        + str(model["excluded_types"])
        + ". "
        "The declared population is complete for all declared methods. Demo acceptance does not "
        "measure challenge avoidance or conditional visual solving accuracy."
    )
    result = submission(
        benchmark=benchmark,
        definition="native-v5",
        task_count=len(active) * model["profile"]["rounds"],
        providers=methods,
        receipt=receipt,
        track="captcha",
        scope=scope,
        metricSamples={
            t: {
                "sampleCount": model["profile"]["rounds"],
                "scope": "All attempted fresh sessions for this fixture, including setup errors.",
            }
            for t in active
        },
        notes=[
            "Timings include every attempt, session setup and cleanup. "
            "The runner location and native proxy settings are part of the measured configuration.",
            "Costs were not exposed by the collection API; no zero charge is inferred.",
        ],
    )
    result["source"]["revision"] = model["profile"]["revision"]
    result["source"]["inputHashes"] = model["bindings"]
    result["source"]["startedAt"] = model["started_at"]
    result["source"]["finishedAt"] = model["finished_at"]
    return result
