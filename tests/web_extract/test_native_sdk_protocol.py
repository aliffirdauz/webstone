"""Deterministic controls using the deployment's actual pinned extractor SDK."""

import asyncio
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch


@unittest.skipUnless(
    os.environ.get("WEBSTONE_TEST_NATIVE_SDKS") == "1", "Run make test-extraction-sdk"
)
class NativeExtractionProtocolTests(unittest.TestCase):
    def extract(self, records, *, empty=False, page_error=None):
        import crawl4ai
        import crawl4ai.extraction_strategy as sdk

        from harness.web_extract.self_hosted import crawl

        schema = {
            "type": "object",
            "properties": {
                "contact_names": {"type": "array", "items": {"type": "string"}},
                "capacity": {"type": "string"},
            },
        }

        def completion(*args, **kwargs):
            # The synthetic provider honors JSON mode and preserves the same
            # semantic records in either of the SDK's two supported formats.
            content = (
                json.dumps({"blocks": records, "score": 5})
                if kwargs["json_response"]
                else "<blocks>" + json.dumps(records) + "</blocks><score>5</score>"
            )
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content=None if empty else content),
                        finish_reason="length" if empty else "stop",
                    )
                ],
                usage=SimpleNamespace(
                    completion_tokens=8192 if empty else 12,
                    prompt_tokens=10,
                    total_tokens=8202 if empty else 22,
                    completion_tokens_details=None,
                    prompt_tokens_details=None,
                ),
            )

        class Page:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return None

            async def arun(self, url, config):
                # Exercise the real SDK prompt construction and output parser;
                # only the document transport and model endpoint are replaced.
                result = config.extraction_strategy.extract(url, 0, "A synthetic contact page")
                return SimpleNamespace(
                    success=page_error is None, error_message=page_error,
                    extracted_content=json.dumps(result),
                )

        with (
            patch.dict(
                os.environ,
                {
                    "EXTRACTION_MODEL": "synthetic",
                    "EXTRACTION_MODEL_API_KEY": "synthetic",
                    "EXTRACTION_MODEL_BASE": "https://model.example",
                },
            ),
            patch.object(crawl4ai, "AsyncWebCrawler", side_effect=lambda **kwargs: Page()),
            patch.object(sdk, "perform_completion_with_backoff", side_effect=completion),
        ):
            return asyncio.run(crawl({"url": "https://snapshot.example/frozen", "schema": schema}))

    def test_browser_identity_resolves_only_the_planned_headless_shell(self):
        import tempfile
        from pathlib import Path

        from harness.web_extract.self_hosted import playwright_browser_executable

        with tempfile.TemporaryDirectory() as root:
            executable = Path(root) / "chrome-headless-shell-linux64" / "chrome-headless-shell"
            executable.parent.mkdir()
            executable.write_bytes(b"synthetic browser")
            output = f"Chrome Headless Shell\n  Install location: {root}\n"
            playwright_browser_executable.cache_clear()
            try:
                with patch("subprocess.check_output", return_value=output) as planner:
                    self.assertEqual(playwright_browser_executable(), executable.resolve())
                    self.assertEqual(planner.call_args.args[0][-1], "chromium-headless-shell")
                    executable.unlink()
                    playwright_browser_executable.cache_clear()
                    with self.assertRaisesRegex(ValueError, "missing or ambiguous"):
                        playwright_browser_executable()
            finally:
                playwright_browser_executable.cache_clear()

    def test_records_survive_native_prompt_and_output_protocol(self):
        record = {"contact_names": ["Ada", "Grace"], "capacity": "25 seats"}
        data, native = self.extract([record])
        self.assertEqual(data, record)
        self.assertEqual(native["extracted_content"][0]["contact_names"], record["contact_names"])

    def test_page_status_does_not_choose_or_discard_structured_records(self):
        record = {"capacity": "25 seats"}
        for records, expected in (([record], record), ([], None), ([record, record], None)):
            with self.subTest(records=records):
                data, native = self.extract(records, page_error="Page warning")
                self.assertEqual(data, expected)
                self.assertEqual(native["error"], "Page warning")
                self.assertEqual(len(native["extracted_content"]), len(records))

    def test_requested_error_like_fields_are_preserved(self):
        from harness.web_extract.self_hosted import project_crawl4ai_native

        record = {"tags": ["error"], "content": "Example"}
        schema = {"type": "object", "properties": {
            "tags": {"type": "array", "items": {"type": "string"}},
            "content": {"type": "string"},
        }}
        self.assertEqual(project_crawl4ai_native([{**record, "error": False}], schema), record)

    def test_multiple_records_are_not_silently_selected(self):
        data, native = self.extract([{"capacity": "10 seats"}, {"capacity": "25 seats"}])
        self.assertIsNone(data)
        self.assertEqual(len(native["extracted_content"]), 2)

    def test_optional_fields_are_not_fabricated(self):
        data, _ = self.extract([{"capacity": "25 seats"}])
        self.assertEqual(data, {"capacity": "25 seats"})

    def test_output_limit_keeps_native_error_and_token_receipt(self):
        data, native = self.extract([], empty=True)
        self.assertIsNone(data)
        self.assertIn("finish_reason: length", native["extracted_content"][0]["content"])
        self.assertEqual(native["usage"]["completion_tokens"], 8192)

    def test_error_named_metadata_does_not_discard_a_real_record(self):
        record = {"capacity": "25 seats", "tags": ["error"], "content": "record"}
        data, _ = self.extract([record])
        self.assertEqual(data, record)


@unittest.skipUnless(
    os.environ.get("WEBSTONE_TEST_NATIVE_SDKS") == "1", "Run make test-extraction-sdk"
)
class NativeStagehandSchemaTests(unittest.TestCase):
    def test_real_extract_serializes_schema_and_preserves_ordered_object_arrays(self):
        from stagehand import Stagehand
        from stagehand.stagehand import _ExtractWireResult

        from harness.web_extract.self_hosted import extraction_model

        schema = {
            "type": "object",
            "properties": {
                "records": {
                    "type": "array",
                    "uniqueItems": True,
                    "items": {
                        "type": "object",
                        "properties": {"name": {"type": "string"}},
                        "required": ["name"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["records"],
            "additionalProperties": False,
        }
        answer = {"records": [{"name": "Zeta"}, {"name": "Alpha"}]}
        observed = []

        async def send(method, params, response_type):
            self.assertEqual(method, "stagehand.extract")
            observed.append(params.schema_.model_dump(by_alias=True, exclude_unset=True))
            return _ExtractWireResult.model_validate(
                {
                    "data": answer,
                    "metadata": {
                        "action_id": None,
                        "cache": {
                            "status": "DISABLED",
                            "count": None,
                            "threshold": None,
                            "miss_reason": None,
                            "tokens_saved": None,
                        },
                        "usage": {
                            "input_tokens": 1,
                            "output_tokens": 1,
                            "reasoning_tokens": 0,
                            "cached_input_tokens": 0,
                            "inference_time_ms": 1,
                        },
                    },
                }
            )

        sdk = Stagehand.__new__(Stagehand)
        sdk._initialized = True
        sdk._rpc_client = SimpleNamespace(send=send)
        result = asyncio.run(
            sdk.extract(
                "Copy the records in displayed order.",
                extraction_model(schema),
                page=SimpleNamespace(page_id="synthetic-page"),
            )
        )
        self.assertEqual(result.data.model_dump(mode="json"), answer)
        self.assertEqual(observed, [schema])
        referenced = {
            "type": "object",
            "$defs": {"record": schema["properties"]["records"]["items"]},
            "properties": {
                "records": {
                    "type": "array",
                    "uniqueItems": True,
                    "items": {"$ref": "#/$defs/record"},
                }
            },
            "required": ["records"],
            "additionalProperties": False,
        }
        second = asyncio.run(
            sdk.extract(
                "Copy the records in displayed order.",
                extraction_model(referenced),
                page=SimpleNamespace(page_id="synthetic-page"),
            )
        )
        self.assertEqual(second.data.model_dump(mode="json"), answer)
        self.assertEqual(observed[-1], referenced)

    def test_failed_native_model_output_keeps_request_response_and_page_text(self):
        from unittest.mock import AsyncMock

        from stagehand import LLMStructuredGenerateParams, Stagehand, local_browser

        from harness.web_extract.self_hosted import stagehand_extract

        schema = {
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "required": ["value"],
            "additionalProperties": False,
        }
        params = LLMStructuredGenerateParams.model_validate(
            {
                "system_prompt": "Extract one field.",
                "messages": [
                    {
                        "role": "user",
                        "content": {
                            "type": "text",
                            "text": "Independent synthetic page: public field",
                        },
                    }
                ],
                "response_format": {"type": "json_schema", "name": "record", "schema": schema},
            }
        )
        for text in ('{"value":', None):
            with self.subTest(text=text):
                response = SimpleNamespace(
                    choices=[
                        SimpleNamespace(message=SimpleNamespace(content=text), finish_reason="stop")
                    ],
                    usage=None,
                    model_dump=lambda text=text, **kw: {
                        "choices": [{"message": {"content": text}, "finish_reason": "stop"}]
                    },
                )
                client = SimpleNamespace(
                    chat=SimpleNamespace(
                        completions=SimpleNamespace(create=AsyncMock(return_value=response))
                    )
                )
                context = AsyncMock()
                context.__aenter__.return_value = client
                browser = SimpleNamespace(
                    context=SimpleNamespace(
                        pages=AsyncMock(return_value=[SimpleNamespace(goto=AsyncMock(
                            side_effect=RuntimeError("navigation failed") if text is None else None
                        ))])
                    ),
                    close=AsyncMock(),
                )
                extractor = SimpleNamespace(close=AsyncMock())

                async def create(extractor=extractor, **kwargs):
                    async def extract(instruction, model):
                        result = await kwargs["model"](params)
                        model.model_validate(result.structured_content)
                        raise AssertionError("Invalid synthetic output was accepted")

                    extractor.extract = extract
                    return extractor

                with (
                    patch.dict(
                        os.environ,
                        {
                            "EXTRACTION_MODEL_API_KEY": "synthetic",
                            "EXTRACTION_MODEL_BASE": "https://model.example",
                            "EXTRACTION_MODEL": "synthetic",
                        },
                    ),
                    patch("openai.AsyncOpenAI", return_value=context),
                    patch.object(local_browser, "launch", AsyncMock(return_value=browser)),
                    patch.object(Stagehand, "create", side_effect=create),
                ):
                    data, native = asyncio.run(
                        stagehand_extract({"url": "https://snapshot.example", "schema": schema})
                    )
                self.assertIsNone(data)
                self.assertTrue(native["error"])
                if text is None:
                    self.assertEqual(native["phase"], "navigation")
                    self.assertEqual(native["model_calls"], [])
                    self.assertEqual(client.chat.completions.create.await_count, 0)
                    self.assertEqual(browser.close.await_count, 1)
                    self.assertEqual(extractor.close.await_count, 1)
                    continue
                self.assertEqual(native["phase"], "extraction")
                call = native["model_calls"][0]
                self.assertEqual(call["response"]["choices"][0]["message"]["content"], text)
                self.assertEqual(
                    call["request"]["messages"][-1]["content"],
                    "Independent synthetic page: public field",
                )
                self.assertEqual(client.chat.completions.create.await_count, 1)
                self.assertEqual(browser.close.await_count, 1)
                self.assertEqual(extractor.close.await_count, 1)
