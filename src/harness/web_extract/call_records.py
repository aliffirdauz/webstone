"""The versioned call record of a Web Extract run, validated wherever a call file is read.

``pipeline.load_run`` validates a run's calls and ``repair.artifact`` each repair call.
Files written before schemas were named carry no ``schema`` field and read as version 1.
"""

from __future__ import annotations

from harness.record_schema import NUMBER, TEXT, RecordSchema, validate_records

# One effective call per method and case. Each call file is itself the evidence the run
# manifest binds by digest, and the call records its duration in seconds; the delivered
# outcome is judged from ``http_status`` and ``compatibility`` when scoring.
CALL_RECORD = RecordSchema(
    "webextract.call_record", 1,
    {"method": "method", "case": "case_id", "elapsed": None, "evidence": None,
     "verdict": None},
    {"state": TEXT},
    optional={"http_status": (int, type(None)), "elapsed_seconds": (*NUMBER, type(None)),
              "compatibility": TEXT, "normalized_fields": (dict, type(None)),
              "error": (str, type(None)), "transport": TEXT, "cleanup_unresolved": (bool,),
              "execution_blocked": (bool,)},
)


def validate_calls(rows: list, source: str = "calls") -> list[dict]:
    return validate_records(rows, CALL_RECORD, source=source)



def response_delivered(row):
    """Recognize HTTP responses and explicitly recorded successful process calls."""
    if row.get("cleanup_unresolved") or row.get("execution_blocked"):
        return False
    if row.get("http_status") == 200:
        return True
    response = row.get("response")
    return (row.get("transport") == "process"
            and row.get("state") == "response_received"
            and isinstance(response, dict) and response.get("success") is True
            and not row.get("cleanup_unresolved"))
