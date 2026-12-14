"""Web Fetch adapter for the shared native Codex CLI runtime."""

import json
import os
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from harness.codex_runtime import CodexRuntime
from harness.process_ownership import ProcessCleanupError
from harness.web_fetch.models import ProviderResult
from harness.web_fetch.providers.base import Provider


_BRIDGE = Path(__file__).with_name("codex_capture.cjs")

LEXMOUNT_CLI_PROMPT = (
    "Use lexmount_fetch once to fetch the complete content of the URL below. "
    "The tool saves the response. After it returns, end the turn without writing a message. "
    "URL: "
)

def capture_event(path, event, **fields):
    row = {"event": event, "timestamp": datetime.now(UTC).isoformat(), **fields}
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


class CodexProvider(CodexRuntime, Provider):
    def __init__(self, name, config):
        Provider.__init__(self, name, config)
        CodexRuntime.__init__(self, name, config)

    def fetch(self, case, timeout, **kwargs):
        try:
            result = super().fetch(case, timeout, **kwargs)
        except ProcessCleanupError as error:
            if hasattr(error, "result"):
                error.result = ProviderResult(**asdict(error.result))
            raise
        return ProviderResult(**asdict(result))
