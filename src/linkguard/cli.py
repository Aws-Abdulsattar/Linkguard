"""Command-line interface for linkguard."""

import argparse
import json
import os
import sys
from pathlib import Path

from linkguard import __version__
from linkguard.checker import run_checks
from linkguard.config import load_config
from linkguard.fixer import apply_redirect_fixes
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
        "--fix-redirects",
        action="store_true",
        help="Automatically rewrite permanent redirects (301/308) to their final URL.",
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
        default=None,
        help="HTTP request timeout in seconds (default: 10, or pyproject.toml setting).",
    )
    parser.add_argument(
        "--github-annotations",
        action="store_true",
        help="Emit GitHub Actions workflow annotations (auto-enabled in GitHub Actions).",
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


def _format_json(results: list[CheckResult], fixed_count: int) -> str:
    payload = {
        "fixed_redirects": fixed_count,
        "results": [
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
        ],
    }
    return json.dumps(payload, indent=2)


def _emit_github_annotations(
    broken: list[CheckResult],
    redirects: list[CheckResult],
    *,
    strict_redirects: bool,
) -> None:
    for r in broken:
        msg = r.message or "Broken link"
        print(
            f"::error file={r.link.source_file},line={r.link.line_number}::{r.link.target}: {msg}"
        )

    level = "error" if strict_redirects else "warning"
    for r in redirects:
        dest = r.final_url or r.message
        print(
            f"::{level} file={r.link.source_file},line={r.link.line_number}::"
            f"Permanent redirect: {r.link.target} -> {dest}"
        )


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Returns 0 if clean, 1 if failures found."""
    parser = build_parser()
    args = parser.parse_args(argv)
    target_path = Path(args.path)

    if not target_path.exists():
        print(f"Error: path does not exist: {target_path}", file=sys.stderr)
        return 2

    cfg = load_config(target_path)
    internal_only = args.internal_only or cfg.internal_only
    strict_redirects = args.strict_redirects or cfg.strict_redirects
    timeout = args.timeout if args.timeout is not None else cfg.timeout
    ignore_patterns = [*cfg.ignore_urls, *args.ignore_url]
    github_annotations = args.github_annotations or os.environ.get("GITHUB_ACTIONS") == "true"

    results = run_checks(
        target_path,
        internal_only=internal_only,
        ignore_patterns=ignore_patterns,
        timeout=timeout,
    )

    fixed_count = apply_redirect_fixes(results) if args.fix_redirects else 0

    broken = [r for r in results if r.status == LinkStatus.BROKEN]
    redirects = [r for r in results if r.status == LinkStatus.REDIRECT]
    ok_count = sum(1 for r in results if r.status == LinkStatus.OK)
    skipped_count = sum(1 for r in results if r.status == LinkStatus.SKIPPED)

    if args.as_json:
        print(_format_json(results, fixed_count))
    else:
        for r in broken:
            print(f"[BROKEN]   {r.link.source_file}:{r.link.line_number} -> {r.link.target}")
            if r.message:
                print(f"           {r.message}")
        for r in redirects:
            tag = "[FIXED]   " if args.fix_redirects and r.final_url else "[REDIRECT]"
            print(f"{tag} {r.link.source_file}:{r.link.line_number} -> {r.link.target}")
            if r.message:
                print(f"           {r.message}")

        if github_annotations:
            remaining_redirects = [] if args.fix_redirects else redirects
            _emit_github_annotations(
                broken,
                remaining_redirects,
                strict_redirects=strict_redirects,
            )

        if fixed_count:
            print(f"\nFixed {fixed_count} redirected link(s).")

        print(
            f"\nSummary: {ok_count} ok, {len(redirects)} redirects, "
            f"{len(broken)} broken, {skipped_count} skipped."
        )

    unfixed_redirects = [r for r in redirects if not (args.fix_redirects and r.final_url)]
    if broken or (strict_redirects and unfixed_redirects):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
