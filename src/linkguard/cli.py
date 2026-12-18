"""Command-line interface for linkguard."""

import argparse
import json
import sys
from pathlib import Path

from linkguard import __version__
from linkguard.checker import run_checks
from linkguard.models import CheckResult, LinkStatus


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="linkguard",
        description="Check Markdown docs for broken links, missing anchors, and moved URLs.",
    )
    parser.add_argument(
        "path",
        nargs="?",
        default=".",
        help="File or directory to scan (default: current directory).",
    )
    parser.add_argument(
        "--internal-only",
        action="store_true",
        help="Only check internal file paths and heading anchors (no HTTP requests).",
    )
    parser.add_argument(
        "--strict-redirects",
        action="store_true",
        help="Treat permanent redirects (301/308) as failures (exit code 1).",
    )
    parser.add_argument(
        "--ignore-url",
        action="append",
        default=[],
        metavar="REGEX",
        help="Regex pattern for URLs or paths to skip (can be used multiple times).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="HTTP request timeout in seconds (default: 10).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Output results as JSON.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def _format_json(results: list[CheckResult]) -> str:
    payload = [
        {
            "file": str(r.link.source_file),
            "line": r.link.line_number,
            "target": r.link.target,
            "status": r.status.value,
            "status_code": r.status_code,
            "final_url": r.final_url,
            "message": r.message,
        }
        for r in results
    ]
    return json.dumps(payload, indent=2)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Returns 0 if clean, 1 if failures found."""
    parser = build_parser()
    args = parser.parse_args(argv)
    target_path = Path(args.path)

    if not target_path.exists():
        print(f"Error: path does not exist: {target_path}", file=sys.stderr)
        return 2

    results = run_checks(
        target_path,
        internal_only=args.internal_only,
        ignore_patterns=args.ignore_url,
        timeout=args.timeout,
    )

    broken = [r for r in results if r.status == LinkStatus.BROKEN]
    redirects = [r for r in results if r.status == LinkStatus.REDIRECT]
    ok_count = sum(1 for r in results if r.status == LinkStatus.OK)
    skipped_count = sum(1 for r in results if r.status == LinkStatus.SKIPPED)

    if args.as_json:
        print(_format_json(results))
    else:
        for r in broken:
            print(f"[BROKEN]   {r.link.source_file}:{r.link.line_number} -> {r.link.target}")
            if r.message:
                print(f"           {r.message}")
        for r in redirects:
            print(f"[REDIRECT] {r.link.source_file}:{r.link.line_number} -> {r.link.target}")
            if r.message:
                print(f"           {r.message}")

        print(
            f"\nSummary: {ok_count} ok, {len(redirects)} redirects, "
            f"{len(broken)} broken, {skipped_count} skipped."
        )

    if broken or (args.strict_redirects and redirects):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
