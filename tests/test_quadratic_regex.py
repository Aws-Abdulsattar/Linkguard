"""Regression tests for issue #128: pathological lines must stay linear."""

import time
from pathlib import Path

from linkguard.parser import extract_anchors, extract_links, slugify_heading

SIZE = 32000
BUDGET = 2.0


def test_link_extraction_with_unmatched_brackets() -> None:
    markdown = "[" * SIZE
    start = time.perf_counter()
    assert extract_links(Path("doc.md"), markdown) == []
    assert time.perf_counter() - start < BUDGET


def test_heading_slugification_with_unmatched_brackets() -> None:
    markdown = "[" * SIZE
    start = time.perf_counter()
    assert slugify_heading(markdown) == ""
    assert time.perf_counter() - start < BUDGET


def test_html_fragment_with_unmatched_brackets() -> None:
    # Repeated "<a " openings exercise the quadratic suffix scan in the old pattern.
    markdown = "<a " * SIZE
    start = time.perf_counter()
    assert extract_links(Path("doc.md"), markdown) == []
    assert time.perf_counter() - start < BUDGET


def test_repeated_emphasis_openings_in_a_heading() -> None:
    # Repeated "_a " openings exercise the quadratic suffix scan in the old pattern.
    markdown = "# " + "_a " * SIZE
    start = time.perf_counter()
    assert extract_anchors(markdown) == {"_a-" * (SIZE - 1) + "_a"}
    assert time.perf_counter() - start < BUDGET


def test_heading_with_many_opening_brackets_and_one_closing_bracket() -> None:
    for markdown in ("[" * SIZE + "]", "]" + "[" * SIZE):
        start = time.perf_counter()
        assert slugify_heading(markdown) == ""
        assert time.perf_counter() - start < BUDGET


def test_heading_with_unfinished_destination() -> None:
    # Every "[" shares the same "(" destination; caching target_end keeps this linear.
    markdown = "[" * SIZE + "](" + "a" * SIZE
    start = time.perf_counter()
    assert slugify_heading(markdown) == "a" * SIZE
    assert time.perf_counter() - start < BUDGET


def test_html_link_after_stray_quote_in_attribute() -> None:
    # A quote opens an attribute value only after "="; stray quotes must not
    # swallow the following href attribute.
    for markdown in (
        '<a title=bob\'s href="missing.md">link</a>',
        '<a data-x=bob\'s href="missing.md">link</a>',
    ):
        assert [link.target for link in extract_links(Path("doc.md"), markdown)] == ["missing.md"]


def test_html_link_after_long_valid_attributes() -> None:
    markdown = '<a title="' + "x" * 1000 + '" href="missing.md">link</a>'
    assert [link.target for link in extract_links(Path("doc.md"), markdown)] == ["missing.md"]


def test_long_inline_link_text_in_heading() -> None:
    text = "x" * 1000
    assert slugify_heading(f"[{text}](target.md)") == text


def test_long_emphasis_in_heading() -> None:
    text = "x" * 1000
    assert slugify_heading(f"_{text}_") == text


def test_empty_inline_labels_in_headings() -> None:
    assert extract_anchors("# Title [](ci.svg)") == {"title"}
    assert extract_anchors("# Title ![](ci.svg)") == {"title-"}


def test_html_link_after_long_whitespace() -> None:
    markdown = "<a " + " " * SIZE + 'title="x" href="missing.md">link</a>'
    start = time.perf_counter()
    assert [link.target for link in extract_links(Path("doc.md"), markdown)] == ["missing.md"]
    assert time.perf_counter() - start < BUDGET
