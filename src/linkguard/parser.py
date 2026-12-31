"""Markdown link and heading anchor extraction."""

import html
import re
import unicodedata
from collections.abc import Iterable, Iterator
from html.parser import HTMLParser
from pathlib import Path

from linkguard.models import LinkRef

# Backslash escapes ASCII punctuation or a space inside a destination.
_ESCAPE_CHAR = r"[!-/:-@\[-`{-~ ]"
_TITLE = r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\((?:\\.|[^()\\])*\))"""
# An angle-bracket destination ends at ">", even if it contains parentheses.
# For bare destinations, prefer one level of balanced parentheses and retain
# the original first-')' fallback when the closing delimiter is missing.
_DESTINATION = (
    rf"\((<[^<>\r\n]*>|(?!<)(?:(?:\\{_ESCAPE_CHAR}|[^()\s]|\((?:\\{_ESCAPE_CHAR}|[^()\s])*\))+"
    rf"|(?:\\{_ESCAPE_CHAR}|[^)\s])+))(?:\s+{_TITLE})?\)"
)
_LINK_LABEL = r"(?:\\.|[^\\\]])*"
_DESTINATION_RE = re.compile(_DESTINATION)
_INLINE_TOKEN_RE = re.compile(r"\\.|!?\[|\]|<(https?://[^\s<>]+)>", re.IGNORECASE)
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
_QUOTE_MARKER_RE = re.compile(r" {0,3}> ?")
_QUOTE_INDENT_RE = re.compile(r"^[ >\t]+")
# A comment that starts a line is an HTML block. Deeper indentation is code.
_COMMENT_BLOCK_RE = re.compile(r" {0,3}<!--")
# Inside these blocks "<!--" is plain text, up to the closing tag.
_RAW_TEXT_OPEN_RE = re.compile(r" {0,3}<(script|style|pre|textarea)(?=[\s>]|$)", re.IGNORECASE)
# CommonMark type-6 block tags may begin on an incomplete start-tag line.
# Other HTML tags require a complete tag on the first line (type 7).
_HTML_TAG_START_RE = re.compile(
    r" {0,3}<(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|"
    r"colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|"
    r"frame|frameset|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|"
    r"nav|noframes|ol|optgroup|option|p|param|search|section|summary|table|tbody|td|tfoot|"
    r"th|thead|title|tr|track|ul)(?=[\s>]|/>|$)",
    re.IGNORECASE,
)
_RAW_TEXT_CLOSE_RE = re.compile(r"</(?:script|style|pre|textarea)>", re.IGNORECASE)
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$")
_SETEXT_RE = re.compile(r"^\s{0,3}(=+|-+)\s*$")
# The info string after a backtick fence cannot hold a backtick: "```code```" is inline code.
# Colons fence code only in a MyST directive such as ":::{code-block}"; a bare ":::" can close it.
_FENCE_RE = re.compile(
    r"^\s*(?P<marker>`{3,}(?!.*`)|~{3,}|:{3,}(?=\s*(?:\{(?:source)?code[^}\s]*\}|$)))(?P<info>.*)$"
)
# A code span ends at the next run of as many backticks as it started with. Escapes and runs that
# open no span match too, without "span", so that a search never starts in the middle of one.
# Possessive, so a run without a partner is passed over once instead of once per character.
_INLINE_CODE_RE = re.compile(
    r"\\[\\`]|(?P<ticks>`++)"
    r"(?P<span>[^`]++(?:(?!(?P=ticks)(?!`))`++[^`]++)*+(?P=ticks)(?!`))?"
)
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
# MyST: "(label)=" on a line of its own, and the option ":name: label" of a directive, such as
# "```{figure} image.png" or ":::{note}". The options are the lines right after its opening.
_MYST_TARGET_RE = re.compile(r"^\s*\((?P<label>.+)\)=\s*$")
_MYST_DIRECTIVE_RE = re.compile(
    r"^\s*(?:`{3,}+(?!.*`)|~{3,}|:{3,})\s*\{(?P<name>[a-zA-Z][\w:+.-]*)\}"
)
_MYST_OPTION_RE = re.compile(
    r"""^\s*:(?!::)(?:name:\s*(?P<quote>["']?)(?P<label>\S.*?)(?P=quote)\s*$)?"""
)

# mdBook: {{#include file.rs:2:10}}, or a quoted path. The range or anchor after it is not checked.
_MDBOOK_INCLUDE_RE = re.compile(
    r"""\{\{\s*#(?:include|rustdoc_include|playground)\s+"""
    r"""(?:"(?P<quoted>(?:\\.|[^"\\{}])++)"|(?P<path>[^\s:"{}][^\s:{}]*+))[^{}]*\}\}"""
)
# MkDocs snippets: --8<-- "file.md:2:10", or paths on lines of their own between two bare markers.
_SNIPPET_RE = re.compile(
    r"""^[ \t]*-+8<-+(?:[ \t]+(?P<quote>["'])(?P<path>(?:(?!(?P=quote)).)+)(?P=quote))?$"""
)
_SNIPPET_SECTION_RE = re.compile(r"[a-zA-Z][-_0-9a-zA-Z]*")

# MDX: an import or export at the start of a line, and what a brace inside JavaScript can't open
# or close: a comment, a string or a regular expression, which follows an operator where a division
# can't. An apostrophe in the text of a tag has no partner on its line. The limits keep a slash or
# bracket without a partner from reading the rest of a long line again each.
_MDX_ESM_RE = re.compile(r"(?:import|export)\b(?=[ \t{*\"'])")
_MDX_HEADING_RE = re.compile(r"[ \t]{4,}#{1,6}[ \t]")
_MDX_HEADING_ID_RE = re.compile(
    r"\{[ \t]*(?:/\*[ \t]*#([A-Za-z0-9_.:-]+)[ \t]*\*/|#([A-Za-z0-9_.:-]+))[ \t]*\}"
)
_JAVASCRIPT_RE = re.compile(
    r"""/\*(?:(?!\*/).)*+(?:\*/)?|(?<!:)//[^\n]*|"(?:\\.|[^"\\\n])*+"|'(?:\\.|[^'\\\n])*+'|\\["'\\]"""
    r"""|(?:(?<=[({\[,;=:!&|?])|(?<==>)|(?<=\breturn))\s*+"""
    r"""/(?!\*)(?:\\.|\[(?:\\.|[^\]\\\n]){0,200}+\]|[^/\\\[\n]){1,200}+/"""
    r"""|(?P<open>[{(\[])|(?P<close>[})\]])|(?P<tick>`)|(?P<blank>\n(?=[ \t]*(?:\n|\Z)))""",
    re.DOTALL,
)
_TEMPLATE_RE = re.compile(r"\\.|(?P<tick>`)|(?P<open>\$\{)", re.DOTALL)
# What starts a code span, an expression or a tag, and an escape or an attribute, where a brace is
# text. The names are those that _HTML_LINK_RE and _HTML_IMAGE_RE read.
_MDX_TOKEN_RE = re.compile(
    r"\\.|(?:(?<=\s)(?P<name>href|src)\s*+)?=|`++|\{|<(?:(?P<tag>a|img)(?=\s)|(?=[a-zA-Z]))|>"
)
_ATTRIBUTE_TEXT = str.maketrans({"[": "&#91;", "<": "&#60;", "=": "&#61;"})
_MDX_QUOTE_RE = re.compile(r"""\s*+(["'])""")
_BLANK_LINE_RE = re.compile(r"^[ \t]*(?:\n|\Z)", re.MULTILINE)
# A page with a brace that never closes doesn't compile. The limit keeps thousands of them from
# reading the rest of the page again each.
_MAX_UNCLOSED = 20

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


# The letters that docutils spells out in an id. Others lose their accent or are left out.
_DOCUTILS_LETTERS = str.maketrans(
    "øđħıłŧƀƃƈƌƒƙƚƞƥƫƭƴƶǥȥȴȵȶȷȼȿɀɇɉɋɍɏ", "odhiltbbcdfklnpttyzgzlntjcszejqry"
) | str.maketrans({"ß": "sz", "æ": "ae", "œ": "oe", "ȸ": "db", "ȹ": "qp"})

# A real page nests a few directives. The limit keeps thousands of open ones from being read
# again at each level.
_MAX_DIRECTIVE_DEPTH = 20


# What can hold a fence four spaces in without a blank line: MkDocs admonitions and tabs,
# definitions, footnotes, HTML and quotes.
_FENCE_HOLDER_RE = re.compile(r" {0,3}(?:!!!|\?\?\?|===[!+]? |: |\[\^[^\]]+\]:|[<>])")


def _indent(line: str) -> int:
    text = line.expandtabs(4)
    return len(text) - len(text.lstrip(" "))


def _blank_before(line: str, content: int) -> str:
    """Replace the list markers before the content of a line with spaces."""
    return " " * content + line[content:]


def _dedent(line: str, columns: int) -> str:
    """Take up to that many columns of the indentation off a line."""
    text = line.lstrip(" \t")
    return " " * max(_indent(line) - columns, 0) + text if columns else line


def _fence_opening(line: str, container: int = 0) -> re.Match[str] | None:
    """Match the line that opens a fence. Four spaces into its container a colon fence is code."""
    match = _FENCE_RE.match(line)
    if match and match["marker"][0] == ":":
        if not match["info"].strip() or _indent(line) - container >= 4:
            return None
    return match


def _item_content(line: str, marker: re.Match[str]) -> int:
    """Return the content indentation of the list item that a marker opens."""
    text = marker.start() + len(marker[0].rstrip())
    empty = not line[marker.end() :].strip()
    # More than four spaces are one space and indented code.
    return text + 1 if empty or marker.end() - text > 4 else marker.end()


def _interrupts_paragraph(line: str, marker: re.Match[str]) -> bool:
    """Empty items and ordered lists starting other than 1 cannot interrupt a paragraph."""
    token = marker[0].strip()
    return bool(line[marker.end() :].strip()) and (token in "-+*" or int(token[:-1]) == 1)


def _continues_paragraph(content: str, paragraph: bool) -> bool:
    """Return whether a line is paragraph text, given whether the line above it is."""
    return (paragraph or _indent(content) < 4) and not (
        _HEADING_RE.match(content)
        or _THEMATIC_BREAK_RE.match(content)
        or _SETEXT_RE.match(content)
        or _REFERENCE_DEF_RE.match(content)
    )


def _is_plain_text(content: str, above: bool | None) -> bool:
    """Return whether no fence can open four spaces in below a line, given the same of the
    paragraph above it, if there is one."""
    if _FENCE_HOLDER_RE.match(content):
        return False
    return _indent(content) < 4 if above is None else above


def _open_list_items(line: str, container: int, list_indents: list[int], paragraph: bool) -> int:
    """Add the list items that a line opens, and return the indentation of its content."""
    breaks = _thematic_suffix_range(line) or (0, -1)
    while (
        (marker := _ANCHOR_LIST_MARKER_RE.match(line, container))
        and len(marker[1]) < 4
        and not breaks[0] <= container + len(marker[1]) <= breaks[1]
        and (not paragraph or _interrupts_paragraph(line, marker))
    ):
        container = _item_content(line, marker)
        list_indents.append(container)
        paragraph = False
    return container


class _ListItems:
    """Follow the open list items line by line, with the paragraph that a line may continue."""

    def __init__(self) -> None:
        self._indents: list[int] = []
        # The paragraph is in a quote or in a list item that was left. Any list item can follow it.
        self._inner_paragraph = False
        self._quote = _QuoteInItem()
        self._empty = False
        self._plain = False
        self.paragraph = False
        # The line is less indented than its item, but goes on with the item's paragraph.
        self.lazy = False

    @property
    def content(self) -> int:
        """Return the content indentation of the innermost open item."""
        return self._indents[-1] if self._indents else 0

    def continues_plain_text(self, line: str) -> bool:
        """Return whether a line is too deep to open a fence below the paragraph's text."""
        return self.paragraph and self._plain and _indent(line) - self.content >= 4

    def leave(self, line: str) -> int:
        """Close the items that a line is outside of, and return the content indentation left."""
        self._empty = self.lazy = False
        text = line.expandtabs(4)
        while self._indents and _indent(line) < self._indents[-1]:
            parent = self._indents[-2] if len(self._indents) > 1 else 0
            if self.paragraph and not _anchor_block_start(text[min(parent, _indent(line)) :]):
                self.lazy = True
                break
            self._indents.pop()
            self._inner_paragraph = self.paragraph
        if not _QUOTE_MARKER_RE.match(text, self.content):
            self._quote = _QuoteInItem()
        return self.content

    def enter(self, line: str) -> int:
        """Open the items whose markers are on a line, and return its content indentation."""
        outer = self.content
        interrupts = self.paragraph and not self._inner_paragraph
        container = _open_list_items(line, outer, self._indents, interrupts)
        if container > outer:
            self.paragraph = self._inner_paragraph = False
            self._empty = not line[container:].strip()
        return container

    def skip_blank(self) -> None:
        """End the paragraph, and the innermost item if nothing followed its marker."""
        if self._empty:
            self._indents.pop()
        self._empty = self.paragraph = self._inner_paragraph = False
        self._quote = _QuoteInItem()

    def read(self, content: str) -> None:
        """Note whether the paragraph starts, goes on or ends with the content of a line."""
        if _COMMENT_BLOCK_RE.match(content):
            content = ""
        self._plain = _is_plain_text(content, self._plain if self.paragraph else None)
        text = self._quote.text(content)
        quoted = text != content
        above = self._inner_paragraph if quoted else self.paragraph
        self.paragraph = bool(text.strip()) and _continues_paragraph(text, above)
        self._inner_paragraph = self.paragraph and (self._inner_paragraph or quoted)


class _FenceTracker:
    """Follow fenced code blocks line by line, by the CommonMark rules."""

    def __init__(self) -> None:
        self._marker = ""
        self._indent = 0

    def covers(self, line: str, container: int = 0) -> bool:
        """Return whether a line belongs to a fenced block, its fence lines included."""
        if not self._marker:
            opening = _fence_opening(line, container)
            self._marker = opening["marker"] if opening else ""
            # Four spaces open a fence in a MkDocs admonition, which is no container here.
            self._indent = _indent(line) if _indent(line) - container >= 4 else container
            return self.is_open
        match = _FENCE_RE.match(line)
        # Only the same character closes a fence, at least as often and with nothing after it.
        if (
            match
            and match["marker"].startswith(self._marker)
            and not match["info"].strip()
            and _indent(line) - self._indent < 4
        ):
            self._marker = ""
        return True

    def left_by(self, line: str, container: int) -> bool:
        """Return whether a line leaves the list item that holds an open fence."""
        return self.is_open and container > 0 and bool(line.strip()) and _indent(line) < container

    @property
    def is_open(self) -> bool:
        """Return whether the next line continues a fenced block."""
        return bool(self._marker)


class _QuoteInItem:
    """Follow a quote in a list item, to tell its paragraphs from its fenced code."""

    def __init__(self) -> None:
        self._fence = _FenceTracker()
        self._fence_depth = 0

    def text(self, content: str) -> str:
        """Return a line without its quote markers. A line of fenced code has no text."""
        end = depth = 0
        while (not self._fence.is_open or depth < self._fence_depth) and (
            marker := _QUOTE_MARKER_RE.match(content, end)
        ):
            end = marker.end()
            depth += 1
        if not self._fence.is_open:
            self._fence_depth = depth
        elif depth < self._fence_depth:
            self._fence = _FenceTracker()
        if not end:
            return content
        return "" if self._fence.covers(content[end:]) else content[end:]


def _reference_label(label: str) -> str:
    return " ".join(label.split()).casefold()


def _split_code_spans(text: str) -> list[str]:
    """Split into plain text and code spans, which take turns. The first part is plain text."""
    parts = []
    end = 0
    for match in _INLINE_CODE_RE.finditer(text):
        if match["span"]:
            parts += [text[end : match.start()], match[0]]
            end = match.end()
    return [*parts, text[end:]]


def _without_code_spans(text: str) -> str:
    """Remove code spans but keep their line breaks."""
    parts = _split_code_spans(text)
    parts[1::2] = ["\n" * code.count("\n") for code in parts[1::2]]
    return "".join(parts)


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
    parts = _split_code_spans(text)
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


def _blank_frontmatter(markdown_text: str) -> str:
    """Empty the lines of a leading YAML block, so that line numbers stay the same."""
    lines = markdown_text.splitlines()
    # A --- with a blank line below is a thematic break, as in Pandoc.
    if len(lines) < 2 or lines[0].lstrip("\ufeff").rstrip() != "---" or not lines[1].strip():
        return markdown_text
    for index, line in enumerate(lines[1:], start=1):
        if line.rstrip() in ("---", "..."):
            return "\n".join([""] * (index + 1) + lines[index + 1 :])
    return markdown_text


def _javascript_end(text: str, start: int, *, statement: bool, tries: int) -> int | None:
    """Return where an MDX expression, or the import or export at start, ends, if it does.

    A statement goes on to the first blank line outside its brackets.
    """
    if tries >= _MAX_UNCLOSED:
        return None
    depth = 0
    in_template = False
    # The depth around each ${ that is open. Its template goes on after the brace that closes it.
    outer: list[int] = []
    # Where the outermost template started, with the depth there: one that never ends is no
    # template, but a backtick in the text of a tag.
    template: tuple[int, int] | None = None
    ticks = True
    position = start
    while True:
        token = (_TEMPLATE_RE if in_template else _JAVASCRIPT_RE).search(text, position)
        if not token:
            if template is None:
                return len(text) if statement and depth <= 0 else None
            position, depth = template
            in_template = ticks = False
            outer = []
            template = None
            continue
        position = token.end()
        kind = token.lastgroup
        if kind == "tick" and ticks:
            in_template = not in_template
            if not outer:
                template = (position, depth) if in_template else None
        elif kind == "open":
            if in_template:
                outer.append(depth)
                in_template = False
            depth += 1
        elif kind == "close":
            depth -= 1
            if outer and depth == outer[-1]:
                outer.pop()
                in_template = True
            elif depth == 0 and not statement:
                return position
        elif kind == "blank" and depth <= 0 and statement:
            return token.start()


def _quote_depth(line: str) -> int:
    return line[: len(line) - len(line.lstrip("> \t"))].count(">")


def without_mdx_code(markdown_text: str) -> str:
    """Return an MDX page as Markdown, without what it runs as JavaScript.

    That is an import, an export and an expression in braces, comments included. The explicit id
    of a heading stays, as "{#id}", and every line keeps its number.
    """
    text = "\n".join(_blank_frontmatter(markdown_text).splitlines())
    fence = _FenceTracker()
    items = _ListItems()
    quote = _QuoteInItem()
    result: list[str] = []
    position = line_end = paragraph_end = unclosed = extra = margin = 0
    after_blank = True
    in_heading = in_tag = False
    link_name = ""
    while position < len(text):
        if position >= line_end:
            line_end = text.find("\n", position) + 1 or len(text)
            in_heading = False
        if position == 0 or text[position - 1] == "\n":
            line = text[position:line_end]
            if fence.left_by(line, items.content):
                fence = _FenceTracker()
            if not fence.is_open and after_blank and _MDX_ESM_RE.match(line):
                end = _javascript_end(text, position, statement=True, tries=unclosed)
                if end is None:
                    unclosed += 1
                    blank = _BLANK_LINE_RE.search(text, position)
                    end = blank.start() if blank else len(text)
                result.append("\n" * text.count("\n", position, end))
                position = end
                continue
            container = items.content
            content = line
            if fence.is_open:
                content = line = _dedent(line, extra)
            elif not line.strip():
                after_blank = True
                items.skip_blank()
            else:
                after_blank = False
                # MDX has no indented code, so that the content of a tag can be indented. Markdown
                # would take that for code, so these lines move left together, up to the text of
                # the list item that holds them.
                indent = _indent(line)
                if _MDX_HEADING_RE.match(line):
                    # extract_anchors finds no heading this far in a list item, so the item ends.
                    items = _ListItems()
                    margin = 0
                    extra = indent
                extra = min(extra, indent - margin) if indent >= margin else 0
                depth = indent - extra - items.leave(_dedent(line, extra))
                if depth >= 4:
                    margin = margin if extra else items.content
                    extra += depth
                content = line = _dedent(line, extra)
                if not items.lazy:
                    expanded = line.expandtabs(4)
                    container = items.enter(expanded)
                    content = _blank_before(expanded, container)
            if not items.lazy and fence.covers(content, container):
                items.read("")
                result.append(line)
                position = line_end
                continue
            if content.strip() and not items.lazy:
                items.read(content[container:])
            unquoted = quote.text(content[container:])
            if content.strip() and not unquoted.strip():
                # Code in a fence of the quote, which extract_links would read, or an empty line.
                result.append("\n" * line.count("\n"))
                position = line_end
                continue
            next_line = text[line_end : text.find("\n", line_end) + 1 or len(text)]
            in_heading = bool(
                _HEADING_RE.match(unquoted)
                or (
                    _SETEXT_RE.match(next_line.lstrip("> \t"))
                    and _quote_depth(next_line) == _quote_depth(content[container:])
                )
            )
            start = len(line) - len(line.lstrip(" \t"))
            result.append(line[:start])
            position = line_end - len(line) + start
        if position >= paragraph_end:
            blank = _BLANK_LINE_RE.search(text, position)
            paragraph_end = blank.start() if blank else len(text)
            in_tag = False
        token = _MDX_TOKEN_RE.search(text, position, line_end)
        start = token.start() if token else line_end
        result.append(text[position:start])
        position = start
        if not token:
            continue
        end = token.end()
        kept = token[0]
        if token[0].startswith("`") and (code := _INLINE_CODE_RE.match(text, start, paragraph_end)):
            end = code.end()
            kept = code[0]
        elif token[0].startswith(("<", ">")):
            in_tag = token[0] != ">"
            link_name = {"a": "href", "img": "src"}.get(token["tag"], "")
        elif token[0].endswith("="):
            opening = _MDX_QUOTE_RE.match(text, end, paragraph_end) if in_tag else None
            close = text.find(opening[1], opening.end(), paragraph_end) + 1 if opening else 0
            if close:
                end = close
                kept = text[start:end]
                if not token["name"] or token["name"] != link_name:
                    # The text of an attribute holds no link, in Markdown or in HTML.
                    kept = token[0] + text[start + len(token[0]) : end].translate(_ATTRIBUTE_TEXT)
        elif in_heading and (heading_id := _MDX_HEADING_ID_RE.match(text, start)):
            end = heading_id.end()
            kept = f"{{#{heading_id[1] or heading_id[2]}}}"
        elif token[0] == "{":
            close = _javascript_end(text, start, statement=False, tries=unclosed)
            if close is None:
                unclosed += 1
            else:
                end = close
                kept = "\n" * text.count("\n", start, end)
        result.append(kept)
        position = end
    return "".join(result)


class _AnchorParser(HTMLParser):
    """Read actual HTML attributes, including multiple anchors on the same tag."""

    def __init__(self) -> None:
        super().__init__()
        self.anchors: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for key, value in attrs:
            if key in {"id", "name"} and value:
                self.anchors.add(value.lower())


def _tag_quote(text: str, quote: str = "") -> str | None:
    """Track a start tag across lines; None means the unquoted closing > was seen."""
    for char in text:
        if quote:
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char == ">":
            return None
    return quote


def _anchor_lines(
    lines: Iterable[str], directive_bodies: list[list[str]]
) -> Iterator[tuple[str, str | None]]:
    """Yield raw lines and their blockquote content; blank fenced lines separate headings.

    Content is None for raw HTML, where only HTML anchors count, and blank for MyST markup
    in indented code.
    The body of each fenced MyST directive is added to directive_bodies: all of it where it is
    Markdown, and only the options of a code directive.
    """
    fence = _FenceTracker()
    fence_depth = 0
    directive: re.Match[str] | None = None
    directive_indent = 0
    comment_depth: int | None = None
    raw_depth: int | None = None
    raw_indent = 0
    list_indents: dict[int, list[int]] = {}
    paragraphs: set[int] = set()
    plain: dict[int, bool] = {}
    reference_only: set[int] = set()
    empty_items: dict[int, int] = {}
    quote: _QuoteInItem | None = None
    attribute_quote: str | None = None
    attribute_depth = 0
    attribute_indent = 0
    for line in lines:
        # Keep each prefix boundary: '>' inside an open fence is code, not another quote.
        # Expand only indentation, not a tab within the heading text itself.
        quoted = line
        if "\t" in line and ">" in line:
            quoted = _QUOTE_INDENT_RE.sub(lambda m: m[0].expandtabs(4), line)
        offsets = [0]
        while marker := _QUOTE_MARKER_RE.match(quoted, offsets[-1]):
            offsets.append(marker.end())
        depth = len(offsets) - 1
        # Only a line that is read to its end goes on with the quote above it.
        quote_above, quote = quote, None
        relative = quoted[offsets[-1] :].expandtabs(4)
        indent = len(relative) - len(relative.lstrip(" "))
        for previous_depth in list(list_indents):
            if previous_depth > depth:
                del list_indents[previous_depth]
                paragraphs.discard(previous_depth)
                reference_only.discard(previous_depth)
                empty_items.pop(previous_depth, None)
        if attribute_quote is not None and depth >= attribute_depth:
            attribute_line = quoted[offsets[attribute_depth] :].expandtabs(4)
            attribute_line_indent = len(attribute_line) - len(attribute_line.lstrip(" "))
            if (
                attribute_line.strip()
                and attribute_line_indent >= attribute_indent
                and (
                    attribute_quote or not _COMMENT_BLOCK_RE.match(attribute_line, attribute_indent)
                )
            ):
                attribute_quote = _tag_quote(attribute_line, attribute_quote)
                yield line, None
                continue
        attribute_quote = None
        if comment_depth is not None and depth >= comment_depth:
            # Nothing in a comment block renders, so fences there never open.
            _, closed, rest = line.partition("-->")
            if closed:
                comment_depth = None
            # HTML after the closing delimiter still renders, but is not Markdown.
            yield rest, None
            continue
        comment_depth = None
        if raw_depth is not None and depth >= raw_depth:
            raw_line = quoted[offsets[raw_depth] :].expandtabs(4)
            raw_line_indent = len(raw_line) - len(raw_line.lstrip(" "))
            if not raw_line.strip() or raw_line_indent >= raw_indent:
                if _RAW_TEXT_CLOSE_RE.search(line):
                    raw_depth = None
                yield line, None
                continue
        raw_depth = None
        container = (list_indents.get(fence_depth) or [0])[-1]
        if fence.is_open and (
            depth < fence_depth or fence.left_by(quoted[offsets[fence_depth] :], container)
        ):
            # Leaving the quote or the list item also ends any still-open fence inside it.
            fence = _FenceTracker()
        # Prune exited list containers before a new fence or blockquote can
        # return early. Lines inside an already-open literal block are not
        # list markers or container transitions.
        exited = False
        lazy = False
        if not fence.is_open:
            fence_depth = depth
            # Only active state needs inspection. Quote prefixes before the
            # deepest level are short slices, not the entire remaining line.
            for level in sorted(list_indents.keys() | paragraphs):
                if level > depth:
                    continue
                part = relative if level == depth else quoted[offsets[level] : offsets[level + 1]]
                if not part.strip():
                    if level in empty_items:
                        stack = list_indents.get(level, [])
                        if stack and stack[-1] == empty_items[level]:
                            stack.pop()
                        del empty_items[level]
                    continue
                empty_items.pop(level, None)
                part_indent = len(part) - len(part.lstrip(" "))
                stack = list_indents.get(level, [])
                while stack and part_indent < stack[-1]:
                    # Unindented paragraph continuation is lazy inside a list.
                    # A new block, including another list item, ends it.
                    parent = stack[-2] if len(stack) > 1 else 0
                    block = part[parent:] if part_indent >= parent else part
                    if level == depth and level in paragraphs and not _anchor_block_start(block):
                        lazy = True
                        break
                    stack.pop()
                    if level == depth:
                        exited = True
                if level < depth:
                    paragraphs.discard(level)
                    reference_only.discard(level)
        candidate = quoted[offsets[fence_depth] :]
        was_open = fence.is_open
        container = (list_indents.get(fence_depth) or [0])[-1]
        continues = depth in paragraphs and plain.get(depth) and indent - container >= 4
        if (fence_depth and candidate.startswith("    ")) or (continues and not was_open):
            covered = was_open
        else:
            covered = fence.covers(candidate, container)
        if covered:
            paragraphs.discard(depth)
            reference_only.discard(depth)
            text = candidate.expandtabs(4)
            if not was_open:
                directive = _MYST_DIRECTIVE_RE.match(text)
                directive_indent = len(text) - len(text.lstrip(" "))
                if directive and directive_indent - container < 4:
                    directive_bodies.append([])
                else:
                    directive = None
            elif directive and fence.is_open:
                body_line = text[min(directive_indent, len(text) - len(text.lstrip(" "))) :]
                if directive["name"].startswith(("code", "sourcecode")) and not (
                    _MYST_OPTION_RE.match(body_line)
                ):
                    directive = None
                else:
                    directive_bodies[-1].append(body_line)
            yield "", ""
            continue
        indents = list_indents.setdefault(depth, [])
        if lazy:
            reference_only.discard(depth)
            yield line, quoted[offsets[-1] :] if depth else line
            continue
        text_end = len(relative.rstrip())
        outer = len(indents)
        if text_end:
            container = indents[-1] if indents else 0
            thematic_range = _thematic_suffix_range(relative)
            while (
                (marker := _ANCHOR_LIST_MARKER_RE.match(relative, container))
                and len(marker[1]) < 4
                and (
                    thematic_range is None
                    or not thematic_range[0] <= container + len(marker[1]) <= thematic_range[1]
                )
            ):
                # Leaving a list item has ended its paragraph.
                if (
                    depth in paragraphs
                    and not exited
                    and not _interrupts_paragraph(relative, marker)
                ):
                    break
                container = _item_content(relative, marker)
                indents.append(container)
                if marker.end() >= text_end:
                    empty_items[depth] = container
                paragraphs.discard(depth)
                reference_only.discard(depth)
        container = indents[-1] if indents else 0
        if len(indents) > outer and _indent(relative[container:]) >= 4:
            yield "", ""
            continue
        if len(indents) > outer and fence.covers(_blank_before(relative, container), container):
            directive = _MYST_DIRECTIVE_RE.match(relative[container:])
            directive_indent = container
            if directive:
                directive_bodies.append([])
            yield "", ""
            continue
        opening = _RAW_TEXT_OPEN_RE.match(relative, container)
        if opening and not _RAW_TEXT_CLOSE_RE.search(relative, opening.end()):
            raw_depth = depth
            raw_indent = container
        content = relative[container:]
        myst = _MYST_TARGET_RE.match(content) or _MYST_DIRECTIVE_RE.match(content)
        text = content
        if _QUOTE_MARKER_RE.match(content):
            quote = quote_above or _QuoteInItem()
            text = quote.text(content)
        if (
            not text.strip()
            or opening
            or _HTML_TAG_START_RE.match(text)
            or _COMMENT_BLOCK_RE.match(text)
            or _HEADING_RE.match(text)
            # A reference-only paragraph has no text for a setext underline.
            or (_SETEXT_RE.match(text) and depth in paragraphs and depth not in reference_only)
            or _THEMATIC_BREAK_RE.match(text)
        ):
            paragraphs.discard(depth)
            reference_only.discard(depth)
        elif indent - container < 4 or depth in paragraphs:
            if _REFERENCE_DEF_RE.match(text) and (
                depth not in paragraphs or depth in reference_only
            ):
                reference_only.add(depth)
            else:
                reference_only.discard(depth)
            plain[depth] = _is_plain_text(content, plain[depth] if depth in paragraphs else None)
            paragraphs.add(depth)
        tag = _HTML_TAG_START_RE.match(relative, container)
        if (
            raw_depth is None
            and tag
            and (attribute_quote := _tag_quote(relative[tag.end() :])) is not None
        ):
            attribute_depth = depth
            attribute_indent = container
            yield line, None
            continue
        start = _COMMENT_BLOCK_RE.match(quoted, offsets[-1])
        if start and "-->" not in quoted[start.end() - 2 :]:
            comment_depth = depth
            yield "", ""
            continue
        if myst:
            # Four spaces into its container this is code, or the paragraph above goes on.
            yield line, content if indent - container < 4 else ""
            continue
        yield line, quoted[offsets[-1] :] if depth else line


def _myst_anchors(content: str, in_options: bool) -> tuple[set[str], bool]:
    """Return the anchors that a line declares, and whether the next line can be an option.

    A label can be linked by its name and by the id that docutils makes of it for the page.
    """
    option = _MYST_OPTION_RE.match(content) if in_options else None
    match = option or _MYST_TARGET_RE.match(content)
    label = match["label"].strip().lower() if match and match["label"] else ""
    plain = label.translate(_DOCUTILS_LETTERS)
    plain = unicodedata.normalize("NFKD", plain).encode("ascii", "ignore").decode()
    html_id = re.sub(r"^[-0-9]+|-+$", "", re.sub(r"[^a-z0-9]+", "-", plain))
    return {label, html_id} - {""}, bool(option or _MYST_DIRECTIVE_RE.match(content))


def extract_anchors(markdown_text: str) -> set[str]:
    """Return heading slugs and explicit anchors in a Markdown document."""
    markdown_text = _blank_frontmatter(markdown_text)
    anchors: set[str] = set()
    html_lines: list[str] = []
    next_suffix: dict[str, int] = {}
    definitions = {}
    if "]:" in markdown_text:
        lines = _strip_html_comments(markdown_text).splitlines()
        definitions = _reference_definitions(_link_content_lines(lines))

    previous = ""
    in_options = False
    directive_bodies: list[list[str]] = []
    for line, content in _anchor_lines(markdown_text.splitlines(), directive_bodies):
        if content is None:
            html_lines.append(line)
            previous = ""
            in_options = False
            continue
        labels, in_options = _myst_anchors(content, in_options)
        if labels:
            anchors |= labels
            previous = ""
            continue
        anchors.update(match.group(1).lower() for match in _ATTR_ID_RE.finditer(line))
        html_lines.append(_without_code_spans(line))
        footnote = _FOOTNOTE_DEF_RE.match(line)
        if footnote:
            anchors.add(f"fn:{footnote.group(1).lower()}")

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

    for _ in range(_MAX_DIRECTIVE_DEPTH):
        nested: list[list[str]] = []
        for body in directive_bodies:
            in_options = True
            for _, content in _anchor_lines(body, nested):
                labels, in_options = _myst_anchors(content or "", in_options)
                anchors |= labels
        directive_bodies = nested
    return anchors


def _strip_html_comments(markdown_text: str) -> str:
    """Remove HTML comments outside fenced/inline code while preserving line numbers."""
    out_lines: list[str] = []
    fence = _FenceTracker()
    in_comment = False
    items = _ListItems()

    for line in markdown_text.splitlines():
        if fence.left_by(line, items.content):
            fence = _FenceTracker()
        container = items.content
        if not in_comment:
            content = line
            code = False
            if not fence.is_open and not line.strip():
                items.skip_blank()
            elif not fence.is_open:
                expanded = line.expandtabs(4)
                outer = items.leave(line)
                if not items.lazy:
                    container = items.enter(expanded)
                    content = _blank_before(expanded, container)
                code = (
                    items.lazy
                    or items.continues_plain_text(line)
                    or container > outer
                    and _indent(expanded[container:]) >= 4
                )
            if not code and fence.covers(content, container):
                items.read("")
                out_lines.append(line)
                continue

        # Behind the end of a comment, the line stays as far in its list item as it was.
        result = [" " * min(_indent(line), container)] if in_comment else []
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
                code = _INLINE_CODE_RE.match(line, i)
                if code:
                    result.append(code[0])
                    i = code.end()
                    continue
                if line.startswith("<!--", i):
                    in_comment = True
                    i += 4
                else:
                    result.append(line[i])
                    i += 1

        stripped = "".join(result)
        if stripped != line and (opening := _fence_opening(stripped.expandtabs(4)[container:])):
            # A comment stood before these characters, so they open no fence.
            marker = opening["marker"]
            stripped = stripped.replace(marker, _EMPTY_COMMENT + marker, 1)
        out_lines.append(stripped)
        if line.strip() and not items.lazy:
            content = out_lines[-1].expandtabs(4)[container:]
            items.read(content)
            if out_lines[-1] != line and not content.strip():
                out_lines[-1] += _EMPTY_COMMENT

    return "\n".join(out_lines)


# What a comment leaves on a line of its own, where a blank line could end a list item.
_EMPTY_COMMENT = "<!---->"
_LIST_MARKER_RE = re.compile(r"^( *)(?:[-+*]|[0-9]{1,9}[.)]) +")
_ANCHOR_LIST_MARKER_RE = re.compile(r"( *)(?:[-+*]|[0-9]{1,9}[.)])(?: +|$)")
_THEMATIC_BREAK_RE = re.compile(r"^ {0,3}(?:(?:\* *){3,}|(?:- *){3,}|(?:_ *){3,})$")
# The row below a table's header, such as "| --- | :-: |". The outer pipes are optional.
_TABLE_DELIMITER_RE = re.compile(r"^\|?(?: *:?-+:? *\|)+(?: *:?-+:?)? *$")


def _thematic_suffix_range(line: str) -> tuple[int, int] | None:
    """Return the first and last eligible thematic markers of a line suffix."""
    end = len(line.rstrip(" "))
    if not end or line[end - 1] not in "-*_":
        return None
    token = line[end - 1]
    count = 0
    first = last = None
    for index in range(end - 1, -1, -1):
        char = line[index]
        if char == token:
            count += 1
            if count == 3:
                last = index
            if count >= 3:
                first = index
        elif char != " ":
            break
    if first is None or last is None:
        return None
    return first, last


def _anchor_block_start(content: str) -> bool:
    """Whether a dedented line starts a block rather than lazy paragraph text."""
    return bool(
        _HEADING_RE.match(content)
        or _THEMATIC_BREAK_RE.match(content)
        or _fence_opening(content)
        or _QUOTE_MARKER_RE.match(content)
        or _RAW_TEXT_OPEN_RE.match(content)
        or _HTML_TAG_START_RE.match(content)
        or _COMMENT_BLOCK_RE.match(content)
        or _ANCHOR_LIST_MARKER_RE.match(content)
    )


def _link_content_lines(lines: list[str]) -> Iterator[tuple[int, str]]:
    """Skip fenced and indented code while retaining source line numbers.

    Indented code cannot interrupt a paragraph. In a list, four spaces are
    measured from the item's content indentation rather than the document.
    """
    fence = _FenceTracker()
    items = _ListItems()
    for number, line in enumerate(lines, start=1):
        if fence.is_open and not fence.left_by(line, items.content):
            fence.covers(line)
            continue
        if fence.is_open:
            fence = _FenceTracker()
        if not line.strip():
            items.skip_blank()
            continue
        expanded = line.expandtabs(4)
        container = items.leave(line)
        if items.lazy:
            yield number, line
            continue
        if _indent(line) - container >= 4 and not items.paragraph:
            continue
        if not items.continues_plain_text(line) and fence.covers(
            _blank_before(expanded, container), container
        ):
            items.read("")
            continue
        item = items.enter(expanded)
        content = expanded[item:]
        if item > container and (
            _indent(content) >= 4 or fence.covers(_blank_before(expanded, item), item)
        ):
            continue
        if content.strip() == _EMPTY_COMMENT:
            items.read("")
            continue
        items.read(content)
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
        cleaned = _without_code_spans(line)
        definition = _REFERENCE_DEF_RE.match(cleaned)
        if definition:
            label = _reference_label(definition.group(1))
            target = (definition.group(2) or definition.group(3)).strip()
            definitions[label] = target
    return definitions


def _starts_table(row: str, below: str) -> bool:
    """Whether `row` is a table header: the row below it has a delimiter for each of its cells."""

    def columns(text: str) -> int:
        return len(re.findall(r"(?<!\\)\|", text.strip().removeprefix("|").removesuffix("|")))

    return _TABLE_DELIMITER_RE.match(below) is not None and columns(row) == columns(below)


def _inline_lines(lines: list[tuple[int, str]]) -> Iterator[tuple[int, str, bool]]:
    """Strip code spans within each paragraph, preserving the original line numbers.

    A table row is a paragraph of its own, because nothing in it runs on to the next row.
    """
    paragraph: list[str] = []
    first = 0
    in_table = False

    def flush() -> Iterator[tuple[int, str, bool]]:
        text = _without_code_spans("\n".join(paragraph))
        for offset, cleaned in enumerate(text.split("\n")):
            yield first + offset, cleaned, offset == 0
        paragraph.clear()

    for index, (number, line) in enumerate(lines):
        above_number, above = lines[index - 1] if index else (0, "")
        new_block = (
            number != above_number + 1  # blank line or skipped code block
            or _LIST_MARKER_RE.match(line)
            or line.lstrip().startswith(">") != above.lstrip().startswith(">")
        )
        heading_or_rule = _HEADING_RE.match(line) or _THEMATIC_BREAK_RE.match(line)
        if new_block or heading_or_rule:
            in_table = False
        if not in_table and index + 1 < len(lines) and lines[index + 1][0] == number + 1:
            row = _LIST_MARKER_RE.sub("", line.lstrip(" >"))
            in_table = _starts_table(row, lines[index + 1][1].lstrip(" >"))
        separate = (
            in_table or heading_or_rule or _SETEXT_RE.match(line) or _REFERENCE_DEF_RE.match(line)
        )
        if paragraph and (new_block or separate):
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
            # A template expression (Jinja, Liquid, Nunjucks) is a path only after the build.
            if "{{" in target or "{%" in target:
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


def _lines_without_code(markdown_text: str) -> list[str]:
    """Return the lines of a file that no site generator reads, where code only shows the syntax.

    Code, HTML comments and frontmatter are left out, and every line keeps its number.
    """
    lines = _strip_html_comments(_blank_frontmatter(markdown_text)).splitlines()
    kept = {number: line for number, line, _ in _inline_lines(list(_link_content_lines(lines)))}
    return [kept.get(number, "") for number in range(1, len(lines) + 1)]


def _without_escaped_include(line: str) -> str:
    """Remove what a backslash keeps mdBook from reading, up to the last "}}" of the line."""
    start, end = line.find("\\{{#"), line.rfind("}}")
    return line[:start] + line[end + 2 :] if 0 <= start < end else line


def extract_mdbook_includes(
    file_path: Path, markdown_text: str, *, is_book: bool = False
) -> list[LinkRef]:
    """Extract the files that mdBook includes.

    It reads the pages of a book before their Markdown, so there every line counts.
    """
    lines = markdown_text.splitlines() if is_book else _lines_without_code(markdown_text)
    text = "\n".join(map(_without_escaped_include, lines))
    links: list[LinkRef] = []
    number, counted = 1, 0
    for match in _MDBOOK_INCLUDE_RE.finditer(text):
        number += text.count("\n", counted, match.start())
        counted = match.start()
        quoted = match["quoted"]
        target = re.sub(r'\\(["\\])', r"\1", quoted) if quoted else match["path"]
        links.append(LinkRef(file_path, number, target, is_external=False))
    return links


def _snippet_path(written: str) -> str:
    """Return the path of a snippet without its lines or section, or "" if it names no file."""
    path = written.strip()
    if path.lower().startswith((";", "http://", "https://")) or "{{" in path or "{%" in path:
        return ""
    name, colon, section = path.rpartition(":")
    if colon and _SNIPPET_SECTION_RE.fullmatch(section):
        return name.strip()
    # A file name can have a colon too: the lines start at the first one with only numbers after it.
    name = path.rstrip("-0123456789:,")
    digits, colon, _ = path[len(name) :].partition(":")
    return (name + digits).strip() if colon else path


def extract_snippets(
    file_path: Path, markdown_text: str, *, is_site: bool = False
) -> list[LinkRef]:
    """Extract the snippets that MkDocs includes, in its site also those in code and comments."""
    written = markdown_text.splitlines()
    links: list[LinkRef] = []
    in_block = False
    if is_site:
        lines = _blank_frontmatter(markdown_text).splitlines()
    else:
        lines = _lines_without_code(markdown_text)
    for number, line in enumerate(lines, start=1):
        # A marker has its line for itself, so code beside it rules it out.
        match = _SNIPPET_RE.match(line) if line == written[number - 1] else None
        if match and match["path"] is None:
            # Elsewhere a bare marker is a line to cut along. A block can go on to the last line.
            in_block = is_site and not in_block
            continue
        if match and in_block:
            continue
        path = _snippet_path(match["path"] if match else line if in_block else "")
        if path:
            links.append(LinkRef(file_path, number, path, is_external=False))
    return links
