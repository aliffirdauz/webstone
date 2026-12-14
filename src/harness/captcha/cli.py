"""CAPTCHA stages: pinned acquisition, offline scoring and public reports."""

import argparse
from pathlib import Path

from harness.adapters import TrackStages, stage_main
from harness.captcha.pipeline import run, write_scored
from harness.captcha.report import build, check
from harness.results.export import export_stage


def run_main(argv):
    """Execute the pinned BrowserArena native solver adapter."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", required=True, type=Path)
    parser.add_argument("--checkout", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--preflight", action="store_true")
    args = parser.parse_args(argv)
    run(args.profile, args.checkout, args.output, preflight=args.preflight)


def score_main(argv):
    """Validate the complete declared matrix and score saved receipts offline."""
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    args = parser.parse_args(argv)
    write_scored(args.run)


def report_main(argv):
    """Build a bilingual report from saved acquisition receipts."""
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument(
        "--content", type=Path, help="External finished en.md and zh.md selection articles"
    )
    args = parser.parse_args(argv)
    build(args.run, args.output, content=args.content)


def check_main(argv):
    """Verify report bytes, local links, evidence and semantic presentation."""
    parser = argparse.ArgumentParser()
    parser.add_argument("report", type=Path)
    args = parser.parse_args(argv)
    print(check(args.report))


STAGES = TrackStages(
    run=run_main,
    score=score_main,
    report=report_main,
    check=check_main,
    export=export_stage("harness.captcha.export", selects_benchmark=True),
)


def main(argv=None, *, prog="webstone captcha"):
    stage_main(STAGES, prog, __doc__, argv)


if __name__ == "__main__":
    main()
