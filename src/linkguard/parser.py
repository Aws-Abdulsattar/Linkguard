"""Markdown link and heading anchor extraction."""

import re
from pathlib import Path

from linkguard.models import LinkRef

# Matches Markdown links/images: [text](target) or ![alt](target)
_MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_INLINE_CODE_RE = re.compile(r"`[^`]+`")

_IGNORED_SCHEMES = ("mailto:", "tel:", "javascript:", "data:")


def slugify_heading(heading: str) -> str:
    """Convert a Markdown heading to a GitHub-style anchor slug."""
    text = heading.strip().lower()
    # Remove inline markdown formatting like `code` or **bold**
    text = re.sub(r"[`*_~]", "", text)
    # Keep word characters, spaces, and hyphens
    text = re.sub(r"[^\w\s-]", "", text)
    text = re.sub(r"\s+", "-", text)
    return text.strip("-")


def extract_anchors(markdown_text: str) -> set[str]:
    """Return all GitHub-style heading anchor slugs in a Markdown document."""
    anchors: set[str] = set()
    counts: dict[str, int] = {}
    in_fence = False

    for line in markdown_text.splitlines():
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue

        match = _HEADING_RE.match(line)
        if not match:
            continue

        base = slugify_heading(match.group(1))
        if not base:
            continue

        count = counts.get(base, 0)
        slug = base if count == 0 else f"{base}-{count}"
        counts[base] = count + 1
        anchors.add(slug)

    return anchors


def extract_links(file_path: Path, markdown_text: str) -> list[LinkRef]:
    """Extract internal and external links from Markdown text, skipping code blocks."""
    links: list[LinkRef] = []
    in_fence = False

    for line_number, line in enumerate(markdown_text.splitlines(), start=1):
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue

        cleaned = _INLINE_CODE_RE.sub("", line)
        for match in _MD_LINK_RE.finditer(cleaned):
            target = match.group(1).strip().strip("<>")
            if not target or target.startswith(_IGNORED_SCHEMES):
                continue

            is_external = target.startswith(("http://", "https://"))
            links.append(
                LinkRef(
                    source_file=file_path,
                    line_number=line_number,
                    target=target,
                    is_external=is_external,
                )
            )

    return links
