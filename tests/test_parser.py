"""Tests for Markdown link and anchor parsing."""

from pathlib import Path

from linkguard.parser import extract_anchors, extract_links, slugify_heading


def test_slugify_heading() -> None:
    assert slugify_heading("Getting Started!") == "getting-started"
    assert slugify_heading("`linkguard` CLI v0.1") == "linkguard-cli-v01"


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
