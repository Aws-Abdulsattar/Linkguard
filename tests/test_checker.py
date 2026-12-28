"""Tests for internal and external link checking."""

import urllib.error
from pathlib import Path
from unittest.mock import patch

from linkguard.checker import _AnchorLookup, _html_anchors, check_external_link, run_checks
from linkguard.fixer import apply_redirect_fixes
from linkguard.models import LinkRef, LinkStatus


def test_internal_links_and_anchors(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "guide.md").write_text("# Setup Guide\n\nHello.\n", encoding="utf-8")
    (tmp_path / "README.md").write_text(
        "[Good](./docs/guide.md#setup-guide)\n"
        "[Bad Anchor](./docs/guide.md#missing)\n"
        "[Missing File](./nope.md)\n",
        encoding="utf-8",
    )

    results = run_checks(tmp_path, internal_only=True)
    statuses = {r.link.target: r.status for r in results}
    assert statuses["./docs/guide.md#setup-guide"] == LinkStatus.OK
    assert statuses["./docs/guide.md#missing"] == LinkStatus.BROKEN
    assert statuses["./nope.md"] == LinkStatus.BROKEN


def test_top_anchor_is_valid_without_matching_heading(tmp_path: Path) -> None:
    (tmp_path / "guide.md").write_text("# Guide\n", encoding="utf-8")
    (tmp_path / "README.md").write_text(
        "# Readme\n"
        "[Top](#top)\n"
        "[Uppercase](#TOP)\n"
        "[Other](guide.md#top)\n"
        "[Other uppercase](guide.md#TOP)\n"
        "[Missing heading](#topic)\n"
        "[Missing file](missing.md#top)\n",
        encoding="utf-8",
    )

    results = run_checks(tmp_path, internal_only=True)
    statuses = {r.link.target: r.status for r in results}
    assert statuses["#top"] == LinkStatus.OK
    assert statuses["#TOP"] == LinkStatus.OK
    assert statuses["guide.md#top"] == LinkStatus.OK
    assert statuses["guide.md#TOP"] == LinkStatus.OK
    assert statuses["#topic"] == LinkStatus.BROKEN
    assert statuses["missing.md#top"] == LinkStatus.BROKEN


def test_external_redirect_detected() -> None:
    link = LinkRef(
        source_file=Path("README.md"),
        line_number=1,
        target="https://github.com/olduser/repo",
        is_external=True,
    )
    with patch(
        "linkguard.checker._request_url",
        return_value=(200, "https://github.com/newuser/repo", 301),
    ):
        result = check_external_link(link)

    assert result.status == LinkStatus.REDIRECT
    assert result.status_code == 301
    assert result.final_url == "https://github.com/newuser/repo"


def test_external_404_detected() -> None:
    link = LinkRef(
        source_file=Path("README.md"),
        line_number=1,
        target="https://example.com/404",
        is_external=True,
    )
    err = urllib.error.HTTPError(
        url=link.target,
        code=404,
        msg="Not Found",
        hdrs=None,  # type: ignore[arg-type]
        fp=None,
    )
    with patch("linkguard.checker._request_url", side_effect=err):
        result = check_external_link(link)

    assert result.status == LinkStatus.BROKEN
    assert result.status_code == 404


def test_external_anchor_present_passes_clean() -> None:
    link = LinkRef(
        source_file=Path("README.md"),
        line_number=1,
        target="https://example.com/docs#setup",
        is_external=True,
    )
    with (
        patch(
            "linkguard.checker._request_url",
            return_value=(200, "https://example.com/docs", None),
        ),
        patch(
            "linkguard.checker._fetch_anchor_lookup",
            return_value=_AnchorLookup({"setup"}),
        ),
    ):
        result = check_external_link(link)

    assert result.status == LinkStatus.OK
    assert result.final_url == "https://example.com/docs#setup"


def test_redirect_with_missing_anchor_needs_review_and_still_fixes(tmp_path: Path) -> None:
    readme = tmp_path / "README.md"
    readme.write_text("[Setup](https://example.com/old#setup)\n", encoding="utf-8")
    link = LinkRef(
        source_file=readme,
        line_number=1,
        target="https://example.com/old#setup",
        is_external=True,
    )
    with (
        patch(
            "linkguard.checker._request_url",
            return_value=(200, "https://example.com/new", 301),
        ),
        patch(
            "linkguard.checker._fetch_anchor_lookup",
            return_value=_AnchorLookup({"install"}),
        ),
    ):
        result = check_external_link(link)

    assert result.status == LinkStatus.REVIEW
    assert result.status_code == 301
    assert result.permanent_redirect_code == 301
    assert result.final_url == "https://example.com/new#setup"
    assert "anchor #setup was not found" in result.message
    assert apply_redirect_fixes([result]) == 1
    assert readme.read_text(encoding="utf-8") == "[Setup](https://example.com/new#setup)\n"


def test_redirect_to_explicit_anchor_checks_the_destination_fragment() -> None:
    link = LinkRef(
        source_file=Path("README.md"),
        line_number=1,
        target="https://example.com/old#setup",
        is_external=True,
    )
    with (
        patch(
            "linkguard.checker._request_url",
            return_value=(200, "https://example.com/new#install", 301),
        ),
        patch(
            "linkguard.checker._fetch_anchor_lookup",
            return_value=_AnchorLookup({"install"}),
        ),
    ):
        result = check_external_link(link)

    assert result.status == LinkStatus.REDIRECT
    assert result.final_url == "https://example.com/new#install"


def test_external_anchor_unconfirmed_needs_review_not_broken() -> None:
    link = LinkRef(
        source_file=Path("README.md"),
        line_number=1,
        target="https://example.com/docs#setup",
        is_external=True,
    )
    with (
        patch(
            "linkguard.checker._request_url",
            return_value=(200, "https://example.com/docs", None),
        ),
        patch(
            "linkguard.checker._fetch_anchor_lookup",
            return_value=_AnchorLookup(None, reason="destination returned HTTP 403 to GET"),
        ),
    ):
        result = check_external_link(link)

    assert result.status == LinkStatus.REVIEW
    assert result.permanent_redirect_code is None
    assert "could not be confirmed" in result.message


def test_non_html_fragment_only_needs_review_after_permanent_redirect() -> None:
    direct = LinkRef(
        source_file=Path("README.md"),
        line_number=1,
        target="https://example.com/manual.pdf#page=2",
        is_external=True,
    )
    lookup = _AnchorLookup(None, reason="destination is not HTML", not_html=True)
    with (
        patch(
            "linkguard.checker._request_url",
            return_value=(200, "https://example.com/manual.pdf", None),
        ),
        patch("linkguard.checker._fetch_anchor_lookup", return_value=lookup),
    ):
        assert check_external_link(direct).status == LinkStatus.OK

    moved = LinkRef(
        source_file=Path("README.md"),
        line_number=2,
        target="https://example.com/old-manual.pdf#page=2",
        is_external=True,
    )
    with (
        patch(
            "linkguard.checker._request_url",
            return_value=(200, "https://example.com/manual.pdf", 308),
        ),
        patch("linkguard.checker._fetch_anchor_lookup", return_value=lookup),
    ):
        result = check_external_link(moved)

    assert result.status == LinkStatus.REVIEW
    assert result.permanent_redirect_code == 308


def test_html_anchor_extraction_keeps_exact_ids_and_names() -> None:
    anchors = _html_anchors(
        b'<h2 id="Setup">Setup</h2><a name="legacy"></a><div id="user-content-guide"></div>',
        "text/html; charset=utf-8",
    )
    assert anchors == {"Setup", "legacy", "user-content-guide"}
    assert _html_anchors(b"%PDF-1.7", "application/pdf") is None


def test_github_line_and_user_content_anchors(tmp_path: Path) -> None:
    (tmp_path / "guide.md").write_text("# Guide\n\n## Topic\n", encoding="utf-8")
    (tmp_path / "index.md").write_text(
        "[Line](guide.md#L10)\n"
        "[Range](guide.md#L10-L20)\n"
        "[Plain](guide.md?plain=1#L5)\n"
        "[Prefixed](guide.md#user-content-topic)\n"
        "[Same file](#L3)\n"
        "[Missing file](missing.md#L10)\n"
        "[Missing heading](guide.md#user-content-nope)\n"
        "[Not a line anchor](guide.md#L10x)\n",
        encoding="utf-8",
    )

    results = run_checks(tmp_path, internal_only=True)
    statuses = {r.link.target: r.status for r in results}

    assert statuses["guide.md#L10"] == LinkStatus.OK
    assert statuses["guide.md#L10-L20"] == LinkStatus.OK
    assert statuses["guide.md?plain=1#L5"] == LinkStatus.OK
    assert statuses["guide.md#user-content-topic"] == LinkStatus.OK
    assert statuses["#L3"] == LinkStatus.OK
    assert statuses["missing.md#L10"] == LinkStatus.BROKEN
    assert statuses["guide.md#user-content-nope"] == LinkStatus.BROKEN
    assert statuses["guide.md#L10x"] == LinkStatus.BROKEN
