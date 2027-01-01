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
    markdown = '<a href="' + "[" * SIZE
    start = time.perf_counter()
    assert extract_links(Path("doc.md"), markdown) == []
    assert time.perf_counter() - start < BUDGET


def test_repeated_unmatched_brackets_in_a_heading() -> None:
    markdown = "# _" + "[" * SIZE
    start = time.perf_counter()
    assert extract_anchors(markdown) == {"_"}
    assert time.perf_counter() - start < BUDGET
