"""Markdown link and heading anchor extraction."""

import html
import re
from collections.abc import Iterable, Iterator
from html.parser import HTMLParser
from pathlib import Path

from linkguard.models import LinkRef

    for line, content in _anchor_lines(markdown_text.splitlines()):
        anchors.update(match.group(1).lower() for match in _ATTR_ID_RE.finditer(line))
        html_lines.append(_INLINE_CODE_RE.sub("", line))
        footnote = _FOOTNOTE_DEF_RE.match(line)
        if footnote:
            anchors.add(f"fn:{footnote.group(1)}")

        match = _HEADING_RE.match(content)
        if match:
            heading_text = match.group(1)
        elif _SETEXT_RE.match(line) and previous.strip() and not _HEADING_RE.match(previous):
            # Setext heading: text line underlined with = (level 1) or - (level 2).
            # A --- after a blank line has no previous text, so it stays a break.
            heading_text = previous.strip()
        else:
            previous = line
            continue
        previous = ""

        heading = _ATTR_ID_RE.sub("", heading_text)
        base = slugify_heading(heading, definitions=definitions)
        if not base:
            continue

        # Generated suffixes and literal heading text share the same IDs.
        slug = base
        while slug in next_suffix:
            slug = f"{base}-{next_suffix[base]}"
            next_suffix[base] += 1
        next_suffix[slug] = 1
        anchors.add(slug)

    if "<" in markdown_text:
        parser = _AnchorParser()
        parser.feed("\n".join(html_lines))
        parser.close()
        anchors.update(parser.anchors)
    return anchors


def _strip_html_comments(markdown_text: str) -> str:
    """Remove HTML comments outside fenced/inline code while preserving line numbers."""
    out_lines: list[str] = []
    fence = _FenceTracker()
    in_comment = False

    for line in markdown_text.splitlines():
        if not in_comment and fence.covers(line):
            out_lines.append(line)
            continue

        result: list[str] = []
        i = 0
        n = len(line)
        while i < n:
            if in_comment:
                end = line.find("-->", i)
                if end == -1:
                    break
                in_comment = False
                i = end + 3
            else:
                if line[i] == "`":
                    tick_end = i
                    while tick_end < n and line[tick_end] == "`":
                        tick_end += 1
                    ticks = line[i:tick_end]
                    close = line.find(ticks, tick_end)
                    if close != -1:
                        result.append(line[i : close + len(ticks)])
                        i = close + len(ticks)
                        continue
                if line.startswith("<!--", i):
                    in_comment = True
                    i += 4
                else:
                    result.append(line[i])
                    i += 1

        out_lines.append("".join(result))

    return "\n".join(out_lines)


_LIST_MARKER_RE = re.compile(r"^( *)(?:[-+*]|\d{1,9}[.)]) +")
_THEMATIC_BREAK_RE = re.compile(r"^ {0,3}(?:(?:\* *){3,}|(?:- *){3,}|(?:_ *){3,})$")


def _link_content_lines(lines: list[str]) -> Iterator[tuple[int, str]]:
    """Skip fenced and indented code while retaining source line numbers.

    Indented code cannot interrupt a paragraph. In a list, four spaces are
    measured from the item's content indentation rather than the document.
    """
    fence = _FenceTracker()
    paragraph = False
    list_indents: list[int] = []
    for number, line in enumerate(lines, start=1):
        if fence.is_open:
            fence.covers(line)
            continue
        if not line.strip():
            paragraph = False
            continue
        expanded = line.expandtabs(4)
        indent = len(expanded) - len(expanded.lstrip(" "))
        while list_indents and indent < list_indents[-1]:
            list_indents.pop()
        container = list_indents[-1] if list_indents else 0
        relative = expanded[container:]
        if indent - container >= 4 and not paragraph:
            continue
        if fence.covers(relative):
            paragraph = False
            continue
        marker = _LIST_MARKER_RE.match(relative)
        if marker and indent - container < 4 and not _THEMATIC_BREAK_RE.match(relative):
            list_indents.append(container + marker.end())
            paragraph = bool(relative[marker.end() :].strip())
        else:
            paragraph = not (
                _HEADING_RE.match(relative)
                or _THEMATIC_BREAK_RE.match(relative)
                or _SETEXT_RE.match(relative)
                or _REFERENCE_DEF_RE.match(relative)
            )
        yield number, line


def _escaped_opening_bracket(text: str, start: int) -> bool:
    """A bracket after an odd number of backslashes is literal."""
    if text[start] == "!":
        start += 1
    if text[start] != "[":
        return False
    preceding = start - 1
    while preceding >= 0 and text[preceding] == "\\":
        preceding -= 1
    return (start - preceding - 1) % 2 == 1


def _reference_definitions(lines: Iterable[tuple[int, str]]) -> dict[str, str]:
    """Resolve references anywhere in the document, including after their use."""
    definitions: dict[str, str] = {}
    for _, line in lines:
        cleaned = _INLINE_CODE_RE.sub("", line)
        definition = _REFERENCE_DEF_RE.match(cleaned)
        if definition:
            label = _reference_label(definition.group(1))
            target = (definition.group(2) or definition.group(3)).strip()
            definitions[label] = target
    return definitions


def _inline_lines(lines: list[tuple[int, str]]) -> Iterator[tuple[int, str, bool]]:
    """Strip code spans within each paragraph, preserving the original line numbers."""
    paragraph: list[str] = []
    first = 0

    def flush() -> Iterator[tuple[int, str, bool]]:
        text = _INLINE_CODE_RE.sub(lambda m: "\n" * m[0].count("\n"), "\n".join(paragraph))
        for offset, cleaned in enumerate(text.split("\n")):
            yield first + offset, cleaned, offset == 0
        paragraph.clear()

    for number, line in lines:
        separate = (
            _HEADING_RE.match(line)
            or _THEMATIC_BREAK_RE.match(line)
            or _SETEXT_RE.match(line)
            or _REFERENCE_DEF_RE.match(line)
        )
        if paragraph and (
            number != first + len(paragraph)  # blank line or skipped code block
            or separate
            or _LIST_MARKER_RE.match(line)
            or line.lstrip().startswith(">") != paragraph[-1].lstrip().startswith(">")
        ):
            yield from flush()
        if not paragraph:
            first = number
        paragraph.append(line)
        if separate:
            yield from flush()
    if paragraph:
        yield from flush()


def _inline_links(
    text: str, number: int, openings: list[tuple[int, bool]]
) -> tuple[list[tuple[int, str, int]], str]:
    """Match balanced labels, keeping their start line across paragraph continuations."""
    matches = []
    remainder = []
    end = 0
    for token in _INLINE_TOKEN_RE.finditer(text):
        if token.start() < end or token[0].startswith("\\"):
            continue  # inside a destination or title, or escaped punctuation
        if token[1]:
            matches.append((token.start(), token[1], number))
            openings.clear()
        elif token[0].endswith("["):
            openings.append((number, token[0] == "!["))
        elif openings:
            start_line, image = openings.pop()
            destination = _DESTINATION_RE.match(text, token.end())
            if destination:
                matches.append((token.start(), destination[1].strip("<>"), start_line))
                # Don't read HTML or references inside the target or title. Keep the
                # opening parenthesis so reference matching recognises an inline link.
                remainder.append(text[end : destination.start() + 1])
                remainder.append(" " * (len(destination[0]) - 1))
                end = destination.end()
                # A link can wrap an image (a badge), but not another link.
                if not image:
                    openings.clear()
    remainder.append(text[end:])
    return matches, "".join(remainder)


def extract_links(file_path: Path, markdown_text: str) -> list[LinkRef]:
    """Extract links from Markdown text, skipping code blocks and HTML comments."""
    links: list[LinkRef] = []
    text = _strip_html_comments(_blank_frontmatter(markdown_text))
    lines = list(_link_content_lines(text.splitlines()))
    definitions = _reference_definitions(lines)

    openings: list[tuple[int, bool]] = []
    for line_number, cleaned, new_paragraph in _inline_lines(lines):
        if new_paragraph:
            openings.clear()
        if _REFERENCE_DEF_RE.match(cleaned):
            continue  # definitions are metadata, not usages
        raw_matches, cleaned = _inline_links(cleaned, line_number, openings)
        for pattern in (_HTML_LINK_RE, _HTML_IMAGE_RE):
            for match in pattern.finditer(cleaned):
                target = match.group(1) if match.group(1) is not None else match.group(2)
                raw_matches.append((match.start(), target.strip(), line_number))

        for reference in _REFERENCE_USE_RE.finditer(cleaned):
            if _escaped_opening_bracket(cleaned, reference.start()):
                continue
            # Inline links are already handled by _inline_links.
            if reference.end() < len(cleaned) and cleaned[reference.end()] == "(":
                continue
            label_text = reference.group(4)
            if not label_text:
                label_text = reference.group(2)
            label = _reference_label(label_text)
            target = definitions.get(label)
            if target is not None:
                raw_matches.append((reference.start(), target, line_number))

        raw_matches.sort(key=lambda item: item[0])

        for _, raw_target, start_line in raw_matches:
            target = html.unescape(re.sub(rf"\\(?={_ESCAPE_CHAR})", "", raw_target))
            is_external = target.lower().startswith(("http://", "https://"))
            if not target or target.startswith("//"):
                continue
            if not is_external and _SCHEME_RE.match(target):
                continue
            links.append(
                LinkRef(
                    source_file=file_path,
                    line_number=start_line,
                    target_line=line_number if start_line != line_number else None,
                    target=target,
                    is_external=is_external,
                    raw_target=raw_target if raw_target != target else None,
                )
            )

    return links
