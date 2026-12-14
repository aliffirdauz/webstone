import json
from types import SimpleNamespace

from harness.web_extract import pipeline


def test_declared_pdf_route_preserves_question_and_default_processing(tmp_path, monkeypatch):
    monkeypatch.setenv("SGAI_API_KEY", "synthetic")
    folder = tmp_path / "dataset/dataset"
    folder.mkdir(parents=True)
    (folder / "ground-truth.json").write_text(
        json.dumps(
            {
                "pdf": {
                    "url": "https://fixture.test/no-extension",
                    "source_media_type": "application/pdf",
                },
                "html": {
                    "url": "https://fixture.test/looks-like.pdf",
                    "source_media_type": "text/html",
                },
            }
        ),
        encoding="utf-8",
    )
    options = {
        "input_route": "url",
        "fetchConfig": {"mode": "js", "stealth": True},
        "fetchConfigByMediaType": {"application/pdf": {}},
    }
    schema = {"type": "object", "properties": {"title": {"type": "string"}}}
    calls = []

    def send(url, **kw):
        calls.append(kw["json_body"])
        return SimpleNamespace(
            status=200, headers={}, text=lambda: '{"json":{"title":"x","extra":4}}'
        )

    monkeypatch.setattr(pipeline, "request", send)
    for url in ["https://fixture.test/no-extension", "https://fixture.test/looks-like.pdf"]:
        row = pipeline.provider_call(
            "scrapegraph-extract",
            "",
            url,
            url,
            home=tmp_path,
            native_options=options,
            schema=schema,
            task_prompt="Copy the title.",
        )
        assert pipeline.normalize("scrapegraph-extract", row["response"], schema=schema) == {
            "title": "x",
            "extra": 4,
        }
        assert row["request"]["native_options"] == options
    assert "fetchConfig" not in calls[0]
    assert calls[1]["fetchConfig"] == {"mode": "js", "stealth": True}
    assert calls[0]["prompt"] == calls[1]["prompt"] == "Copy the title."
    assert "processors" not in calls[0]
