"""Compare paired spoken and typed requests on a resettable browser fixture."""

from collections.abc import Iterable

from harness.record_schema import TEXT, RecordSchema, validate_records

OBSERVATION = RecordSchema(
    "browser_input_observation",
    1,
    {"case": "case", "method": "method", "elapsed": None, "evidence": "state", "verdict": None},
    {"mode": TEXT, "started": (bool,), "state": (dict,)},
)


def _check_state(state: dict, initial: dict) -> None:
    if not isinstance(state, dict) or not state or state.keys() != initial.keys():
        raise ValueError("Expected the complete fixture state")
    for key, value in state.items():
        if not isinstance(key, str) or type(value) is not type(initial[key]):
            raise ValueError("Inconsistent fixture field")
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            continue
        if not isinstance(value, str):
            raise ValueError("Use strings for fields and ordered string lists for event logs")


def compare_inputs(initial: dict, targets: dict[str, dict | None], rows: Iterable[dict]) -> dict:
    """Partition a single method's requests by observed outcome. None marks background audio."""
    _check_state(initial, initial)
    pairs = {}
    methods = set()
    for row in validate_records(rows, OBSERVATION):
        case, mode, state = row["case"], row["mode"], row["state"]
        methods.add(row["method"])
        if not row["method"].strip() or len(methods) != 1:
            raise ValueError("Use one named method per comparison")
        if case not in targets or mode not in {"voice", "text"} or (case, mode) in pairs:
            raise ValueError(f"Unexpected or repeated observation for {case}/{mode}")
        _check_state(state, initial)
        if not row["started"] and state != initial:
            raise ValueError(f"State changed without a task start for {case}/{mode}")
        pairs[case, mode] = row

    groups = {
        (True, True): "both",
        (True, False): "text_only",
        (False, True): "voice_only",
        (False, False): "neither",
    }
    result = {name: [] for name in (*groups.values(), "ignored_requests", "false_starts")}
    requests = 0
    for case, target in targets.items():
        voice = pairs.get((case, "voice"))
        text = pairs.get((case, "text"))
        if not case.strip() or voice is None or (text is None) != (target is None):
            raise ValueError(f"Expected voice for every case and text only for requests: {case}")
        if target is None:
            if voice["started"]:
                result["false_starts"].append(case)
            continue
        _check_state(target, initial)
        if target == initial:
            raise ValueError("A request must produce an observable change")
        requests += 1
        if not voice["started"]:
            result["ignored_requests"].append(case)
        result[groups[text["state"] == target, voice["state"] == target]].append(case)
    if not requests:
        raise ValueError("At least one paired request is required")
    return dict(method=methods.pop(), requests=requests, controls=len(targets) - requests, **result)
