"""Markdown link and heading anchor extraction."""

import html
import re
import unicodedata
from bisect import bisect_right
from collections.abc import Iterable, Iterator
from html.parser import HTMLParser
from pathlib import Path

from linkguard.models import LinkRef

# Backslash escapes ASCII punctuation or a space inside a destination.
_ESCAPE_CHAR = r"[!-/:-@\[-`{-~ ]"
_TITLE = r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\((?:\\.|[^()\\])*\))"""
# An angle-bracket destination ends at ">", even if it contains parentheses.
# For bare destinations, prefer one level of balanced parentheses and retain
# the original first-')' fallback only without leading padding, so an
# unfinished destination cannot consume a following link after a space or wrap.
_DESTINATION = (
    r"\([ \t\n]*"
    rf"(<[^<>\r\n]*>|(?!<)(?:(?:\\{_ESCAPE_CHAR}|[^()\s]|\((?:\\{_ESCAPE_CHAR}|[^()\s])*\))+"
    rf"|(?<=\()(?:\\{_ESCAPE_CHAR}|[^)\s])+))(?:\s+{_TITLE})?[ \t\n]*\)"
)
_LINK_LABEL = r"(?:\\.|[^\\\]]){0,999}+"
# Inline display text in headings is not limited by CommonMark's 999-character
# reference-label limit; possessive so an unmatched "[" never backtracks.
_INLINE_LABEL = r"(?:\\.|[^\\\]])*+"
_DESTINATION_RE = re.compile(_DESTINATION)
_REF_TARGET_RE = re.compile(r"\[" + _LINK_LABEL + r"\]")
_WORD_CHAR_RE = re.compile(r"\w")
_INLINE_TOKEN_RE = re.compile(r"\\.|!?\[|\]|<(https?://[^\s<>]+)>", re.IGNORECASE)
# Matches HTML anchor tags: <a href="..."> or <a href='...'>
# Requires whitespace before href so attributes like data-href are ignored.
# A quote opens an attribute value only after "=" (with optional whitespace);
# stray quotes elsewhere in the tag are consumed as ordinary characters.
_HTML_LINK_RE = re.compile(
    r"""<a\b(?:(?!\s+href\s*=)(?:\s++|[^\s<=>]++(?:\s*+=\s*+(?:"[^"]*+"|'[^']*+'|[^\s"'<>`=]++))?))*+\s+href\s*=\s*(?:"([^"]*)"|'([^']*)')""",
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
    rf"(?P<code>{_INLINE_CODE_RE.pattern})|!\[(?P<label>{_INLINE_LABEL})\]{_HEADING_TARGET}?"
)
_HEADING_LINK_RE = re.compile(
    rf"(?P<code>{_INLINE_CODE_RE.pattern})|\[(?P<label>{_INLINE_LABEL})\]{_HEADING_TARGET}"
)
_HEADING_TAG_RE = re.compile(r"""</?[a-zA-Z][\w-]*(?:\s(?:[^<>"']|"[^"]*"|'[^']*')*)?/?>""")
# What a slug drops, unless _slug_mark keeps it. The variation selector of an emoji drops with it.
_SLUG_REMOVED_RE = re.compile(r"[^\w\s-]")
_VARIATION_SELECTOR_RE = re.compile("[\ufe00-\ufe0f\U000e0100-\U000e01ef]")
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

# MDX: an import or export at the start of a line, the explicit id of a heading, and a heading that
# is indented too far for Markdown.
_MDX_ESM_RE = re.compile(r"(?:import|export)\b(?=[ \t{*\"'])")
_MDX_HEADING_RE = re.compile(r"[ \t]{4,}#{1,6}[ \t]")
_MDX_HEADING_ID_RE = re.compile(
    r"\{[ \t]*(?:/\*[ \t]*#([A-Za-z0-9_.:-]+)[ \t]*\*/|#([A-Za-z0-9_.:-]+))[ \t]*\}"
)
# What opens and closes in each part of a JavaScript expression. A group has the name of the part it
# opens. A comment, a string or a regular expression is read as one, so that nothing in it does.
_COMMENT = r"//[^\n]*+\n?|/\*(?:(?!\*/).)*+(?:\*/)?"
_JAVASCRIPT_RES = {
    "script": re.compile(
        # A regular expression or a tag stands where a division or a comparison can't. The limits
        # keep a slash or bracket without a partner from reading the rest of a long line again each.
        r"(?:(?:(?<=[({\[,=:!&|?])|(?<==>)|(?<=\breturn)|(?<=\bdefault))(?:\s|" + _COMMENT + r")*+"
        r"|(?<=;)\s?+)(?:(?P<tag><)(?=[\w$>])"
        r"|/(?![*/])(?:\\.|\[(?:\\.|[^\]\\\n]){0,200}+\]|[^/\\\[\n]){1,200}+/)|"
        + _COMMENT
        + r"""|"(?:\\.|[^"\\\n])*+"|'(?:\\.|[^'\\\n])*+'|\\."""
        r"|(?P<script>[{(\[])|(?P<close>[})\]])|(?P<template>`)|(?P<blank>^[ \t]*+\n)",
        re.DOTALL | re.MULTILINE,
    ),
    "template": re.compile(r"\\.|(?P<close>`)|(?P<script>\$\{)", re.DOTALL),
    "tag": re.compile(
        r""""[^"]*"|'[^']*'|""" + _COMMENT + r"|(?P<script>\{)|(?P<close>/\s*+>)|(?P<text>>)",
        re.DOTALL,
    ),
    "text": re.compile(r"(?P<script>\{)|(?P<close></[^<>]*+>)|(?P<tag><)"),
}
# What starts a code span, an expression or a tag, and an escape or an attribute, where a brace is
# text.
_MDX_TOKEN_RE = re.compile(r"\\.|=|`++|\{|<(?=[a-zA-Z])|>")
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


def _heading_link_sub(text: str, definitions: dict[str, str] | None, *, image: bool) -> str:
    """Replace heading images or links with visible text in one linear pass.

    Precomputing the first unescaped "]" after each position lets every opening
    bracket jump straight to its closer instead of rescanning the rest of the
    line (which was quadratic on long runs of unmatched "[").
    """
    n = len(text)
    escaped = [False] * n
    i = 0
    while i < n:
        if text[i] == "\\" and i + 1 < n:
            escaped[i + 1] = True
            i += 2
        else:
            i += 1
    next_rb = [-1] * (n + 1)
    nearest = -1
    for i in range(n - 1, -1, -1):
        if text[i] == "]" and not escaped[i]:
            nearest = i
        next_rb[i] = nearest

    target_end_cache: dict[int, int] = {}

    def target_end(pos: int) -> int:
        if pos >= n:
            return -1
        cached = target_end_cache.get(pos)
        if cached is not None:
            return cached
        if text[pos] == "(":
            match = _DESTINATION_RE.match(text, pos)
        elif text[pos] == "[":
            match = _REF_TARGET_RE.match(text, pos)
        else:
            result = -1
            target_end_cache[pos] = result
            return result
        result = match.end() if match else -1
        target_end_cache[pos] = result
        return result

    out: list[str] = []
    i = 0
    while i < n:
        code = _INLINE_CODE_RE.match(text, i)
        if code:
            out.append(code[0])
            i = code.end()
            continue
        if image:
            if text[i] != "!" or i + 1 >= n or text[i + 1] != "[":
                out.append(text[i])
                i += 1
                continue
            open_pos = i + 1
        else:
            if text[i] != "[":
                out.append(text[i])
                i += 1
                continue
            open_pos = i
        close = next_rb[open_pos + 1]
        if close == -1:
            out.append(text[i])
            i += 1
            continue
        end = target_end(close + 1)
        if not image and end == -1:
            out.append(text[i])
            i += 1
            continue
        if end == -1:
            end = close + 1
            inline = ref = None
        elif text[close + 1] == "(":
            inline, ref = text[close + 1 : end], None
        else:
            inline, ref = None, text[close + 2 : end - 1]
        label = text[open_pos + 1 : close]
        if _escaped_opening_bracket(text, open_pos):
            out.append(text[i:end])
        elif inline is None and definitions is not None:
            if _reference_label(ref or label) not in definitions:
                out.append(text[i:end])
            else:
                out.append("!" if image else label)
        else:
            out.append("!" if image else label)
        i = end
    return "".join(out)


def _strip_emphasis(text: str) -> str:
    """Remove _ / __ emphasis in one linear pass, matching _EMPHASIS_RE."""
    n = len(text)
    word = [bool(_WORD_CHAR_RE.match(ch)) for ch in text]
    space = [ch.isspace() for ch in text]
    close1 = [False] * n
    close2 = [False] * n
    for i in range(n):
        if text[i] != "_" or i == 0 or space[i - 1] or text[i - 1] == "_":
            continue
        if i + 1 == n or not word[i + 1]:
            close1[i] = True
        if text[i : i + 2] == "__" and (i + 2 == n or not word[i + 2]):
            close2[i] = True
    next1 = [-1] * (n + 1)
    next2 = [-1] * (n + 1)
    for i in range(n - 1, -1, -1):
        next1[i] = i if close1[i] else next1[i + 1]
        next2[i] = i if close2[i] else next2[i + 1]
    out: list[str] = []
    i = 0
    while i < n:
        if text[i] != "_" or (i > 0 and (word[i - 1] or text[i - 1] == "\\")):
            out.append(text[i])
            i += 1
            continue
        match: tuple[int, int, int] | None = None
        if text[i : i + 2] == "__" and i + 2 < n and not (text[i + 2] == "_" or space[i + 2]):
            j = next2[i + 3]
            if j != -1:
                match = (i + 2, j, 2)
        if match is None and i + 1 < n and not (text[i + 1] == "_" or space[i + 1]):
            j = next1[i + 2]
            if j != -1:
                match = (i + 1, j, 1)
        if match is None:
            out.append(text[i])
            i += 1
            continue
        start, j, delim = match
        out.append(text[start:j])
        i = j + delim
    return "".join(out)
  
  
def _slug_mark(match: re.Match[str]) -> str:
    """Keep a combining mark, such as a Devanagari or Thai vowel sign, which \\w leaves out."""
    char = match[0]
    if unicodedata.category(char) in ("Mn", "Mc") and not _VARIATION_SELECTOR_RE.match(char):
        return char
    return ""


def slugify_heading(heading: str, *, definitions: dict[str, str] | None = None) -> str:
    """Convert a heading to a GitHub-style slug, checking references when given a document."""

    if "[" in heading and "]" in heading:
        text = _heading_link_sub(heading, definitions, image=True)
        text = _heading_link_sub(text, definitions, image=False)
    else:
        text = heading
    # Leave code spans literal, including any apparent tags, entities and underscores.
    parts = _split_code_spans(text)
    for i in range(0, len(parts), 2):
        plain = _HEADING_TAG_RE.sub("", parts[i])
        parts[i] = html.unescape(_strip_emphasis(plain))
    text = "".join(parts).strip().lower()
    # Keep word characters, spaces, hyphens and combining marks, as GitHub does
    text = _SLUG_REMOVED_RE.sub(_slug_mark, text)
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
    parts = ["script"]
    position = start
    while token := _JAVASCRIPT_RES[parts[-1]].search(text, position):
        position = token.end()
        kind = token.lastgroup
        if kind == "blank":
            if statement and len(parts) == 1:
                return token.start()
        elif kind == "close":
            if len(parts) > 1:
                parts.pop()
            if len(parts) == 1 and not statement:
                return position
        elif kind == "text":
            parts[-1] = kind
        elif kind:
            parts.append(kind)
    return len(text) if statement and len(parts) == 1 else None


def _quote_depth(line: str) -> int:
    return line[: len(line) - len(line.lstrip("> \t"))].count(">")


def without_mdx_code(
    markdown_text: str, *, columns: dict[int, list[tuple[int, int]]] | None = None
) -> str:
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
    starts = [0, *(m.end() for m in re.finditer("\n", text))] if columns is not None else []
    column = 0

    def emit(part: str, end: int) -> None:
        """Record a Markdown/source column pair after each width-changing edit."""
        nonlocal position, column
        result.append(part)
        if columns is not None:
            column = len(part.rpartition("\n")[2]) if "\n" in part else column + len(part)
            if len(part) != end - position:
                row = bisect_right(starts, end) - 1
                columns.setdefault(row, []).append((column, end - starts[row]))
        position = end

    after_blank = True
    in_heading = in_tag = False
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
                emit("\n" * text.count("\n", position, end), end)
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
                emit(line, line_end)
                continue
            if content.strip() and not items.lazy:
                items.read(content[container:])
            unquoted = quote.text(content[container:])
            if content.strip() and not unquoted.strip():
                # Code in a fence of the quote, which extract_links would read, or an empty line.
                emit("\n" * line.count("\n"), line_end)
                continue
            next_line = text[line_end : text.find("\n", line_end) + 1 or len(text)]
            in_heading = bool(
                _HEADING_RE.match(unquoted)
                or (
                    # An id alone on its line is no title, so that --- below it is a rule.
                    _MDX_HEADING_ID_RE.sub("", unquoted).strip()
                    and _SETEXT_RE.match(next_line.lstrip("> \t"))
                    and _quote_depth(next_line) == _quote_depth(content[container:])
                )
            )
            start = len(line) - len(line.lstrip(" \t"))
            emit(line[:start], line_end - len(line) + start)
        if position >= paragraph_end:
            blank = _BLANK_LINE_RE.search(text, position)
            paragraph_end = blank.start() if blank else len(text)
            in_tag = False
        token = _MDX_TOKEN_RE.search(text, position, line_end)
        start = token.start() if token else line_end
        emit(text[position:start], start)
        if not token:
            continue
        end = token.end()
        kept = token[0]
        if token[0].startswith("`") and (code := _INLINE_CODE_RE.match(text, start, paragraph_end)):
            end = code.end()
            kept = code[0]
        elif token[0] in "<>":
            in_tag = token[0] == "<"
        elif token[0] == "=":
            opening = _MDX_QUOTE_RE.match(text, end, paragraph_end) if in_tag else None
            close = text.find(opening[1], opening.end(), paragraph_end) + 1 if opening else 0
            if close:
                # The text of an attribute holds no link. extract_links decodes an href or a src.
                kept += text[end:close].translate(_ATTRIBUTE_TEXT)
                end = close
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
        emit(kept, end)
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


def _strip_html_comments(markdown_text: str, *, columns: dict[int, list[int]] | None = None) -> str:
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
        # Only lines containing comments need a map back to their source columns.
        positions = None
        if columns is not None and (in_comment or "<!--" in line):
            positions = list(range(len(result[0]))) if result else []
            columns[len(out_lines) + 1] = positions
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
                    if positions is not None:
                        positions.extend(range(i, code.end()))
                    i = code.end()
                    continue
                if line.startswith("<!--", i):
                    in_comment = True
                    i += 4
                else:
                    result.append(line[i])
                    if positions is not None:
                        positions.append(i)
                    i += 1

        stripped = "".join(result)
        if stripped != line and (opening := _fence_opening(stripped.expandtabs(4)[container:])):
            # A comment stood before these characters, so they open no fence.
            marker = opening["marker"]
            if positions is not None:
                at = stripped.index(marker)
                positions[at:at] = [-1] * len(_EMPTY_COMMENT)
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


def _quote_content(line: str) -> tuple[int, str]:
    """Remove quote markers, preserving indentation inside the quote."""
    quoted = line.lstrip(" \t")
    depth = end = 0
    while marker := _QUOTE_MARKER_RE.match(quoted, end):
        end = marker.end()
        depth += 1
    return depth, quoted[end:] if depth else line


def _inline_paragraphs(
    lines: list[tuple[int, str]], *, code_fill: str = " "
) -> Iterator[tuple[int, str]]:
    """Strip code spans within each paragraph, preserving the original line numbers.

    A table row is a paragraph of its own, because nothing in it runs on to the next row.
    """
    paragraph: list[str] = []
    first = quote_depth = 0
    item_indent = 0
    in_table = False

    def flush() -> tuple[int, str]:
        parts = _split_code_spans("\n".join(paragraph))
        parts[1::2] = [re.sub(r"[^\n]", code_fill, code) for code in parts[1::2]]
        text = "".join(parts)
        paragraph.clear()
        return first, text

    for index, (number, line) in enumerate(lines):
        above_number = lines[index - 1][0] if index else 0
        depth, content = _quote_content(line)
        new_block = (
            number != above_number + 1  # blank line or skipped code block
            or depth > quote_depth  # fewer markers can be a lazy continuation
        )
        item = _LIST_MARKER_RE.match(content)
        if item and paragraph and not new_block:
            # Markers left of the active item's content start a sibling item.
            indent = len(item[1]) - item_indent
            if indent >= 4 or (indent >= 0 and not _interrupts_paragraph(content, item)):
                item = None
        if item:
            nested, content = _quote_content(content[item.end() :])
            depth += nested
            new_block = True
        block_start = (
            _HEADING_RE.match(content)
            or _THEMATIC_BREAK_RE.match(content)
            or _HTML_TAG_START_RE.match(content)
            or _RAW_TEXT_OPEN_RE.match(content)
        )
        if new_block or block_start or depth != quote_depth:
            in_table = False
        if not in_table and index + 1 < len(lines) and lines[index + 1][0] == number + 1:
            in_table = _starts_table(content, lines[index + 1][1].lstrip(" >"))
        separate = (
            in_table
            or block_start
            or _SETEXT_RE.match(content)
            or _REFERENCE_DEF_RE.match(content)
            or not content.strip()
        )
        if paragraph and (new_block or separate):
            yield flush()
        if not paragraph:
            first, quote_depth = number, depth
            item_indent = _item_content(item.string, item) if item else 0
        elif depth:
            # Quote markers are outside a wrapped link. Keep its source columns intact.
            line = content.rjust(len(line))
        paragraph.append(line)
        if separate:
            yield flush()
    if paragraph:
        yield flush()


_RawMatch = tuple[int, str, int, bool]  # column, raw target, label line, inline destination
_InlineLine = tuple[int, str, list[_RawMatch]]


def _inline_lines(lines: list[tuple[int, str]]) -> Iterator[_InlineLine]:
    # A code span keeps its width, but must not stand in for destination padding.
    for first, text in _inline_paragraphs(lines, code_fill="\0"):
        # Definitions have their own line. A footnote with a continuation can span several.
        if "\n" not in text and _REFERENCE_DEF_RE.match(text):
            continue
        yield from _inline_links(text, first)


def _inline_links(text: str, first: int) -> Iterator[_InlineLine]:
    """Match links across a paragraph, then return line-local spans for HTML and references."""
    starts = [0, *(m.end() for m in re.finditer("\n", text))]
    matches: list[list[_RawMatch]] = [[] for _ in starts]
    openings: list[tuple[int, bool]] = []
    remainder = []
    end = 0
    for token in _INLINE_TOKEN_RE.finditer(text):
        if token.start() < end or token[0].startswith("\\"):
            continue  # inside a destination or title, or escaped punctuation
        line = bisect_right(starts, token.start()) - 1
        if token[1]:
            matches[line].append((token.start() - starts[line], token[1], first + line, False))
            openings.clear()
        elif token[0].endswith("["):
            openings.append((first + line, token[0] == "!["))
        elif openings:
            start_line, image = openings.pop()
            destination = _DESTINATION_RE.match(text, token.end())
            if destination:
                # A wrapped destination can start after the closing bracket.
                pos = destination.start(1)
                line = bisect_right(starts, pos) - 1
                column = pos - starts[line] + int(destination[1].startswith("<"))
                matches[line].append((column, destination[1].strip("<>"), start_line, True))
                # Don't read HTML or references inside the target or title. Keep the
                # opening parenthesis so reference matching recognises an inline link.
                remainder.append(text[end : destination.start() + 1])
                remainder.append(re.sub(r"[^\n]", " ", destination[0][1:]))
                end = destination.end()
                # A link can wrap an image (a badge), but not another link.
                if not image:
                    openings.clear()
    remainder.append(text[end:])
    for offset, cleaned in enumerate("".join(remainder).split("\n")):
        yield first + offset, cleaned, matches[offset]


def extract_links(file_path: Path, markdown_text: str) -> list[LinkRef]:
    """Extract links from Markdown text, skipping code blocks and HTML comments."""
    links: list[LinkRef] = []
    columns: dict[int, list[int]] = {}
    text = _strip_html_comments(_blank_frontmatter(markdown_text), columns=columns)
    lines = list(_link_content_lines(text.splitlines()))
    definitions = _reference_definitions(lines)

    for line_number, cleaned, raw_matches in _inline_lines(lines):
        for pattern in (_HTML_LINK_RE, _HTML_IMAGE_RE):
            for match in pattern.finditer(cleaned):
                target = match.group(1) if match.group(1) is not None else match.group(2)
                raw_matches.append((match.start(), target.strip(), line_number, False))

        # A reference label needs a closing "]"; skip the bounded scan when the
        # line cannot contain one (e.g. thousands of unmatched "[").
        if "[" in cleaned and "]" in cleaned:
            for reference in _REFERENCE_USE_RE.finditer(cleaned):
                if _escaped_opening_bracket(cleaned, reference.start()):
                    continue
                # Inline links are already handled by _inline_links.
                if reference.end() < len(cleaned) and cleaned[reference.end()] == "(":
                    continue
                label_text = reference.group(4)
                if not label_text:
                    label_text = reference.group(2)
                # Definitions remove code spans entirely, including between adjacent words.
                label = _reference_label(label_text.replace("\0", ""))
                target = definitions.get(label)
                if target is not None:
                    raw_matches.append((reference.start(), target, line_number, False))

        raw_matches.sort(key=lambda item: item[0])

        for column, raw_target, start_line, inline in raw_matches:
            if "\0" in raw_target:
                continue
            target = html.unescape(re.sub(rf"\\(?={_ESCAPE_CHAR})", "", raw_target))
            is_external = target.lower().startswith(("http://", "https://"))
            if not target or target.startswith("//"):
                continue
            if not is_external and _SCHEME_RE.match(target):
                continue
            # A template expression (Jinja, Liquid, Nunjucks) is a path only after the build.
            if "{{" in target or "{%" in target:
                continue
            if inline and line_number in columns:
                column = columns[line_number][column]
            links.append(
                LinkRef(
                    source_file=file_path,
                    line_number=start_line,
                    target_line=line_number if start_line != line_number else None,
                    target_column=column if inline else None,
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
    kept = [""] * len(lines)
    for first, text in _inline_paragraphs(list(_link_content_lines(lines))):
        for index, line in enumerate(text.split("\n"), start=first - 1):
            kept[index] = line
    return kept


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
