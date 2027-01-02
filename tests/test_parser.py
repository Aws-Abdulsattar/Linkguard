"""Tests for Markdown link and anchor parsing."""

import time
from pathlib import Path

import pytest

from linkguard.parser import (
    extract_anchors,
    extract_links,
    extract_mdbook_includes,
    extract_snippets,
    slugify_heading,
    without_mdx_code,
)


def test_slugify_heading() -> None:
    assert slugify_heading("Getting Started!") == "getting-started"
    assert slugify_heading("`linkguard` CLI v0.1") == "linkguard-cli-v01"
    # GitHub keeps a double hyphen where punctuation sat between spaces.
    assert slugify_heading("AI-Powered & Next-Gen IDEs") == "ai-powered--next-gen-ides"
    assert slugify_heading("Version Control & Tools") == "version-control--tools"


# GitHub removes emoji but keeps adjacent spaces as hyphens, e.g.
# https://github.com/ElYusubov/AWESOME-Azure-Bicep#awesome-azure-bicep-
@pytest.mark.parametrize(
    ("heading", "expected"),
    [
        ("Awesome Azure Bicep 🚀", "awesome-azure-bicep-"),
        ("🚀 Getting Started", "-getting-started"),
        ("🚀 Both 🚀", "-both-"),
        ("🚀Title🚀", "title"),
        ("Title   ", "title"),
        ("Getting Started!  ", "getting-started"),
        ("Title !", "title-"),
        ("-Hyphen-", "-hyphen-"),
        ("Version Control & Tools", "version-control--tools"),
    ],
)
def test_heading_slugs_keep_hyphens_from_edge_emoji(heading: str, expected: str) -> None:
    assert slugify_heading(heading) == expected
    assert extract_anchors(f"## {heading}") == {expected}


def test_duplicate_emoji_headings_keep_edge_hyphens() -> None:
    md = """## Awesome Azure Bicep 🚀 ##
## 🚀 Getting Started
## Awesome Azure Bicep 🚀

🚀 Getting Started
------------------
"""
    assert extract_anchors(md) == {
        "awesome-azure-bicep-",
        "awesome-azure-bicep--1",
        "-getting-started",
        "-getting-started-1",
    }


def test_heading_links_use_their_visible_text() -> None:
    assert slugify_heading("[Linked Heading](https://example.com/docs)") == "linked-heading"
    heading = 'Use [**Docs**](guide(v2).md "Read me") and [`setup_steps`](setup.md)'
    assert slugify_heading(heading) == "use-docs-and-setup_steps"


def test_heading_images_and_badges_leave_surrounding_spaces() -> None:
    assert slugify_heading("Title [![CI](badge.svg)](ci-url)") == "title-"
    assert slugify_heading("![Logo](logo.png) Project") == "-project"
    assert slugify_heading("Build [![CI](ci(1).svg)](run(main)) status") == "build--status"


def test_heading_link_syntax_inside_code_is_literal() -> None:
    assert slugify_heading("`[x](y)` and [Docs](guide.md)") == "xy-and-docs"


def test_linked_heading_shares_the_plain_heading_counter() -> None:
    assert extract_anchors("## [Usage](docs.md)\n## Usage") == {"usage", "usage-1"}


def test_heading_tags_and_entities_use_the_visible_text() -> None:
    assert slugify_heading('Style Guide <span id="x"></span>') == "style-guide"
    assert slugify_heading('A <em title="x > y">caf&eacute;</em>') == "a-café"
    assert slugify_heading("Tom &amp; Jerry") == "tom--jerry"
    assert slugify_heading("&lt;tag&gt; &#38; Tea") == "tag--tea"
    assert extract_anchors('## <span id="old">Guide</span>\n## Guide') == {
        "old",
        "guide",
        "guide-1",
    }


def test_heading_emphasis_preserves_identifiers_and_literal_code() -> None:
    assert slugify_heading("_Quick start_ and __snake_case__") == "quick-start-and-snake_case"
    assert slugify_heading("a_b_c and foo__bar__baz") == "a_b_c-and-foo__bar__baz"
    assert slugify_heading("`_x_ <em> &amp;` and _x_") == "_x_-em-amp-and-x"
    assert slugify_heading("See <https://example.com>") == "see-httpsexamplecom"


def test_heading_references_use_definitions_even_when_they_follow_the_heading() -> None:
    md = """## Read [_the guide_][My   Docs]
Status [![CI][badge]][build]
============================
## ![CI][badge] News
## Build [![CI](ci.svg)][build]
## [Not linked][missing]

[my docs]: guide.md
[badge]: ci.svg
[build]: run.md
"""
    assert extract_anchors(md) == {
        "read-the-guide",
        "status-",
        "-news",
        "build-",
        "not-linkedmissing",
    }


def test_heading_shortcut_images_and_literal_references() -> None:
    md = """[Logo]: logo.svg

## ![Logo] Home
## Home ![Logo][]
## `[Docs][ref]` and [Text][ref]

```
[ref]: hidden.md
```
"""
    assert extract_anchors(md) == {"-home", "home-", "docsref-and-textref"}


def test_heading_suffix_cannot_reuse_an_earlier_generated_slug() -> None:
    headings = "## Duplicate\n## Duplicate\n## Duplicate-1\n## Duplicate"
    assert extract_anchors(headings) == {"duplicate", "duplicate-1", "duplicate-1-1", "duplicate-2"}


def test_heading_suffix_skips_existing_numbered_headings() -> None:
    headings = "## Item\n## Item-1\n## Item-2\nItem\n====\n## Item"
    assert extract_anchors(headings) == {"item", "item-1", "item-2", "item-3", "item-4"}


def test_explicit_html_ids_do_not_reserve_heading_suffixes() -> None:
    assert extract_anchors('<a id="item-1"></a>\n## Item\n## Item') == {"item", "item-1"}


# Python-Markdown, kramdown and Pandoc read an attr_list at the end of a heading.
@pytest.mark.parametrize(
    ("heading", "expected"),
    [
        ("## Hello {#custom}", {"hello", "custom"}),
        ("## Hello { #custom }", {"hello", "custom"}),
        ("## Hello {: #custom}", {"hello", "custom"}),
        ("## Hello {#custom .class}", {"hello", "custom"}),
        ("## Hello { .class #custom }", {"hello", "custom"}),
        ('## Hello { id="9.7.0" }', {"hello", "9.7.0"}),
        ("## Hello { id='single' title='a #b' }", {"hello", "single"}),
        ("## Hello { id=bare data-id=other }", {"hello", "bare"}),
        ("## Hello { .class }", {"hello"}),
        ("## Hello { #Custom } ##", {"hello", "custom"}),
        ("Hello { #custom }\n-----", {"hello", "custom"}),
        ("> ## Hello { #custom }", {"hello", "custom"}),
    ],
)
def test_heading_attr_list_gives_its_id(heading: str, expected: set[str]) -> None:
    assert extract_anchors(heading) == expected


@pytest.mark.parametrize(
    ("heading", "expected"),
    [
        # Not an attr_list: a bare word, an escaped or attached brace, or text after it.
        ("## Set { world }", {"set--world-"}),
        ("## Hello \\{ #custom }", {"hello--custom-"}),
        ("## Hello{ #custom }", {"hello-custom-"}),
        ("## Hello { #custom } again", {"hello--custom--again"}),
        ("## Use `{ #custom }`", {"use--custom-"}),
        ("## Hello {  }", {"hello---"}),
    ],
)
def test_heading_text_that_is_not_an_attr_list_stays_in_the_slug(
    heading: str, expected: set[str]
) -> None:
    assert extract_anchors(heading) == expected


def test_attr_list_heading_ids_share_the_duplicate_counter() -> None:
    md = "## Setup { #first }\n## Setup { #second }\n"
    assert extract_anchors(md) == {"setup", "setup-1", "first", "second"}


def test_unclosed_attr_lists_are_read_quickly() -> None:
    start = time.perf_counter()
    for heading in ("{ #a" * 20_000, "{ " + "#a " * 50_000 + "x", "{ " + 'a="' * 30_000):
        extract_anchors(f"## {heading}")
    assert time.perf_counter() - start < 2


def test_extract_anchors_handles_duplicates_and_fences() -> None:
    md = """# Overview
## Usage
```markdown
# Not A Heading
```
## Usage
"""
    anchors = extract_anchors(md)
    assert anchors == {"overview", "usage", "usage-1"}


def test_blockquote_atx_headings_share_document_slug_counts() -> None:
    md = """## Usage
> #### custom_dir
   > # [Usage](guide.md)
 > >### Usage
# Usage
>     ## Indented code
>\t  ## Also indented code
>\t# After a tab
    > # Not a blockquote
\\> ## Escaped marker
"""
    assert extract_anchors(md) == {
        "custom_dir",
        "after-a-tab",
        "usage",
        "usage-1",
        "usage-2",
        "usage-3",
    }


def test_quoted_fences_do_not_hide_real_headings_or_emit_sample_anchors() -> None:
    md = """```md
> # Top-level fence sample
> ```
> # Still in a top-level fence
```
> > ~~~md
> > # Nested fence sample
> > > ~~~
> > # Still in the nested fence
> ## Shallower heading
> ```md
> # Quoted fence sample
> ```
> # Quoted heading
>     ~~~
> # After an indented code sample
> ~~~
> # Unclosed quote fence sample
# Outside
"""
    assert extract_anchors(md) == {
        "shallower-heading",
        "quoted-heading",
        "after-an-indented-code-sample",
        "outside",
    }


def test_extract_links_skips_code_blocks_and_mailto() -> None:
    md = """See [Docs](./docs/guide.md) and [Home](https://example.com).
Ignore `inline [fake](https://bad.invalid)` and [email](mailto:test@example.com).

```md
[fenced](https://ignored.invalid)
```
"""
    links = extract_links(Path("README.md"), md)
    targets = [link.target for link in links]
    assert targets == ["./docs/guide.md", "https://example.com"]
    assert [link.is_external for link in links] == [False, True]


def test_extract_links_skips_uri_schemes_and_protocol_relative() -> None:
    md = """[a](vscode:extension/foo) [b](obsidian://open?vault=x)
[c](doi:10.1234/example) [d](//example.com/page) [e](tel:+12345)
[f](./guide.md) [g](/abs.md) [h](https://example.com) [i](HTTP://example.com)
<a href="vscode://file/x">app</a> and <a href="//example.com/y">cdn</a>
"""
    links = extract_links(Path("README.md"), md)
    assert [(link.target, link.is_external) for link in links] == [
        ("./guide.md", False),
        ("/abs.md", False),
        ("https://example.com", True),
        ("HTTP://example.com", True),
    ]


def test_extract_http_autolinks_in_source_order() -> None:
    md = """See <https://example.com/docs> and [guide](./guide.md).
<a href="./local.md">local</a> and <HTTP://example.com/path?q=1#part>.
[label](<https://example.com/once>) and <https://example.com/a(b)>.
"""
    links = extract_links(Path("README.md"), md)
    assert [(link.target, link.is_external, link.line_number) for link in links] == [
        ("https://example.com/docs", True, 1),
        ("./guide.md", False, 1),
        ("./local.md", False, 2),
        ("HTTP://example.com/path?q=1#part", True, 2),
        ("https://example.com/once", True, 3),
        ("https://example.com/a(b)", True, 3),
    ]


def test_extract_links_handles_titles_line_edges_and_crlf() -> None:
    md = '[first](./first.md "title") and [second](./second.md)\r\n[third](./third.md)'

    links = extract_links(Path("README.md"), md)

    assert [(link.target, link.line_number) for link in links] == [
        ("./first.md", 1),
        ("./second.md", 1),
        ("./third.md", 2),
    ]


def test_padded_inline_links_report_label_and_destination_lines() -> None:
    md = (
        "[tab](\tmissing-tab.md)\r\n"
        "[next](\r\nmissing-nl.md) [end](other.md)\r\n"
        "[before close](missing-nl2.md\r\n)\r\n"
        "[spaces](  missing-sp.md  ) ![img]( asset(2).png \t)\r\n"
        '[angle]( \n <https://example.org/a> "read [ref]"  \n)\n\n'
        "[ref]: ignored.md"
    )
    links = extract_links(Path("README.md"), md)
    assert [(link.target, link.line_number, link.target_line) for link in links] == [
        ("missing-tab.md", 1, None),
        ("missing-nl.md", 2, 3),
        ("other.md", 3, None),
        ("missing-nl2.md", 4, None),
        ("missing-sp.md", 6, None),
        ("asset(2).png", 6, None),
        ("https://example.org/a", 7, 8),
    ]


@pytest.mark.parametrize("boundary", ["", "## Heading", "- next item", "~~~\ncode\n~~~"])
def test_padded_destinations_stay_inside_the_paragraph(boundary: str) -> None:
    md = f"[bad](\n{boundary}\nmissing.md) [space]( a b.md ) [yes](ok.md)"
    assert [link.target for link in extract_links(Path("README.md"), md)] == ["ok.md"]


@pytest.mark.parametrize("padding", [" ", "\t", "\n"])
def test_unfinished_padded_destination_leaves_the_next_link(padding: str) -> None:
    md = f"[draft]({padding}[guide](guide.md) [ok]( file(1).md )"
    assert [link.target for link in extract_links(Path("README.md"), md)] == [
        "guide.md",
        "file(1).md",
    ]


def test_reference_labels_with_code_spans_match_their_definitions() -> None:
    md = (
        "[foo `code`]: first.md\n[foo`x`bar]: second.md\n[foo bar]: other.md\n\n"
        "[foo `code`] [see][foo `code`] [foo`x`bar][]"
    )
    assert [link.target for link in extract_links(Path("README.md"), md)] == [
        "first.md",
        "first.md",
        "second.md",
    ]


def test_wrapped_destinations_in_blockquotes() -> None:
    md = (
        "> [a](\n> https://example.org/old\n> )\n"
        '> [b](b.md\n> "title") [c](c.md\n> )\n'
        "> > [nested](\n> > d.md)\n"
        "> [blank](\n>\n> ignored.md)\n"
        "> [different quote](\n> > ignored.md)"
    )
    links = extract_links(Path("README.md"), md)
    assert [(link.target, link.line_number, link.target_line) for link in links] == [
        ("https://example.org/old", 1, 2),
        ("b.md", 4, None),
        ("c.md", 5, None),
        ("d.md", 7, 8),
    ]


def test_code_spans_are_not_destination_padding() -> None:
    md = '[bad](missing.md `sample`) [bad](`example` hidden.md)\n[good]( visible.md "see `code`" )'
    assert [link.target for link in extract_links(Path("README.md"), md)] == ["visible.md"]


@pytest.mark.parametrize("markdown", ["- > [a](\n  > missing.md)", "> [a](\nmissing.md)"])
def test_wrapped_destinations_in_list_and_lazy_quotes(markdown: str) -> None:
    (link,) = extract_links(Path("README.md"), markdown)
    assert (link.target, link.line_number, link.target_line) == ("missing.md", 1, 2)


@pytest.mark.parametrize("continuation", ["    # indented", "    - indented", "2. item", "3) item"])
def test_quoted_label_continuations(continuation: str) -> None:
    md = f"> [a\n> {continuation}\n> b](missing.md)"
    assert [link.target for link in extract_links(Path("README.md"), md)] == ["missing.md"]


def test_quoted_label_cannot_span_ordered_list_items() -> None:
    md = "> 1. [a\n> 2. b](missing.md) [ok](good.md)"
    assert [link.target for link in extract_links(Path("README.md"), md)] == ["good.md"]


@pytest.mark.parametrize("marker", ["- ", "10. ", "  - "])
def test_list_continuation_indent_is_relative_to_the_item(marker: str) -> None:
    indent = " " * len(marker)
    md = f"> {marker}[a\n> {indent}    - indented\n> {indent}b](missing.md)"
    assert [link.target for link in extract_links(Path("README.md"), md)] == ["missing.md"]


@pytest.mark.parametrize("tag", ["div", "script"])
def test_html_blocks_interrupt_padded_destinations(tag: str) -> None:
    md = f"[a](\n<{tag}>\n)\n</{tag}>\n\n[b](\n<span>\n)"
    assert [link.target for link in extract_links(Path("README.md"), md)] == ["span"]


@pytest.mark.parametrize("boundary", ["---", "===", "# Heading", "- item", "1. item"])
def test_quoted_blocks_interrupt_wrapped_links(boundary: str) -> None:
    md = f"> [a](\n> {boundary}\n> )\n> [begin\n> {boundary}\n> end](no.md) [ok](good.md)"
    assert [link.target for link in extract_links(Path("README.md"), md)] == ["good.md"]


def test_footnote_continuation_is_not_a_reference_definition() -> None:
    links = extract_links(Path("README.md"), "[^1]:\n    [a](b.md)")
    assert [(link.line_number, link.target) for link in links] == [(2, "b.md")]


def test_inline_links_keep_balanced_labels_and_separate_the_title() -> None:
    md = (
        "[@dependabot[bot]](bot.md) [a [b [c]]](<my file.md> 'Title')\n"
        "![alt](img(1).png (preview)) [x](foo.md 'a title') [y](bar.md (Title))\n"
        r"[z](<https://example.com/a> 'it\'s here') [w](ok.md (escaped \) here))"
    )
    links = extract_links(Path("README.md"), md)
    assert [link.target for link in links] == [
        "bot.md",
        "my file.md",
        "img(1).png",
        "foo.md",
        "bar.md",
        "https://example.com/a",
        "ok.md",
    ]


def test_multiline_labels_keep_line_numbers_and_following_links() -> None:
    md = "[start](a.md) [see [the]\r\nfull\r\nguide](<docs v2.md> 'title') [end](b.md)\n"
    links = extract_links(Path("README.md"), md)
    assert [(link.target, link.line_number) for link in links] == [
        ("a.md", 1),
        ("docs v2.md", 1),
        ("b.md", 3),
    ]


@pytest.mark.parametrize(
    "boundary", ["", "## Heading", "- next item", "---", "[ref]: target.md", "~~~\ncode\n~~~"]
)
def test_labels_do_not_span_blocks(boundary: str) -> None:
    md = f"[start\n{boundary}\nend](no.md) [yes](yes.md)"
    assert [link.target for link in extract_links(Path("README.md"), md)] == ["yes.md"]


@pytest.mark.parametrize(
    "markdown",
    [
        "| Key | Does |\n| --- | --- |\n| ` | x |\n| b | [g](a.md) |\n| ` | y |",
        "Key | Does\n--- | ---\n` | x\nb | [g](a.md)\n` | y",
        "> | Key | Does |\n> | --- | --- |\n> | ` | [g](a.md) |\n> | ` | y |",
        "| Key | Does |\n| --- | --- |\n| ``x`` | [g](a.md) |\n| ``y`` | z |",
        "Press ``x`` or see\n[g](a.md) and\npress ``y``.",
        "Press ``x``, see [g](a.md), press ``y``.",
        "Press `` ` `` or see [g](a.md) and `z`.",
        "A \\` here, [g](a.md) and `z`.",
        "A \\` here, [g](a.md) and \\`.",
        "A \\``x` here, [g](a.md) and `z`.",
        "Run ``x` or see [g](a.md).",
    ],
    ids=[
        "table",
        "table without outer pipes",
        "quoted table",
        "double backticks in a table",
        "double backticks in a paragraph",
        "double backticks on a line",
        "code that holds a backtick",
        "escaped backtick",
        "two escaped backticks",
        "code after an escaped backtick",
        "backticks that open no code",
    ],
)
def test_links_between_backticks_are_checked(markdown: str) -> None:
    assert [link.target for link in extract_links(Path("doc.md"), markdown)] == ["a.md"]


@pytest.mark.parametrize(
    "markdown",
    [
        "``see [g](a.md)``",
        "``a ` [g](a.md) b``",
        "`a\n[g](a.md) b`",
        "``a\n[g](a.md) ` b``",
        "An escaped backslash \\\\`[g](a.md)`.",
        "`a\n| [g](a.md) b`",
    ],
)
def test_links_inside_code_spans_are_skipped(markdown: str) -> None:
    assert extract_links(Path("doc.md"), markdown) == []


@pytest.mark.parametrize(
    ("markdown", "targets"),
    [
        ("\\` <!-- [g](a.md) --> \\`", []),
        ("``x` <!-- [g](a.md) --> `y``", []),
        ("``x` <!-- [g](a.md) --> `", []),
        ("`<!--` [g](a.md) `-->`", ["a.md"]),
        ("`` ` <!-- `` [g](a.md)", ["a.md"]),
    ],
)
def test_comments_and_code_spans_follow_the_same_backticks(
    markdown: str, targets: list[str]
) -> None:
    assert [link.target for link in extract_links(Path("doc.md"), markdown)] == targets


def test_unmatched_backtick_runs_are_read_quickly() -> None:
    md = " ".join("`" * length for length in range(1, 801)) + " [g](a.md)"
    start = time.perf_counter()
    assert [link.target for link in extract_links(Path("doc.md"), md)] == ["a.md"]
    assert time.perf_counter() - start < 2


@pytest.mark.parametrize(
    "above",
    [
        "a | b\n--- | ---\nx | y\n## Next",
        "a | b\n--- | ---\nx | y\n***",
        "> a | b\n> --- | ---\n> x | y",
        "a | b\n--- | ---\nx | y\n```\ncode\n```",
        "a | b\n---",
    ],
    ids=["heading", "rule", "quote", "fence", "no table"],
)
def test_labels_wrap_below_a_table(above: str) -> None:
    md = f"{above}\nSee [the\n| guide](a.md)"
    assert [link.target for link in extract_links(Path("doc.md"), md)] == ["a.md"]


def test_nested_label_exclusions() -> None:
    md = (
        r"\[literal [brackets]](no.md) [outer [inner](yes.md)](no.md)"
        "\n"
        "[title](no.md 'unfinished) [another](no.md (unfinished)\n"
        "[ref][label]\n[label]: ref.md"
    )
    assert [link.target for link in extract_links(Path("README.md"), md)] == ["yes.md", "ref.md"]


def test_wrapped_code_quoted_blocks_and_titles_do_not_create_links() -> None:
    md = (
        "`[example\ncode](no.md)` [real\nlink](yes.md 'see [ref]')\n"
        "[separate\n> paragraph](no.md)\n\n[ref]: other.md"
    )
    assert [link.target for link in extract_links(Path("README.md"), md)] == ["yes.md"]


def test_ignore_email_non_links_and_autolinks_in_code() -> None:
    md = """<someone@example.com> <mailto:someone@example.com> <div> <your-token>
<https://example.com/has spaces> and `<https://example.com/inline>`
~~~md
<https://example.com/fenced>
~~~
"""
    md += r"Escaped: \<https://example.com/escaped>"
    assert extract_links(Path("README.md"), md) == []


def test_extract_html_images_in_source_order() -> None:
    md = """[first](a.md) <img alt="a > b" src='local.png'> <a href="b.md">next</a>
<IMG data-src="lazy.png" SRC = "https://example.com/photo.jpg" />
<img data-src="lazy.png" srcset="other.jpg 2x" alt="fake src='skip.png'">
<img src=""> <img src="data:image/png;base64,abc"> `<img src="inline.png">`
~~~
<img src="fenced.png">
~~~
"""
    links = extract_links(Path("README.md"), md)
    assert [(link.target, link.is_external, link.line_number) for link in links] == [
        ("a.md", False, 1),
        ("local.png", False, 1),
        ("b.md", False, 1),
        ("https://example.com/photo.jpg", True, 2),
    ]


def test_extract_html_anchor_links() -> None:
    md = """See <a href="https://example.com/docs">docs</a>.
And <A class="btn" HREF='./guide.md'>guide</A>.
Jump to <a href="#overview">overview</a>.
Check <a data-href="./ignored-attr.md" href=" ./spaced.md ">spaced</a>.
Ignore <a href="mailto:test@example.com">mail</a> and <a href="tel:+12345">phone</a>.
Ignore <a href="javascript:void(0)">js</a> and <a href="JAVASCRIPT:alert(1)">JS</a>.
Ignore <a id="named" name="anchor"></a> and `inline <a href="https://bad.invalid">code</a>`.
Mix [md](./first.md) and <a href="./second.md">html</a> on one line.

```html
<a href="https://fenced.invalid">fenced</a>
```
"""
    links = extract_links(Path("README.md"), md)
    assert [(link.target, link.is_external, link.line_number) for link in links] == [
        ("https://example.com/docs", True, 1),
        ("./guide.md", False, 2),
        ("#overview", False, 3),
        ("./spaced.md", False, 4),
        ("./first.md", False, 8),
        ("./second.md", False, 8),
    ]


def test_extract_reference_style_links() -> None:
    md = """[Guide][docs] and [docs][] and [docs].
![diagram][IMAGE]

[docs]: ./guide.md "Guide title"
[image]: <./diagram.png> 'Image title'
"""
    links = extract_links(Path("README.md"), md)

    assert [(link.target, link.line_number) for link in links] == [
        ("./guide.md", 1),
        ("./guide.md", 1),
        ("./guide.md", 1),
        ("./diagram.png", 2),
    ]


def test_reference_labels_are_case_insensitive_and_collapse_whitespace() -> None:
    md = """[Read this][  My   Guide  ]
[my guide]: https://example.com/guide (Optional title)
"""
    links = extract_links(Path("README.md"), md)

    assert [(link.target, link.is_external, link.line_number) for link in links] == [
        ("https://example.com/guide", True, 1),
    ]


def test_reference_links_skip_code_and_undefined_labels() -> None:
    md = """`[inline][ref]`
```md
[fenced][ref]
```
[undefined][missing] and [ref]
[ref]: ./real.md
"""
    links = extract_links(Path("README.md"), md)

    assert [(link.target, link.line_number) for link in links] == [
        ("./real.md", 5),
    ]


def test_balanced_parentheses_in_destinations() -> None:
    md = (
        "![screenshot](./Screenshot(234).png) "
        "[Python](https://en.wikipedia.org/wiki/Python_(programming_language)) "
        '[release](docs_(v1)/guide(2).md "title")'
    )
    assert [link.target for link in extract_links(Path("README.md"), md)] == [
        "./Screenshot(234).png",
        "https://en.wikipedia.org/wiki/Python_(programming_language)",
        "docs_(v1)/guide(2).md",
    ]


def test_balanced_parentheses_in_both_badge_targets() -> None:
    md = '[![CI](ci(1).svg "build")](project_(main) "status")'
    assert [link.target for link in extract_links(Path("README.md"), md)] == [
        "ci(1).svg",
        "project_(main)",
    ]


def test_angle_bracket_destinations_keep_parentheses_and_titles() -> None:
    md = (
        "[example](<(https://example.com/path_(foo))>) "
        '[guide](<foo(bar).md> "Title") '
        "[![badge](<badge(unpaired).svg>)](<docs/unclosed(.md>) "
        "[plain](ordinary.md)"
    )
    assert [link.target for link in extract_links(Path("README.md"), md)] == [
        "(https://example.com/path_(foo))",
        "foo(bar).md",
        "badge(unpaired).svg",
        "docs/unclosed(.md",
        "ordinary.md",
    ]


def test_parenthesised_reference_definition_is_not_a_destination() -> None:
    md = """[invalid] and [ordinary] and [angle]
[invalid]: (foo.md)
[ordinary]: (foo).md
[angle]: <(foo.md)>
"""
    assert [link.target for link in extract_links(Path("README.md"), md)] == [
        "(foo).md",
        "(foo.md)",
    ]


def test_unbalanced_parentheses_keep_first_closing_delimiter() -> None:
    md = "[partial](docs(v1) [next](ok.md) [extra](a.md))"
    assert [link.target for link in extract_links(Path("README.md"), md)] == [
        "docs(v1",
        "ok.md",
        "a.md",
    ]


def test_extract_links_badge_image_inside_link() -> None:
    text = (
        "[![CI](https://img.example/badge.svg)](https://example.com/actions) and [plain](docs.md)"
    )
    links = extract_links(Path("README.md"), text)
    assert [link.target for link in links] == [
        "https://img.example/badge.svg",
        "https://example.com/actions",
        "docs.md",
    ]


def test_setext_headings_produce_anchors():
    text = "My Heading\n==========\n\nSub Heading\n-----------\n"
    assert extract_anchors(text) == {"my-heading", "sub-heading"}


def test_setext_duplicate_suffixes():
    text = "Title\n=====\n\n# Title\n"
    assert extract_anchors(text) == {"title", "title-1"}


def test_thematic_break_is_not_a_heading():
    assert extract_anchors("Some text.\n\n---\n\nMore text.\n") == set()


def test_extract_links_decodes_html_entities_in_targets() -> None:
    text = "[search](https://example.com/search?a=1&amp;b=2) [docs](docs/guide&amp;reference.md)"
    links = extract_links(Path("README.md"), text)
    assert [link.target for link in links] == [
        "https://example.com/search?a=1&b=2",
        "docs/guide&reference.md",
    ]


def test_frontmatter_has_no_links_or_anchors() -> None:
    text = (
        "---\n"
        "# a YAML comment\n"
        "image: ![cover](cover.png)\n"
        "title: Getting started\n"
        "---\n"
        "# Install\n"
        "\n"
        "See [the guide](guide.md).\n"
        "\n"
        "---\n"
        "\n"
        "Next steps\n"
        "---\n"
    )
    assert extract_anchors(text) == {"install", "next-steps"}
    links = extract_links(Path("doc.md"), text)
    assert [(link.line_number, link.target) for link in links] == [(8, "guide.md")]


def test_frontmatter_can_end_with_dots_and_start_with_a_byte_order_mark() -> None:
    text = "\ufeff---\ntitle: Home\n...\n# Home\n"
    assert extract_anchors(text) == {"home"}


def test_text_between_thematic_breaks_is_not_frontmatter() -> None:
    # A blank line after the first --- makes it a break, as in Pandoc.
    text = "---\n\n# Title\n\n[a](a.md)\n\n---\n"
    assert extract_anchors(text) == {"title"}
    assert [link.target for link in extract_links(Path("doc.md"), text)] == ["a.md"]


def test_frontmatter_must_be_closed_and_come_first() -> None:
    unclosed = "---\n[a](a.md)\n# Title\n"
    assert extract_anchors(unclosed) == {"title"}
    assert [link.target for link in extract_links(Path("doc.md"), unclosed)] == ["a.md"]

    later = "Intro\n\n---\n[a](a.md)\n\n---\n"
    assert [link.target for link in extract_links(Path("doc.md"), later)] == ["a.md"]


def test_setext_inside_fence_ignored():
    assert extract_anchors("```\nHeading\n=======\n```\n") == set()


def test_extract_links_decodes_escaped_destination_characters() -> None:
    md = r"[file](file\(1\).md) [space](my\ file.md) [close](a\)b.md) [glob](docs/\*.md)"
    links = extract_links(Path("README.md"), md)
    assert [(link.target, link.raw_target) for link in links] == [
        ("file(1).md", r"file\(1\).md"),
        ("my file.md", r"my\ file.md"),
        ("a)b.md", r"a\)b.md"),
        ("docs/*.md", r"docs/\*.md"),
    ]


def test_extract_links_keeps_unescaped_destinations_unchanged() -> None:
    md = "[plain](docs/guide.md) [win](docs\\guide.md)"
    links = extract_links(Path("README.md"), md)
    assert [(link.target, link.raw_target) for link in links] == [
        ("docs/guide.md", None),
        ("docs\\guide.md", None),
    ]


def test_extract_links_skips_single_and_multiline_html_comments() -> None:
    md = """<!-- [Name](https://ignored-single.example) -->
[Before](before.md) <!-- [mid](https://ignored-inline.example) --> [After](after.md)
<!--
[Multiline](https://ignored-multi.example)
[ref-in-comment]: https://ignored-ref.example
-->
Use `<!-- [code](https://ignored-code.example) -->` safely.
[Final](final.md)
"""
    links = extract_links(Path("README.md"), md)
    assert [(link.target, link.line_number) for link in links] == [
        ("before.md", 2),
        ("after.md", 2),
        ("final.md", 8),
    ]


def test_html_anchors_on_any_element() -> None:
    md = """<dt id="Term">Term</dt><span NAME='alias'></span>
<div class="box" id = "Box" name="other"></div>
<custom-element
    id=details></custom-element>"""
    assert extract_anchors(md) == {"term", "alias", "box", "other", "details"}


def test_html_anchors_ignore_lookalikes_and_examples() -> None:
    md = """<a data-id="wrong" title="example name='fake'"></a>
<!-- <span id="hidden"></span> -->
`<div id="inline">`
```html
<dt id="fenced">
```
<h2 id="real">Heading</h2>"""
    assert extract_anchors(md) == {"real"}


def test_extract_links_skips_indented_code_blocks() -> None:
    md = "    [code](missing.md)\n\t[tab](missing.md)\n\n[real](target.md)"
    links = extract_links(Path("README.md"), md)
    assert [(link.target, link.line_number) for link in links] == [("target.md", 4)]


def test_extract_links_keeps_indented_paragraph_and_list_links() -> None:
    md = (
        "A paragraph\n    [continuation](paragraph.md)\n\n"
        "- list item\n    [continuation](list.md)\n\n"
        "    [same list](list2.md)\n\n"
        "      [nested code](missing.md)\n\n"
        "[outside](outside.md)"
    )
    assert [link.target for link in extract_links(Path("README.md"), md)] == [
        "paragraph.md",
        "list.md",
        "list2.md",
        "outside.md",
    ]


def test_extract_links_respects_escaped_brackets() -> None:
    md = r"\[literal](missing.md) [a\]b](target.md) \\[real](even.md)"
    assert [link.target for link in extract_links(Path("README.md"), md)] == [
        "target.md",
        "even.md",
    ]


def test_extract_links_skips_escaped_reference_uses() -> None:
    md = "[ref]: valid.md\n\n" + r"\[ref] [ref]"
    assert [link.target for link in extract_links(Path("README.md"), md)] == ["valid.md"]


def _links_and_anchors(*lines: str) -> tuple[list[tuple[int, str]], set[str]]:
    text = "\n".join(lines)
    links = extract_links(Path("doc.md"), text)
    return [(link.line_number, link.target) for link in links], extract_anchors(text)


HIDDEN = ["[hidden](hidden.md)", "# Hidden", "<!-- not a comment"]


@pytest.mark.parametrize(
    "fenced",
    [
        ["````markdown", "```", *HIDDEN, "````"],
        ["~~~", "```", *HIDDEN, "~~~"],
        ["```", "~~~", *HIDDEN, "```"],
        ["```", "```python", *HIDDEN, "```"],
        ["```", *HIDDEN, "`````"],
        ["   ```", *HIDDEN, "  ```  "],
    ],
    ids=["shorter", "other character", "other character 2", "info string", "longer", "indented"],
)
def test_only_a_matching_line_closes_a_fence(fenced: list[str]) -> None:
    links, anchors = _links_and_anchors(*fenced, "[seen](seen.md)", "# Seen")
    assert links == [(len(fenced) + 1, "seen.md")]
    assert anchors == {"seen"}


@pytest.mark.parametrize(
    "fenced",
    [
        ["- ```bash", *(f"  {line}" for line in HIDDEN), "  ```"],
        ["10. ~~~", *(f"    {line}" for line in HIDDEN), "    ~~~"],
        ["1. - ```", *(f"     {line}" for line in HIDDEN), "     ```"],
        ["- ```", *(f"  {line}" for line in HIDDEN)],
        ["- text", "  ```", *(f"  {line}" for line in HIDDEN)],
        ["-", "   ```", *(f"   {line}" for line in HIDDEN)],
        ["- ```{code-block} md", *(f"  {line}" for line in HIDDEN), "  ```"],
        ["- ~~~", "      ~~~", *(f"  {line}" for line in HIDDEN), "  ~~~"],
        ["- text", "", "  ~~~", "      ~~~", *(f"  {line}" for line in HIDDEN), "  ~~~"],
    ],
    ids=[
        "bullet",
        "number",
        "nested",
        "unclosed",
        "unclosed below text",
        "unclosed below a bare marker",
        "directive",
        "indented end",
        "indented end below text",
    ],
)
def test_a_fence_in_a_list_item_ends_there(fenced: list[str]) -> None:
    links, anchors = _links_and_anchors(*fenced, "- [seen](seen.md)", "", "# Seen")
    assert links == [(len(fenced) + 1, "seen.md")]
    assert anchors == {"seen"}


@pytest.mark.parametrize(
    "lines",
    [
        ["-     ~~~", "    [seen](seen.md)"],
        ["-     ~~~", "", "  [seen](seen.md)"],
        ["paragraph", "2. ~~~", "   [seen](seen.md)"],
        ["- paragraph", "  2. ~~~", "     [seen](seen.md)"],
        ["- text", "lazy", "  1. ~~~", "    [seen](seen.md)"],
        ["1. text", "lazy", "", "    [seen](seen.md)"],
        ["1. <!-- comment -->", "", "    [seen](seen.md)"],
        ["- <!--", "  -->", "", "    [seen](seen.md)"],
        ["- <!--", "  comment", "  --> text", "", "    [seen](seen.md)"],
        ["-", "    [seen](seen.md)"],
        ["- ~~~", "  ~~~", "text", "    ~~~", "[seen](seen.md)"],
        ["text", "    <!-- comment --> ~~~", "    ~~~", "[seen](seen.md)"],
        ["- text", "      ~~~", "  [seen](seen.md)"],
        ["- <!-- -->~~~", "  [seen](seen.md)"],
        ["<!-- -->```", "[seen](seen.md)"],
        ["- <!--", "  --> ~~~", "  [seen](seen.md)"],
    ],
    ids=[
        "indented code",
        "indented code and a blank line",
        "paragraph",
        "paragraph in a list",
        "lazy line",
        "lazy line and a blank line",
        "comment",
        "comment on two lines",
        "comment on three lines",
        "bare marker",
        "below a line of text",
        "below a comment in a line of text",
        "below a line of text in a list",
        "behind a comment in a list",
        "behind a comment",
        "behind a comment on two lines",
    ],
)
def test_a_line_that_opens_no_list_fence_hides_nothing(lines: list[str]) -> None:
    links, anchors = _links_and_anchors(*lines, "", "[after](after.md)", "", "# Seen")
    assert links == [(len(lines), "seen.md"), (len(lines) + 2, "after.md")]
    assert anchors == {"seen"}


@pytest.mark.parametrize(
    "quoted",
    [
        ["> ~~~"],
        ["> ~~~", "  > code"],
        ["> > ```", "  > > code"],
        ["> text", "  > # Quoted"],
        [">"],
    ],
    ids=["fence", "line in a fence", "nested quote", "heading", "blank"],
)
@pytest.mark.parametrize("marker", ["-", "10."])
def test_a_line_below_a_quote_without_open_text_leaves_the_list(
    marker: str, quoted: list[str]
) -> None:
    inner = [" " * len(marker) + line[1:] for line in quoted[1:]]
    lines = [f"{marker} {quoted[0]}", *inner, "text", "  ~~~", *HIDDEN, "~~~"]
    links, anchors = _links_and_anchors(*lines, "", "[seen](seen.md)", "", "# Seen")
    assert links == [(len(lines) + 2, "seen.md")]
    assert anchors - {"quoted"} == {"seen"}


def test_a_line_below_quoted_text_stays_in_the_list() -> None:
    lines = ["- > text", "lazy", "  ~~~", *(f"  {line}" for line in HIDDEN)]
    links, anchors = _links_and_anchors(*lines, "[seen](seen.md)", "", "# Seen")
    assert links == [(len(lines) + 1, "seen.md")]
    assert anchors == {"seen"}


@pytest.mark.parametrize(
    "fenced", [["- > > ~~~"], ["- > ~~~", "  > > ~~~", "  > ~~~"]], ids=["nested", "quote as code"]
)
def test_quoted_text_below_a_quoted_fence_stays_in_the_list(fenced: list[str]) -> None:
    lines = [*fenced, "  > text", "lazy", "  ~~~", "  [hidden](hidden.md)", "[seen](seen.md)"]
    assert _links_and_anchors(*lines)[0] == [(len(lines), "seen.md")]


def test_a_comment_with_text_behind_it_is_no_paragraph() -> None:
    lines = ("<!-- -->~~~", "    [code](code.md)", "", "[seen](seen.md)")
    assert _links_and_anchors(*lines)[0] == [(4, "seen.md")]


def test_a_blank_line_ends_an_empty_list_item() -> None:
    fenced = ("- ", "", "  ~~~", "[hidden](hidden.md)", "# Hidden", "~~~")
    links, anchors = _links_and_anchors(*fenced, "", "[seen](seen.md)", "# Seen")
    assert links == [(8, "seen.md")]
    assert anchors == {"seen"}


@pytest.mark.parametrize(
    "above",
    [["!!! note"], ["??? note", "    text"], ['=== "Tab"'], ["Term", ":   text"], ["[^1]: text"]],
    ids=["admonition", "text in an admonition", "tab", "definition", "footnote"],
)
def test_a_fence_four_spaces_in_a_block_hides_its_lines(above: list[str]) -> None:
    lines = [*above, "    ~~~", *(f"    {line}" for line in HIDDEN), "    ~~~"]
    links, anchors = _links_and_anchors(*lines, "", "[seen](seen.md)", "", "# Seen")
    assert links == [(len(lines) + 2, "seen.md")]
    assert anchors - {"fn:1"} == {"seen"}


def test_a_dash_below_a_line_of_text_opens_no_list_item() -> None:
    links, anchors = _links_and_anchors("Title", "-", "    [code](code.md)")
    assert (links, anchors) == ([], {"title"})


def test_a_number_that_continues_a_paragraph_does_not_keep_a_comment() -> None:
    lines = ("paragraph", "2. ~~~", "   <!-- [hidden](hidden.md) -->", "", "[seen](seen.md)")
    assert _links_and_anchors(*lines)[0] == [(5, "seen.md")]


def test_a_directive_on_the_line_of_a_list_marker_has_its_anchors() -> None:
    lines = ("- ```{note}", "  :name: named", "  (label)=", "  ```", "", "# Seen")
    assert _links_and_anchors(*lines)[1] == {"named", "label", "seen"}


def test_inline_code_with_three_backticks_does_not_open_a_fence() -> None:
    links, anchors = _links_and_anchors("```code``` and [a link](a.md)", "# Title")
    assert links == [(1, "a.md")]
    assert anchors == {"title"}


@pytest.mark.parametrize(
    "markdown",
    [
        "<!--\n```bash\n-->\n\n## After\n",
        "> <!--\n> ~~~\n> -->\n\n## After\n",
        "> <!--\n```\nx\n```\n## After\n",
    ],
)
def test_commented_out_fence_does_not_hide_later_headings(markdown):
    assert "after" in extract_anchors(markdown)


def test_commented_out_heading_is_not_an_anchor():
    assert extract_anchors("<!--\n## Gone\n-->\n## Kept\n") == {"kept"}


@pytest.mark.parametrize(
    "markdown",
    ["```\n<!--\n```\n## After\n", "    <!--\n\n## After\n", "Use `<!--` here.\n## After\n"],
)
def test_literal_comment_marker_does_not_hide_headings(markdown):
    assert "after" in extract_anchors(markdown)


def test_html_after_a_comment_block_still_gives_anchors():
    assert extract_anchors('<!--\nhidden\n--> <a id="kept"></a>\n') == {"kept"}


@pytest.mark.parametrize("tag", ["script", "style", "pre", "textarea"])
def test_comment_marker_in_raw_text_block_does_not_hide_headings(tag):
    assert "after" in extract_anchors(f"<{tag}>\n<!--\n</{tag}>\n\n## After\n")


@pytest.mark.parametrize(
    "body", ["## Hidden", "```\n## Hidden\n```", "Hidden\n---"], ids=["atx", "fenced", "setext"]
)
def test_raw_text_block_has_no_markdown_headings(body):
    assert extract_anchors(f"<pre>\n{body}\n</pre>\n\n## After\n") == {"after"}


def test_html_anchor_inside_pre_block_still_counts():
    assert extract_anchors('<pre>\n<a id="kept"></a>\n</pre>\n') == {"kept"}


@pytest.mark.parametrize("tag", ["script", "style", "pre", "textarea"])
def test_unclosed_raw_text_ends_with_list_item(tag):
    markdown = f"- item\n  <{tag}>\n  ## Hidden\n\n## After\n"
    assert extract_anchors(markdown) == {"after"}


@pytest.mark.parametrize("quote", ['"', "'"])
def test_multiline_quoted_attribute_comment_marker_is_literal(quote):
    markdown = f"<div title={quote}first\n<!--\nsecond{quote}>\n</div>\n\n## After\n"
    assert extract_anchors(markdown) == {"after"}


def test_blank_line_does_not_end_raw_text_in_same_list_item():
    markdown = "- item\n  <pre>\n\n  ## Hidden\n  </pre>\n\n## After\n"
    assert extract_anchors(markdown) == {"after"}


def test_comment_after_multiline_attribute_still_hides_heading():
    markdown = '<div title="first\n<!--\nsecond">\n</div>\n\n<!--\n## Hidden\n-->\n## After\n'
    assert extract_anchors(markdown) == {"after"}


def test_indented_raw_text_outside_list_stays_open():
    markdown = "  <pre>\n\n## Hidden\n</pre>\n\n## After\n"
    assert extract_anchors(markdown) == {"after"}


@pytest.mark.parametrize("prefix", ["", "> "])
def test_quote_like_line_inside_list_raw_text_is_not_a_heading(prefix):
    markdown = "\n".join(
        prefix + line for line in ["- item", "  <pre>", "  > ## Hidden", "  </pre>"]
    )
    assert extract_anchors(markdown + "\n\n## After\n") == {"after"}


@pytest.mark.parametrize(
    "opening", ['<div title="first', '<tag attr="x', '- item\n  <div title="first']
)
def test_blank_line_ends_unfinished_html_attribute_block(opening):
    assert extract_anchors(opening + "\n\n## After\n") == {"after"}


def test_list_dedent_ends_unfinished_html_attribute_without_blank():
    assert extract_anchors('- item\n  <div title="first\n## After\n') == {"after"}


@pytest.mark.parametrize("opening", ["<div", '<div title="x"'])
def test_multiline_attribute_starts_on_later_tag_line(opening):
    markdown = f'{opening}\n data-info="first\n<!--\nsecond">\n</div>\n\n## After\n'
    assert extract_anchors(markdown) == {"after"}


def test_list_dedent_comment_is_not_part_of_attribute():
    markdown = '- item\n  <div x="one\n<!--\n  two">\n\n## After\n'
    assert extract_anchors(markdown) == set()


@pytest.mark.parametrize("opening", ['<tag attr="x', "<tag"])
def test_incomplete_nonblock_tag_does_not_hide_heading(opening):
    assert extract_anchors(opening + "\n## After\n") == {"after"}


def test_inline_tag_does_not_protect_block_comment():
    markdown = '<span title="first\n<!--\nsecond">text</span>\n\n## After\n'
    assert extract_anchors(markdown) == set()


@pytest.mark.parametrize("block", ["```\ncode\n```", "> quote", ">", "~~~\n- literal\n~~~"])
def test_top_level_block_exits_list_before_raw_html(block):
    markdown = f"- item\n\n{block}\n\n  <pre>\n## Hidden\n</pre>\n\n## After\n"
    assert extract_anchors(markdown) == {"after"}


@pytest.mark.parametrize("marker", ["2.", "2)", "10.", "0002."])
def test_ordered_marker_cannot_interrupt_paragraph_before_raw_html(marker):
    markdown = f"paragraph\n{marker} <pre>\n   ## Visible\n\n## After\n"
    assert extract_anchors(markdown) == {"visible", "after"}


@pytest.mark.parametrize(
    "before,marker",
    [
        ("paragraph\n\n", "2."),
        ("paragraph\n", "1."),
        ("1. item\n", "2."),
        ("1) item\n", "2)"),
        ("1. item\n", "2)"),
        ("- item\n", "2."),
        (" 1. item\n", "2."),
        ("## Title\n", "2."),
    ],
)
def test_ordered_marker_can_start_after_block_or_continue_list(before, marker):
    markdown = f"{before}{marker} <pre>\n   ## Hidden\n\n## After\n"
    expected = {"after", "title"} if before.startswith("##") else {"after"}
    assert extract_anchors(markdown) == expected


def test_ordered_marker_paragraph_context_inside_blockquote():
    markdown = "> paragraph\n> 2. <pre>\n>    ## Visible\n\n## After\n"
    assert extract_anchors(markdown) == {"visible", "after"}


def test_ordered_marker_paragraph_context_inside_list():
    markdown = "- paragraph\n  2. <pre>\n  ## Visible\n\n## After\n"
    assert extract_anchors(markdown) == {"visible", "after"}


def test_ordered_marker_can_start_nested_list_after_blank():
    markdown = "- paragraph\n\n  2. <pre>\n     ## Hidden\n\n## After\n"
    assert extract_anchors(markdown) == {"after"}


@pytest.mark.parametrize("before, expected", [("paragraph\n", set()), ("paragraph\n\n", {"after"})])
def test_ordered_marker_paragraph_context_for_multiline_attribute(before, expected):
    markdown = before + '2. <div title="first\n   <!--\n   second">\n\n## After\n'
    assert extract_anchors(markdown) == expected


@pytest.mark.parametrize(
    "prefix", ["paragraph\n[x]: target\n", "[x]: target\n", "[x]: target\n[y]: target\n"]
)
def test_reference_like_lines_do_not_interrupt_paragraph(prefix):
    assert extract_anchors(prefix + "2. <pre>\n   ## Visible\n\n## After\n") == {"visible", "after"}


def test_blank_line_after_definition_allows_ordered_list():
    markdown = "[x]: target\n\n2. <pre>\n   ## Hidden\n\n## After\n"
    assert extract_anchors(markdown) == {"after"}


@pytest.mark.parametrize("lazy", ["lazy", "  lazy", "[x]: target"])
def test_lazy_list_paragraph_before_raw_html(lazy):
    assert extract_anchors(f"- item\n{lazy}\n  <pre>\n# After\n") == {"after"}


@pytest.mark.parametrize("lazy", ["lazy", "  lazy"])
def test_lazy_list_paragraph_before_multiline_attribute(lazy):
    markdown = f'- item\n{lazy}\n  <div x="open\n<!--\nsecond">\n\n## After\n'
    assert extract_anchors(markdown) == set()


@pytest.mark.parametrize("marker,indent", [("-", 2), ("+", 2), ("*", 2), ("2.", 3), ("1)", 3)])
def test_bare_list_marker_tracks_raw_html_indent(marker, indent):
    markdown = marker + "\n" + " " * indent + "<pre>\n# After\n"
    assert extract_anchors(markdown) == {"after"}


@pytest.mark.parametrize("marker", ["٢.", "２.", "२."])
def test_non_ascii_ordered_digits_are_prose(marker):
    markdown = f"{marker} <pre>\n   ## Visible\n\n## After\n"
    assert extract_anchors(markdown) == {"visible", "after"}


def test_lazy_list_paragraph_ends_at_top_level_block():
    markdown = "- item\nlazy\n```\ncode\n```\n  <pre>\n## Hidden\n</pre>\n\n## After\n"
    assert extract_anchors(markdown) == {"after"}


def test_deep_blockquote_does_not_change_heading():
    assert extract_anchors("> " * 32000 + "## Visible\n\n## After\n") == {"visible", "after"}


def test_non_ascii_ordered_digits_do_not_change_link_code_indent():
    unicode_prose = "٢. item\n\n    [hidden](missing.md)\n\n[real](real.md)"
    ascii_list = "2. item\n\n    [visible](valid.md)\n\n[real](real.md)"
    assert [link.target for link in extract_links(Path("README.md"), unicode_prose)] == ["real.md"]
    assert [link.target for link in extract_links(Path("README.md"), ascii_list)] == [
        "valid.md",
        "real.md",
    ]


def test_nested_lazy_list_paragraph_keeps_inner_indent():
    markdown = "- item\n  - nested\nlazy\n    <pre>\n  # Hidden\n\n# After\n"
    assert extract_anchors(markdown) == {"hidden", "after"}


@pytest.mark.parametrize("marker,indent", [("-", 2), ("2.", 3)])
def test_blank_line_after_bare_list_marker_ends_empty_item(marker, indent):
    markdown = marker + "\n\n" + " " * indent + "<pre>\n# After\n"
    assert extract_anchors(markdown) == set()


def test_single_hyphen_after_reference_only_paragraph_is_text():
    markdown = "[x]: target\n-\n2. <pre>\n   ## Visible\n\n## After\n"
    assert {"visible", "after"} <= extract_anchors(markdown)


def test_two_single_hyphens_after_reference_only_paragraph_not_empty_list():
    markdown = "[x]: target\n-\n-\n  <pre>\n# After\n"
    assert "after" not in extract_anchors(markdown)


def test_standalone_equals_keeps_paragraph_before_bare_ordered_marker():
    assert "after" not in extract_anchors("=\n1.\n   <pre>\n# After\n")


@pytest.mark.parametrize("lazy", ["===", "--"])
def test_lazy_setext_like_text_preserves_raw_html_boundary(lazy):
    assert "after" in extract_anchors(f"- item\n{lazy}\n  <pre>\n# After\n")


def test_true_thematic_break_exits_list_before_raw_html():
    assert "after" not in extract_anchors("- item\n---\n  <pre>\n# After\n")


@pytest.mark.parametrize("prefix", ["-", "*", "+", "1.", "9."])
def test_deep_nested_list_markers_keep_target_heading(prefix):
    assert "after" in extract_anchors((prefix + " ") * 4096 + "item\n# After\n")


def test_links_to_template_expressions_are_skipped() -> None:
    markdown = """[a]({{base}}/guide.md) [b](<{{ url }}/guide.md>) [c](<{% link guide.md %}>)
![d]({{assets}}/logo.png) <a href="{{ url_for('page') }}">e</a> <img src="{% static 'x.png' %}">
[f](https://{{host}}/docs) <https://{{host}}/docs> [g][ref]
[h](missing.md) [i {{name}}](other.md) [j]({one}.md)

[ref]: {{base}}/guide.md
"""
    targets = [link.target for link in extract_links(Path("doc.md"), markdown)]
    assert targets == ["missing.md", "other.md", "{one}.md"]


def test_links_in_a_colon_fenced_code_directive_are_code() -> None:
    markdown = ":::{note}\n[a](a.md)\n:::\n:::{code-block} md\n[b](b.md)\n:::\n[c](c.md)\n"
    assert [link.target for link in extract_links(Path("doc.md"), markdown)] == ["a.md", "c.md"]
    # Unclosed, it ends with its list item.
    markdown = "- item\n\n  :::{code-block} md\n  [a](a.md)\n\n[b](b.md)\n<!-- [c](c.md) -->\n"
    assert [link.target for link in extract_links(Path("doc.md"), markdown)] == ["b.md"]
    # Outside a list, a line further left than the opening is still code.
    markdown = "  :::{code-block} md\n<!--\n  :::\n-->\n[c](c.md)\n"
    assert [link.target for link in extract_links(Path("doc.md"), markdown)] == ["c.md"]
    # In a list item its indentation counts from the item, however deep the item is.
    markdown = "10. item\n\n    :::{code-block} md\n    <!--\n    :::\n\n[d](d.md)\n"
    assert [link.target for link in extract_links(Path("doc.md"), markdown)] == ["d.md"]
    # The innermost of several items on one line counts.
    markdown = (
        "- - item\n\n    :::{code-block} md\n    text\n\n"
        "  <!--\n  :::\n  [e](e.md)\n  -->\n\n[f](f.md)\n"
    )
    assert [link.target for link in extract_links(Path("doc.md"), markdown)] == ["f.md"]


@pytest.mark.parametrize(
    ("markdown", "expected"),
    [
        ("(My-Target)=\n# Title\n", {"my-target", "title"}),
        (
            "Text\n(fig.1:a_b)=\n\n> (quoted)=\n> # In a quote",
            {"fig.1:a_b", "fig-1-a-b", "quoted", "in-a-quote"},
        ),
        ("(label)=\n---\n# Label", {"label"}),
        ("See (label)= here, `(code)=`\n\n    (indented)=\n\n()=", set()),
        ("```md\n(label)=\n```", set()),
        (
            "```{figure} a.png\n:alt: A\n:name: Fig-A\n\nCaption\n:name: not-an-option\n```",
            {"fig-a"},
        ),
        (
            '~~~{math}\n:name: "eq-1"\nx\n~~~\n\n> ```{table}\n> :name: tab-1\n> ```',
            {"eq-1", "tab-1"},
        ),
        (":::{note} Title\n:class: tip\n:name: note-1\n# Inside\n:::", {"note-1", "inside"}),
        (":::{note}\n\n:name: after-a-blank-line\n:::\n\n:name: no-directive", set()),
        # The body of a directive can hold targets and other directives.
        (
            "````{margin}\n(in-margin)=\n```{figure} a.png\n:name: nested\n```\n````\n# End",
            {"in-margin", "nested", "end"},
        ),
        ("::::{grid}\n:::{card}\n:name: card-1\n:::\n::::", {"card-1"}),
        # Examples of the syntax are code.
        (
            "````{code-block} md\n:name: listing\n\n(shown)=\n```{note}\n:name: shown\n```\n````",
            {"listing"},
        ),
        (
            "````md\n```{figure} a.png\n:name: shown\n```\n:::{note}\n:name: shown-too\n:::\n````",
            set(),
        ),
        ("<!--\n(hidden)=\n:::{note}\n:name: hidden-too\n:::\n-->", set()),
        ("````{note}\n```text\n(shown)=\n```\n(real)=\n````", {"real"}),
        (
            "````{note}\n```{code-block} md\n:name: listing\n\n(shown)=\n:name: shown\n```\n````",
            {"listing"},
        ),
        ("````{note}\n\n<!--\n(hidden)=\n-->\n(real)=\n````", {"real"}),
        (
            ":::{code-block} text\n:name: listing\n\n(shown)=\n# Shown\n:::\n(real)=\n# End",
            {"listing", "real", "end"},
        ),
        ("    :::{note}\n    :name: shown\n    :::", set()),
        ("    ```{note}\n    :name: shown\n    ```", set()),
        # The indentation of code counts from the list item, not from the start of the line.
        (
            "10. Item\n\n    :::{note}\n    :name: note-1\n    :::\n\n    (real)=\n\n"
            "    ```{figure} a.png\n    :name: fig-1\n    ```\n\n        (shown)=\n",
            {"note-1", "real", "fig-1"},
        ),
        (
            "- (in-item)=\n  # H\n1. ```{figure} a.png\n   :name: fig-2\n   ```",
            {"in-item", "h", "fig-2"},
        ),
        ("Text\n    (continued)=", set()),
        # What opens no code directive hides nothing after it.
        ("    :::{code-block} md\n    (shown)=\n\n# After", {"after"}),
        (":::{code-block\n# After", {"after"}),
        ("- item\n:::\n  <pre>\n# After", {"after"}),
        ("- item\n\n  :::{code-block} md\n  # Shown\n\n# After", {"after"}),
        ("> - item\n>\n>   :::{code-block} md\n>   # Shown\n>\n> # After", {"after"}),
        # A label is linked by its name or by the id that docutils makes of it.
        (
            "(My Figure)=\n(1. my.figure_)=\n(my_label)=",
            {"my figure", "my-figure", "1. my.figure_", "my_label", "my-label"},
        ),
        (":::{note}\n:name: Café (new)\n:::", {"café (new)", "cafe-new"}),
        (
            "(Straße)=\n(Smørrebrød)=\n(Łódź)=",
            {"straße", "strasze", "smørrebrød", "smorrebrod", "łódź", "lodz"},
        ),
        # A code span opens no directive.
        ("```{note}```\n:name: shown", set()),
    ],
)
def test_myst_targets_and_directive_names_are_anchors(markdown: str, expected: set[str]) -> None:
    assert extract_anchors(markdown) == expected


def test_deeply_nested_myst_directives_take_linear_time() -> None:
    markdown = "(first)=\n" + "```{note}\n" * 20_000
    start = time.perf_counter()
    assert extract_anchors(markdown) == {"first"}
    assert time.perf_counter() - start < 2


def test_mdbook_includes_are_read_without_their_range() -> None:
    markdown = r"""---
title: "{{#include title.md}}"
---
{{#include a.md}} and {{ #include dir/b.rs:2:10 }}
{{#rustdoc_include c.rs:setup}} {{#playground d.rs editable}} {{#include "my \"e\".md":3}}
\{{#include escaped.md}} {{#include also-escaped.md}}
{{#title Not a file}} {{#include {{ name }}.md}} `{{#include in-code.md}}`
<!-- {{#include comment.md}} -->

```rust
{{#include listing.rs}}
```
{{#include
next-line.md}} {{#include wrapped.md:2:
}} `{{#include
in-long-code.md}}`
"""
    outside = {(4, "a.md"), (4, "dir/b.rs"), (5, "c.rs"), (5, "d.rs"), (5, 'my "e".md')}
    outside |= {(13, "next-line.md"), (14, "wrapped.md")}
    # mdBook reads a page before its Markdown, so there code and comments make no difference.
    in_book = {(2, "title.md"), (7, "in-code.md"), (8, "comment.md"), (11, "listing.rs")}
    in_book.add((15, "in-long-code.md"))
    for is_book, expected in ((False, outside), (True, outside | in_book)):
        links = extract_mdbook_includes(Path("doc.md"), markdown, is_book=is_book)
        assert {(link.line_number, link.target) for link in links} == expected


def test_mdbook_includes_in_link_titles_outside_a_book() -> None:
    markdown = (
        '[a](target.md "{{#include inline.rs}}")\n'
        '[ref]: target.md "{{#include reference.rs}}"\n'
        "`{{#include code.rs}}`\n"
    )
    links = extract_mdbook_includes(Path("doc.md"), markdown, is_book=False)
    assert [(link.line_number, link.target) for link in links] == [
        (1, "inline.rs"),
        (2, "reference.rs"),
    ]


def test_snippets_are_read_without_their_lines_or_section() -> None:
    markdown = """--8<-- "a.md"
- item

    -8<- 'b.md:4:6'

--8<-- "c.md:1:3,5:6"
--8<-- "d.md:part"
;--8<-- "escaped.md"
--8<-- "; off.md"
--8<-- "https://example.com/e.md"
--8<-- "{{ name }}.md"
text --8<-- "not-on-its-own-line.md"
# --8<-- [start:part]

```python
--8<-- "code.py"
```

---8<---
block-1.md

; off.md
block-2.md:7
---8<---

<!--
--8<-- "comment.md"
-->

`
--8<-- "long-code.md"
`

`code`--8<-- "beside-code.md"

---8<---
not-closed.md
"""
    outside = [(1, "a.md"), (4, "b.md"), (6, "c.md"), (7, "d.md")]
    site = [(16, "code.py"), (20, "block-1.md"), (23, "block-2.md")]
    site += [(27, "comment.md"), (31, "long-code.md"), (37, "not-closed.md")]
    for is_site, only_in_a_site in ((False, []), (True, site)):
        links = extract_snippets(Path("doc.md"), markdown, is_site=is_site)
        assert [(link.line_number, link.target) for link in links] == outside + only_in_a_site


@pytest.mark.parametrize(
    ("written", "path"),
    [
        ("part:one.md", "part:one.md"),
        ("part:one.md:2:3", "part:one.md"),
        ("part:1:intro", "part:1"),
        ("part-1:-3:-1,5", "part-1"),
        ("part.md :2:3", "part.md"),
        ("part.md :intro", "part.md"),
        ("LICENSE", "LICENSE"),
        ("HTTPS://example.com/part.md", None),
        ("Http://example.com/part.md", None),
    ],
)
def test_the_path_of_a_snippet(written: str, path: str | None) -> None:
    links = extract_snippets(Path("doc.md"), f'--8<-- "{written}"\n')
    assert [link.target for link in links] == ([path] if path else [])


def test_unfinished_transclusions_take_linear_time() -> None:
    start = time.perf_counter()
    for text in (
        "{{#include a" * 20_000,
        "{{#include\n" * 20_000,
        "{{#include " + "a" * 100_000,
        "\\{{#" * 40_000,
        '--8<-- "a' * 20_000,
        "`\n{{#include" * 20_000,
        "-" * 200_000,
    ):
        assert extract_mdbook_includes(Path("doc.md"), text, is_book=True) == []
        assert extract_snippets(Path("doc.md"), text, is_site=True) == []
    assert time.perf_counter() - start < 5


def test_mdx_is_read_without_its_javascript() -> None:
    page = """---
title: {x
---
import {
  a,

  b
} from "./b"

export const Box = () => (
  <a href="./export.md">

  don't {x}</a>
)

# Title {/* #my-id */}
## Two {#two}

{/* [x](./comment.md)

[x](./comment2.md) */}
Text {count} [x](./expression.md) `{` [x](./code.md) \\{ [x](./escaped.md) } {"}"} [x](./string.md)
<Card title="a { b" href={url}>
    [x](./indented.md)

    ```js
    [x](./fence.md) {
    ```
</Card>
[x](./after.md) {`}`} [x](./template.md) {
[x](./unclosed.md)
"""
    text = without_mdx_code(page)
    lines = page.splitlines()
    links = extract_links(Path("page.mdx"), text)
    assert [link.target for link in links] == [
        "./expression.md",
        "./code.md",
        "./escaped.md",
        "./string.md",
        "./indented.md",
        "./after.md",
        "./template.md",
        "./unclosed.md",
    ]
    assert all(link.target in lines[link.line_number - 1] for link in links)
    assert extract_anchors(text) == {"title", "my-id", "two"}


@pytest.mark.parametrize(
    "code",
    [
        "{ /}/.test('[x](./code.md)') }",
        "{ x.replace(/[}/]\\}/g, '[x](./code.md)') }",
        "{ x => /}/.test('[x](./code.md)') }",
        "{  /}/.test('[x](./code.md)') }",
        "{ f(\n    /}}/, '[x](./code.md)') }",
        "{ () => { return\t/}}/.test('[x](./code.md)') } }",
        "{ /* } */ '[x](./code.md)' }",
        "{ `outer ${`inner }`}` + '[x](./code.md)' }",
        "{ `${ { a: `}` }.a }\\`}` + '[x](./code.md)' }",
        "{ `{\n\n[x](./code.md)` }",
        "{ <p>the ` key, [x](./code.md)</p> }",
        "{ <a href='https://x.y'>/{a}/ [x](./code.md)</a> }",
        "{ // don't {\n <A.b c={ `}` } d='\\'>{/* } */}<b title=\"/>\" />` [x](./code.md)</A.b> }",
        "{ [<>{ `${ <i>}</i> }` } ` [x](./code.md)</>, a < b, /`/] }",
        "> ~~~js\n> {\n> ~~~\n",
        "- > ~~~js\n  > {\n  > ~~~\n",
        "> > ```js\n> > {\n",
        '> ~~~mdx\n> { "[x](./code.md)" }\n> ~~~\n',
        '<Card title="[x](./code.md)" />',
        '<Card title= "[x](./code.md)" />',
        '<Card title =\n  "a > [x](./code.md)" />',
        '<Card data-href="[x](./code.md)" />',
        '<Card href="[x](./code.md)" />',
        '<a data-href="[x](./code.md)" />',
        "<Card title='<a href=\"./code.md\">x</a> <https://x.y/code.md>' />",
        "<Card title='<img src=\"./code.md\">' />",
        '<a name="[x](./code.md)" />',
        "<a id='a' title=' href=\"./code.md\"'>a</a>",
        "<Card\n  title='{ [x](./code.md)\n  [x][ref]'\n/>\n\n[ref]: ./code.md\n",
    ],
)
def test_mdx_code_and_attributes_hide_no_link_and_hold_none(code: str) -> None:
    page = f"{code}\n\n[x](./after.md) }}\n"
    links = extract_links(Path("page.mdx"), without_mdx_code(page))
    assert [(link.target, link.line_number) for link in links] == [
        ("./after.md", page[: page.index("./after")].count("\n") + 1)
    ]


def test_a_backtick_in_the_text_of_an_mdx_tag_starts_no_template() -> None:
    page = "{<p>Press the ` key.</p>}\n\n[x](./after.md)\n\n{`value`}\n"
    links = extract_links(Path("page.mdx"), without_mdx_code(page))
    assert [link.target for link in links] == ["./after.md"]


def test_mdx_links_in_attributes_are_read() -> None:
    page = (
        '<b\n/> <a href="[x](./a=1.md)">a</a> <a href="./[slug].md">a</a>'
        ' <a id="a" href = "./[id].md">a</a>'
        " <img alt=\"[x](./no.md)\" src='./a.png' />"
        ' c="[x](./b.md)"\n'
    )
    links = extract_links(Path("page.mdx"), without_mdx_code(page))
    assert [link.target for link in links] == [
        "[x](./a=1.md)",
        "./[slug].md",
        "./[id].md",
        "./a.png",
        "./b.md",
    ]


def test_mdx_comment_is_an_id_only_in_a_heading() -> None:
    page = """{/* #note */}
Text {/* #text */} {#attribute}

- # In a list {/* #list */}

> ## In a quote {#quote}

Underlined {/* #under */}
---

- > Underlined in a quote {/* #both */}
  > ---

Not underlined {/* #rule */}
> ---

{/* #alone */}
---

> {#bare}
> ---

{
/* #lines */
}

[x](./after.md)
"""
    text = without_mdx_code(page)
    assert extract_anchors(text) >= {"list", "quote", "under", "both"}
    assert not extract_anchors(text) & {
        *("note", "text", "attribute", "lines", "rule", "alone", "bare"),
    }
    assert [link.line_number for link in extract_links(Path("page.mdx"), text)] == [27]


def test_unfinished_mdx_takes_linear_time() -> None:
    start = time.perf_counter()
    for text in (
        "{" * 50_000,
        "export (\n\n" * 10_000,
        "{`" * 20_000,
        "{'" * 20_000,
        "{/*" * 20_000,
        "{x\n" * 20_000,
        "`a\n\n" * 20_000,
        '="' * 50_000,
        "a {b} `c` " * 300_000,
        "# {#a} " * 20_000,
        "<a =\"'" * 20_000,
        "{=/[" * 2_000,
        "{" + "=/[" * 20_000,
        "{" + "= \n" * 20_000,
        "<a " + "href " * 50_000,
        "<a " + "= " * 50_000,
        "<a =" + " " * 200_000,
        "{`" + "\\`" * 50_000,
        "{'" + "\\'" * 50_000,
        "{`${" * 20_000,
        "{<a>" * 20_000,
        "{(/*;*/" * 10_000,
    ):
        without_mdx_code(text)
    assert time.perf_counter() - start < 10


@pytest.mark.parametrize(
    "fenced",
    [
        "- ```js\n  import {\n\n  } from 'x'\n  ```",
        "- text\n  more text\n  ```js\n  {\n\n  ```",
        "1. - ```js\n     {\n\n     ```",
        "-   text\n\n    more text\n    ```js\n    {\n\n    ```",
        "- text\n\n      ```js\n      {\n\n      ```",
        "- ```js\n  {",
        "<Card>\n    text\n    ```js\n    {\n\n    [x](./code.md)\n    ```\n</Card>",
        "- a\n\n          - b\n          - c\n\n        ```js\n        {\n\n        ```",
        "<Card>\n        - ```js\n          {\n\n          [x](./code.md)\n          ```\n</Card>",
    ],
)
def test_mdx_after_a_fence_in_a_list_or_a_tag_is_still_read(fenced: str) -> None:
    page = f"{fenced}\n\n[x](./after.md) {{'[x](./string.md)'}}\n\n## Two {{/* #two */}}\n"
    text = without_mdx_code(page)
    links = extract_links(Path("page.mdx"), text)
    assert [(link.target, link.line_number) for link in links] == [
        ("./after.md", page[: page.index("./after")].count("\n") + 1)
    ]
    assert extract_anchors(text) == {"two"}


def test_mdx_headings_and_links_are_read_at_any_depth_of_a_list() -> None:
    page = """1. one
   - two

     ## Deep {/* #deep */}
     [x](./below.md)

     [x](./next.md)

     ```md
     [x](./fence.md)
     ```

<Card>
        ## Tag

        [x](./tag.md)
</Card>
"""
    text = without_mdx_code(page)
    targets = [link.target for link in extract_links(Path("page.mdx"), text)]
    assert targets == ["./below.md", "./next.md", "./tag.md"]
    assert extract_anchors(text) == {"deep", "tag"}
