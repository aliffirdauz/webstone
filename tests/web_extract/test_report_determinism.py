"""The same report inputs produce one manifest across filesystem enumeration orders."""

from pathlib import Path

from harness.web_extract.example import create
from harness.web_extract.report import ASSETS, check
from tests.baselines.snapshot import Normalizer


def test_report_manifest_is_independent_of_asset_directory_order(tmp_path, monkeypatch):
    original = Path.iterdir
    manifests = []
    for reverse in (False, True):

        def reordered(path, reverse=reverse):
            paths = original(path)
            return iter(sorted(paths, reverse=reverse)) if path == ASSETS else paths

        monkeypatch.setattr(Path, "iterdir", reordered)
        output = tmp_path / str(reverse)
        home = Path(create(output, mode="compatibility"))
        check(output, profile=home / "profile.json", home=home)
        manifests.append(
            Normalizer([output, tmp_path]).text(
                (output / "report-manifest.json").read_text(encoding="utf-8")
            )
        )
    assert manifests[0] == manifests[1]
