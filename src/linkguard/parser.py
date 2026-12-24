"""Markdown link and heading anchor extraction."""

import html
import re
from collections.abc import Iterable, Iterator
from html.parser import HTMLParser
from pathlib import Path

from linkguard.models import LinkRef

# An angle-bracket destination ends at ">", even if it contains parentheses.
# For bare destinations, prefer one level of balanced parentheses and retain
# the original first-')' fallback when the closing delimiter is missing.
_DESTINATION = r'\((<[^<>\r\n]*>|(?!<)(?:(?:[^()\s]|\([^()\s]*\))+|[^)\s]+))(?:\s+"[^"]*")?\)'
_LINK_LABEL = r"(?:\\.|[^\\\]])*"
# Match links/images and autolinks in one pass so [text](<https://...>) counts once.
_MD_LINK_RE = re.compile(
    rf"!?\[{_LINK_LABEL}\]{_DESTINATION}|(?<!\\)<(https?://[^\s<>]+)>",
    re.IGNORECASE,
)
# Badge: an image inside a link, [![alt](image)](target). Both targets count.
_BADGE_RE = re.compile(rf"\[!\[{_LINK_LABEL}\]{_DESTINATION}\]{_DESTINATION}")
# Matches HTML anchor tags: <a href="..."> or <a href='...'>
# Requires whitespace before href so attributes like data-href are ignored.
_HTML_LINK_RE = re.compile(
    r"""<a\b[^>]*\s+href\s*=\s*(?:"([^"]*)"|'([^']*)')""",
    re.IGNORECASE,
)
_HTML_IMAGE_RE = re.compile(
    # Skip complete quoted attributes so src-like text inside alt is not a link.
    r"""<img(?=\s)(?:[^<>"']|"[^"]*"|'[^']*')*?\ssrc\s*=\s*(?:"([^"]*)"|'([^']*)')""",
    re.IGNORECASE,
)
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$")
_SETEXT_RE = re.compile(r"^\s{0,3}(=+|-+)\s*$")
# The info string after a backtick fence cannot hold a backtick: "```code```" is inline code.
_FENCE_RE = re.compile(r"^\s*(?P<marker>`{3,}(?!.*`)|~{3,})(?P<info>.*)$")
_INLINE_CODE_RE = re.compile(r"`[^`]+`")
# Resolve images before links so a badge can mix inline and reference targets.
_HEADING_TARGET = rf"(?:(?P<inline>{_DESTINATION})|\[(?P<ref>{_LINK_LABEL})\])"
_HEADING_IMAGE_RE = re.compile(
    rf"(?P<code>{_INLINE_CODE_RE.pattern})|!\[(?P<label>{_LINK_LABEL})\]{_HEADING_TARGET}?"
)
_HEADING_LINK_RE = re.compile(
    rf"(?P<code>{_INLINE_CODE_RE.pattern})|\[(?P<label>{_LINK_LABEL})\]{_HEADING_TARGET}"
)
_HEADING_TAG_RE = re.compile(r"""</?[a-zA-Z][\w-]*(?:\s(?:[^<>"']|"[^"]*"|'[^']*')*)?/?>""")
_EMPHASIS_RE = re.compile(r"(?<![\w\\])(_{1,2})(?![_\s])(.+?)(?<![\s_])\1(?!\w)")
# Explicit anchors: attr_list "{#custom-id}", HTML id=/name= attributes,
# and footnote definitions "[^1]:" (rendered as #fn:1 by MkDocs/Python-Markdown).
_ATTR_ID_RE = re.compile(r"\{#([A-Za-z0-9_.:-]+)\}")
_FOOTNOTE_DEF_RE = re.compile(r"^\s{0,3}\[\^([^\]]+)\]:")

# Any URI scheme (mailto:, vscode:, doi:, ...) or protocol-relative //host
# destination can never be a repo file, so it is skipped like mailto today.
# http(s) is the exception: those stay external and are still checked.
_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.-]*:", re.IGNORECASE)
# A bare reference destination is not delimited by parentheses. A filename
# such as "(notes).md" is still a plain destination.
_REFERENCE_DEF_RE = re.compile(
    r"""^ {0,3}\[([^\]]+)\]:\s*(?:<([^>]+)>|((?!\(\S*\)(?=\s|$))\S+))"""
    r"""(?:\s+(?:"[^"]*"|'[^']*'|\([^)]*\)))?\s*$"""
)
_REFERENCE_USE_RE = re.compile(rf"!?(\[({_LINK_LABEL})\])(\[({_LINK_LABEL})\])?")


class _FenceTracker:
    """Follow fenced code blocks line by line, by the CommonMark rules."""

    def __init__(self) -> None:
        self._marker = ""

    def covers(self, line: str) -> bool:
        """Return whether a line belongs to a fenced block, its fence lines included."""
        match = _FENCE_RE.match(line)
        if not self._marker:
            if match:
                self._marker = match["marker"]
            return match is not None
        # Only the same character closes a fence, at least as often and with nothing after it.
        if match and match["marker"].startswith(self._marker) and not match["info"].strip():
            self._marker = ""
        return True

    @property
    def is_open(self) -> bool:
        """Return whether the next line continues a fenced block."""
        return bool(self._marker)


def _reference_label(label: str) -> str:
    return " ".join(label.split()).casefold()


def slugify_heading(heading: str, *, definitions: dict[str, str] | None = None) -> str:
    """Convert a heading to a GitHub-style slug, checking references when given a document."""

    def visible(match: re.Match[str]) -> str:
        if match["code"] or _escaped_opening_bracket(match.string, match.start()):
            return match[0]
        if not match["inline"] and definitions is not None:
            label = _reference_label(match["ref"] or match["label"])
            if label not in definitions:
                return match[0]
        # Keep the image's punctuation until after strip() so adjacent spaces survive.
        return "!" if match[0].startswith("!") else match["label"]

    text = _HEADING_IMAGE_RE.sub(visible, heading)
    text = _HEADING_LINK_RE.sub(visible, text)
    # Leave code spans literal, including any apparent tags, entities and underscores.
    parts = re.split(f"({_INLINE_CODE_RE.pattern})", text)
    for i in range(0, len(parts), 2):
        plain = _HEADING_TAG_RE.sub("", parts[i])
        parts[i] = html.unescape(_EMPHASIS_RE.sub(r"\2", plain))
    text = "".join(parts).strip().lower()
    # Keep word characters, spaces, and hyphens
    text = re.sub(r"[^\w\s-]", "", text)
    # Each space becomes a hyphen, as on GitHub: punctuation between
    # spaces leaves a double hyphen ("Tools & Utilities" -> "tools--utilities").
    # Keep spaces left by leading or trailing images ("Title ![CI](ci.svg)" -> "title-").
    return re.sub(r"\s", "-", text)


class _AnchorParser(HTMLParser):
    """Read actual HTML attributes, including multiple anchors on the same tag."""

    def __init__(self) -> None:
        super().__init__()
        self.anchors: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for key, value in attrs:
            if key in {"id", "name"} and value:
                self.anchors.add(value.lower())


def extract_anchors(markdown_text: str) -> set[str]:
    """Return heading slugs and explicit anchors in a Markdown document."""
    anchors: set[str] = set()
    html_lines: list[str] = []
    counts: dict[str, int] = {}
    fence = _FenceTracker()
    definitions = {}
    if "]:" in markdown_text:
        lines = _strip_html_comments(markdown_text).splitlines()
        definitions = _reference_definitions(_link_content_lines(lines))

    previous = ""
    for line in markdown_text.splitlines():
        if fence.covers(line):
            previous = ""
            continue

        anchors.update(match.group(1).lower() for match in _ATTR_ID_RE.finditer(line))
        html_lines.append(_INLINE_CODE_RE.sub("", line))
        footnote = _FOOTNOTE_DEF_RE.match(line)
        if footnote:
            anchors.add(f"fn:{footnote.group(1).lower()}")

        match = _HEADING_RE.match(line)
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

        count = counts.get(base, 0)
        slug = base if count == 0 else f"{base}-{count}"
        counts[base] = count + 1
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


def extract_links(file_path: Path, markdown_text: str) -> list[LinkRef]:
    """Extract links from Markdown text, skipping code blocks and HTML comments."""
    links: list[LinkRef] = []
    lines = list(_link_content_lines(_strip_html_comments(markdown_text).splitlines()))
    definitions = _reference_definitions(lines)

    for line_number, line in lines:
        cleaned = _INLINE_CODE_RE.sub("", line)
        raw_matches: list[tuple[int, str]] = []
        badge_spans: list[tuple[int, int]] = []
        for match in _BADGE_RE.finditer(cleaned):
            if _escaped_opening_bracket(cleaned, match.start()):
                continue
            badge_spans.append(match.span())
            raw_matches.append((match.start(), match.group(1).strip("<>")))
            raw_matches.append((match.start() + 1, match.group(2).strip("<>")))
        raw_matches.extend(
            (match.start(), (match.group(1) or match.group(2)).strip("<>"))
            for match in _MD_LINK_RE.finditer(cleaned)
            if not _escaped_opening_bracket(cleaned, match.start())
            and not any(start <= match.start() < end for start, end in badge_spans)
        )
        for pattern in (_HTML_LINK_RE, _HTML_IMAGE_RE):
            for match in pattern.finditer(cleaned):
                target = match.group(1) if match.group(1) is not None else match.group(2)
                raw_matches.append((match.start(), target.strip()))
        # Reference definitions are metadata, not link usages.
        if _REFERENCE_DEF_RE.match(cleaned):
            continue

        for reference in _REFERENCE_USE_RE.finditer(cleaned):
            if _escaped_opening_bracket(cleaned, reference.start()):
                continue
            # Inline links are already handled by _MD_LINK_RE.
            if reference.end() < len(cleaned) and cleaned[reference.end()] == "(":
                continue
            label_text = reference.group(4)
            if not label_text:
                label_text = reference.group(2)
            label = _reference_label(label_text)
            target = definitions.get(label)
            if target is not None:
                raw_matches.append((reference.start(), target))

        raw_matches.sort(key=lambda item: item[0])

        for _, raw_target in raw_matches:
            target = html.unescape(raw_target)
            is_external = target.lower().startswith(("http://", "https://"))
            if not target or target.startswith("//"):
                continue
            if not is_external and _SCHEME_RE.match(target):
                continue
            links.append(
                LinkRef(
                    source_file=file_path,
                    line_number=line_number,
                    target=target,
                    is_external=is_external,
                    raw_target=raw_target if raw_target != target else None,
                )
            )

    return links
