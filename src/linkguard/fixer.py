"""Rewrite permanently redirected URLs in Markdown files."""

import codecs
from collections import defaultdict
from pathlib import Path

from linkguard.models import CheckResult, LinkRef, LinkStatus
from linkguard.parser import extract_links, without_mdx_code


def apply_redirect_fixes(results: list[CheckResult]) -> int:
    """Replace redirected link targets with their final URLs. Returns count fixed."""
    return len(apply_redirect_fixes_with_results(results))


def apply_redirect_fixes_with_results(results: list[CheckResult]) -> list[CheckResult]:
    """Rewrite redirected links and return only the results actually rewritten."""
    by_file: dict[Path, list[CheckResult]] = defaultdict(list)
    for result in results:
        if (
            (
                result.status == LinkStatus.REDIRECT
                or (
                    result.status == LinkStatus.REVIEW
                    and result.permanent_redirect_code is not None
                )
            )
            and result.final_url
            and result.link.line_number > 0
        ):
            by_file[result.link.source_file].append(result)

    fixed: list[CheckResult] = []
    for file_path, file_results in by_file.items():
        # The scan reads utf-8-sig, so columns exclude a leading BOM;
        # read the same way here and restore the BOM when writing.
        data = file_path.read_bytes()
        has_bom = data.startswith(codecs.BOM_UTF8)
        raw = data.decode("utf-8-sig")
        lines = raw.splitlines(keepends=True)

        # Check the current file again: the source may have changed during the URL checks.
        mdx_columns: dict[int, list[tuple[int, int]]] = {}
        page = (
            without_mdx_code(raw, columns=mdx_columns)
            if file_path.suffix.lower() == ".mdx"
            else raw
        )
        columns: dict[LinkRef, set[int | None]] = defaultdict(set)
        for link in extract_links(file_path, page):
            columns[link].add(link.target_column)

        edits: dict[int, dict[int, tuple[int, str]]] = defaultdict(dict)
        for res in file_results:
            idx = (res.link.target_line or res.link.line_number) - 1
            if not (0 <= idx < len(lines)) or not res.final_url:
                continue
            candidates = columns[res.link]
            start = res.link.target_column
            # A caller may supply a LinkRef without a column. Never guess between matches.
            if start is None and len(candidates) == 1:
                start = next(iter(candidates))
            if start is None or start not in candidates:
                continue
            # The last MDX edit before the URL determines its offset in the source.
            for visible, original in reversed(mdx_columns.get(idx, ())):
                if visible <= start:
                    start += original - visible
                    break
            old_target = res.link.raw_target or res.link.target
            if start not in edits.get(idx, {}) and lines[idx].startswith(old_target, start):
                edits[idx][start] = (start + len(old_target), res.final_url)
                fixed.append(res)

        # Work from the right so a longer replacement never shifts another destination.
        for idx, replacements in edits.items():
            for start, (end, url) in sorted(replacements.items(), reverse=True):
                lines[idx] = lines[idx][:start] + url + lines[idx][end:]
        if edits:
            text = "".join(lines).encode("utf-8")
            file_path.write_bytes((codecs.BOM_UTF8 if has_bom else b"") + text)

    return fixed
