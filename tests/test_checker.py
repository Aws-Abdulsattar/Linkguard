"""Tests for internal and external link checking."""

import http.client
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from linkguard.checker import (
    _AnchorLookup,
    _html_anchors,
    _RequestResult,
    check_external_link,
    run_checks,
)
from linkguard.fixer import apply_redirect_fixes
from linkguard.models import CheckResult, LinkRef, LinkStatus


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


def test_anchors_of_headings_with_combining_marks(tmp_path: Path) -> None:
    (tmp_path / "guide.md").write_text("### दिशानिर्देश\n\n## การติดตั้ง\n", encoding="utf-8")
    (tmp_path / "README.md").write_text(
        "[Hindi](guide.md#दिशानिर्देश)\n"
        "[Encoded](guide.md#%E0%A4%A6%E0%A4%BF%E0%A4%B6%E0%A4%BE%E0%A4%A8%E0%A4%BF"
        "%E0%A4%B0%E0%A5%8D%E0%A4%A6%E0%A5%87%E0%A4%B6)\n"
        "[Thai](guide.md#การติดตั้ง)\n"
        "[Stripped](guide.md#กรตดตง)\n",
        encoding="utf-8",
    )

    results = run_checks(tmp_path, internal_only=True)
    assert [r.status for r in results] == [LinkStatus.OK] * 3 + [LinkStatus.BROKEN]


def test_bom_before_first_heading_still_collects_its_anchor(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_bytes(
        b"\xef\xbb\xbf# Title\n\n[Good](#title)\n[Bad](#missing)\n"
    )

    results = run_checks(tmp_path, internal_only=True)
    statuses = {r.link.target: r.status for r in results}
    assert statuses["#title"] == LinkStatus.OK
    assert statuses["#missing"] == LinkStatus.BROKEN


def test_redirect_fix_in_bom_file_rewrites_first_line_and_keeps_bom(
    tmp_path: Path,
) -> None:
    readme = tmp_path / "README.md"
    readme.write_bytes(b"\xef\xbb\xbf[Setup](https://example.com/old)\n")
    # The scan strips the BOM, so the destination column excludes it.
    link = LinkRef(
        source_file=readme,
        line_number=1,
        target="https://example.com/old",
        is_external=True,
        target_column=8,
    )
    result = CheckResult(link, LinkStatus.REDIRECT, final_url="https://example.com/new")

    assert apply_redirect_fixes([result]) == 1
    assert readme.read_bytes() == b"\xef\xbb\xbf[Setup](https://example.com/new)\n"
def test_links_to_headings_with_html_images(tmp_path: Path) -> None:
    (tmp_path / "guide.md").write_text(
        '# Title <img src="logo.png">\n'
        '# <img src="logo.png"> Lead\n'
        '# Other <picture><img src="logo.png"></picture>\n',
        encoding="utf-8",
    )
    (tmp_path / "README.md").write_text(
        "[Title](guide.md#title-)\n[Lead](guide.md#-lead)\n"
        "[Picture](guide.md#other-)\n[Missing](guide.md#title)\n",
        encoding="utf-8",
    )
    results = run_checks(tmp_path, internal_only=True)
    statuses = {result.link.target: result.status for result in results}
    for anchor in ("title-", "-lead", "other-"):
        assert statuses[f"guide.md#{anchor}"] == LinkStatus.OK
    assert statuses["guide.md#title"] == LinkStatus.BROKEN


def test_rendered_routes_resolve_to_markdown_sources(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    (docs / "api").mkdir(parents=True)
    (docs / "routing.md").write_text("# Dynamic Routes\n", encoding="utf-8")
    (docs / "v1.2.md").write_text("# Notes\n", encoding="utf-8")
    (docs / "api" / "index.md").write_text("# API\n", encoding="utf-8")
    for folder in ("with-readme", "with-page", "no-index"):
        (docs / folder).mkdir()
    for index in ("with-readme/index.md", "with-page/index.md"):
        (docs / index).write_text("# Index\n", encoding="utf-8")
    # ".md" makes this name too long for a file.
    long_folder = "a" * 253
    for folder in ("api/readme-assets", long_folder):
        (docs / folder).mkdir()
    (docs / long_folder / "index.md").write_text("# API\n", encoding="utf-8")
    for page in ("with-readme/Readme.md", "with-page.md"):
        (docs / page).write_text("# Setup\n", encoding="utf-8")
    (docs / "drafts.md").mkdir()
    (docs / "guide.md.md").write_text("# Guide\n", encoding="utf-8")
    (docs / "node.js.md").write_text("# Node.js\n", encoding="utf-8")
    assets = ["logo.png", "manual.pdf", "release.zip", "demo.mp4"]
    for asset in assets:
        (docs / f"{asset}.md").write_text("# Asset\n", encoding="utf-8")
    long_name = "n" * 253  # a valid file name that is too long with ".md"
    ok = [
        "./routing",
        "./routing#dynamic-routes",
        "routing.html",
        "routing.html?plain=1#dynamic-routes",
        "routing.HTML#dynamic-routes",
        "/docs/routing",
        "v1.2",
        "v1.2.html#notes",
        "node.js",
        "api",
        "api/",
        "api/index.html#api",
        "api#api",
        "api/#api",
        "/docs/api/#api",
        f"{long_folder}#api",
        # Another page can stand for these folders, so their anchors are not checked.
        "with-readme#setup",
        "with-page#setup",
        "no-index#setup",
    ]
    broken = {
        "./routing#missing": "Missing heading anchor #missing in routing.md",
        "routing.html#missing": "Missing heading anchor #missing in routing.md",
        "routing.HTML#missing": "Missing heading anchor #missing in routing.md",
        "api#missing": "Missing heading anchor #missing in index.md",
        "api/#missing": "Missing heading anchor #missing in index.md",
        f"{long_folder}#missing": "Missing heading anchor #missing in index.md",
        "./nope": f"Target does not exist: {docs / 'nope'}",
        "nope.html": f"Target does not exist: {docs / 'nope.html'}",
        "routing.htm": f"Target does not exist: {docs / 'routing.htm'}",
        "drafts": f"Target does not exist: {docs / 'drafts'}",
        "guide.md": f"Target does not exist: {docs / 'guide.md'}",
        **{asset: f"Target does not exist: {docs / asset}" for asset in assets},
        long_name: f"Target does not exist: {docs / long_name}",
    }
    (docs / "start.md").write_text(
        "".join(f"[link]({target})\n\n" for target in [*ok, *broken]), encoding="utf-8"
    )

    results = run_checks(tmp_path, internal_only=True)
    assert [r.link.target for r in results if r.status == LinkStatus.OK] == ok
    assert {r.link.target: r.message for r in results if r.status == LinkStatus.BROKEN} == broken


def test_folder_that_cannot_be_listed_leaves_its_anchor_unchecked(tmp_path: Path) -> None:
    (tmp_path / "api").mkdir()
    (tmp_path / "api" / "index.md").write_text("# API\n", encoding="utf-8")
    (tmp_path / "start.md").write_text("[API](api#api)\n[Setup](api#setup)\n", encoding="utf-8")

    with patch.object(Path, "iterdir", side_effect=PermissionError(13, "Permission denied")):
        results = run_checks(tmp_path, internal_only=True)
    assert [r.status for r in results] == [LinkStatus.OK, LinkStatus.OK]


def _statuses(root: Path, scanned: Path | None = None) -> dict[str, LinkStatus]:
    results = run_checks(scanned or root, internal_only=True)
    return {f"{r.link.source_file.name}: {r.link.target}": r.status for r in results}


@pytest.mark.parametrize("scan", [".", "README.md"])
def test_links_to_the_repository_pages_of_github_are_skipped(tmp_path: Path, scan: str) -> None:
    repo = tmp_path / "work" / "repo"
    (repo / ".git").mkdir(parents=True)
    # What lies beside the checkout changes nothing.
    (tmp_path / "issues").mkdir()
    (tmp_path / "notes.md").write_text("# Notes\n", encoding="utf-8")
    (repo / "README.md").write_text(
        "[Home](../..) [Issues](../../issues?q=bug) [PR](../../pull/1#discussion)\n"
        "[Releases](./docs/../../../releases) [Notes](../../notes.md) [Up](../releases)\n",
        encoding="utf-8",
    )

    assert _statuses(repo, repo / scan) == {
        "README.md: ../..": LinkStatus.SKIPPED,
        "README.md: ../../issues?q=bug": LinkStatus.SKIPPED,
        "README.md: ../../pull/1#discussion": LinkStatus.SKIPPED,
        "README.md: ./docs/../../../releases": LinkStatus.SKIPPED,
        "README.md: ../../notes.md": LinkStatus.REVIEW,
        "README.md: ../releases": LinkStatus.REVIEW,
    }


def test_links_out_of_a_folder_are_counted_from_the_repository_root(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    # A worktree or a submodule has a file there.
    (tmp_path / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# Project\n", encoding="utf-8")
    (docs / "guide.md").write_text(
        "[Releases](../../../releases) [Short](../../releases) [Readme](../README.md#project)\n",
        encoding="utf-8",
    )

    expected = {
        "guide.md: ../../../releases": LinkStatus.SKIPPED,
        "guide.md: ../../releases": LinkStatus.REVIEW,
        "guide.md: ../README.md#project": LinkStatus.OK,
    }
    assert _statuses(docs) == expected


def test_without_a_repository_files_beside_the_scanned_folder_still_count(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (tmp_path / "README.md").write_text("# Project\n", encoding="utf-8")
    (docs / "guide.md").write_text(
        "[Readme](../README.md) [Gone](../GONE.md) [Releases](../../releases)\n", encoding="utf-8"
    )

    assert _statuses(docs) == {
        "guide.md: ../README.md": LinkStatus.OK,
        "guide.md: ../GONE.md": LinkStatus.BROKEN,
        "guide.md: ../../releases": LinkStatus.SKIPPED,
    }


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
        return_value=_RequestResult(200, "https://github.com/newuser/repo", 301),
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


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("https://exa mple.com/", "URL can't contain control characters"),
        ("https://[::1/x", "Invalid IPv6 URL"),
    ],
)
def test_malformed_external_url_is_broken_not_a_crash(
    target: str, expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A configured proxy can reject the URL before the malformed-URL path
    # is reached, which would let this pass without the handler under test.
    for name in ("http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    link = LinkRef(
        source_file=Path("README.md"),
        line_number=1,
        target=target,
        is_external=True,
    )

    result = check_external_link(link)

    assert result.status == LinkStatus.BROKEN
    assert result.message.startswith("Request failed:")
    assert expected in result.message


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
            return_value=_RequestResult(200, "https://example.com/docs", None),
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
            return_value=_RequestResult(200, "https://example.com/new", 301),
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
            return_value=_RequestResult(200, "https://example.com/new#install", 301),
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
            return_value=_RequestResult(200, "https://example.com/docs", None),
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
            return_value=_RequestResult(200, "https://example.com/manual.pdf", None),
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
            return_value=_RequestResult(200, "https://example.com/manual.pdf", 308),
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


def _external_result(target: str, request: _RequestResult, lookup: _AnchorLookup):
    link = LinkRef(source_file=Path("README.md"), line_number=1, target=target, is_external=True)
    with (
        patch("linkguard.checker._request_url", return_value=request),
        patch("linkguard.checker._fetch_anchor_lookup", return_value=lookup) as fetch,
    ):
        return check_external_link(link), fetch


def test_github_anchor_exemptions_do_not_apply_to_other_sites() -> None:
    for fragment in ("L10", "user-content-top"):
        result, _ = _external_result(
            f"https://example.com/docs#{fragment}",
            _RequestResult(200, "https://example.com/docs", None),
            _AnchorLookup(set()),
        )
        assert result.status == LinkStatus.REVIEW

    result, fetch = _external_result(
        "https://github.com/example/repo/blob/main/README.md#L10",
        _RequestResult(200, "https://github.com/example/repo/blob/main/README.md", None),
        _AnchorLookup(set()),
    )
    assert result.status == LinkStatus.OK
    fetch.assert_not_called()


def test_text_fragment_directive_is_not_part_of_element_id() -> None:
    result, _ = _external_result(
        "https://example.com/docs#setup:~:text=some%20words",
        _RequestResult(200, "https://example.com/docs", None),
        _AnchorLookup({"setup"}),
    )
    assert result.status == LinkStatus.OK

    # A fragment that is only a text directive names no element at all.
    result, fetch = _external_result(
        "https://example.com/docs#:~:text=some%20words",
        _RequestResult(200, "https://example.com/docs", None),
        _AnchorLookup(set()),
    )
    assert result.status == LinkStatus.OK
    fetch.assert_not_called()


def test_internal_text_fragment_links_check_only_the_file(tmp_path: Path) -> None:
    (tmp_path / "guide.md").write_text("# Guide\n\n## Topic\n", encoding="utf-8")
    (tmp_path / "index.md").write_text(
        "[Text](guide.md#:~:text=hello)\n"
        "[Heading and text](guide.md#topic:~:text=hello)\n"
        "[Same file](#:~:text=hello)\n"
        "[Missing file](missing.md#:~:text=hello)\n"
        "[Missing heading](guide.md#nope:~:text=hello)\n"
        "[Plain missing](guide.md#hello)\n",
        encoding="utf-8",
    )

    results = run_checks(tmp_path, internal_only=True)
    statuses = {r.link.target: r.status for r in results}

    assert statuses["guide.md#:~:text=hello"] == LinkStatus.OK
    assert statuses["guide.md#topic:~:text=hello"] == LinkStatus.OK
    assert statuses["#:~:text=hello"] == LinkStatus.OK
    assert statuses["missing.md#:~:text=hello"] == LinkStatus.BROKEN
    assert statuses["guide.md#nope:~:text=hello"] == LinkStatus.BROKEN
    assert statuses["guide.md#hello"] == LinkStatus.BROKEN


def test_user_content_fallback_is_github_only() -> None:
    result, _ = _external_result(
        "https://example.com/docs#setup",
        _RequestResult(200, "https://example.com/docs", None),
        _AnchorLookup({"user-content-setup"}),
    )
    assert result.status == LinkStatus.REVIEW

    result, _ = _external_result(
        "https://github.com/example/repo#setup",
        _RequestResult(200, "https://github.com/example/repo", None),
        _AnchorLookup({"user-content-setup"}),
    )
    assert result.status == LinkStatus.OK


def test_html_meta_charset_is_used_when_header_omits_charset() -> None:
    body = '<meta charset="windows-1252"><h2 id="café">Café</h2>'.encode("windows-1252")
    assert _html_anchors(body, "text/html") == {"café"}


def test_interrupted_anchor_fetch_needs_review_not_crash() -> None:
    link = LinkRef(
        source_file=Path("README.md"),
        line_number=1,
        target="https://example.com/docs#setup",
        is_external=True,
    )
    response = MagicMock()
    response.__enter__.return_value.read.side_effect = http.client.IncompleteRead(b"<html>")
    opener = MagicMock()
    opener.open.return_value = response
    with (
        patch(
            "linkguard.checker._request_url",
            return_value=_RequestResult(200, "https://example.com/docs", None),
        ),
        patch("linkguard.checker.urllib.request.build_opener", return_value=opener),
    ):
        result = check_external_link(link)

    assert result.status == LinkStatus.REVIEW
    assert "could not be confirmed" in result.message


def test_anchor_from_a_different_get_destination_does_not_confirm() -> None:
    result, fetch = _external_result(
        "https://example.com/old#setup",
        _RequestResult(200, "https://example.com/new", 301),
        _AnchorLookup({"setup"}, final_url="https://example.com/other"),
    )
    assert result.status == LinkStatus.REVIEW
    assert "landed at https://example.com/other" in result.message
    fetch.assert_called_once_with("https://example.com/new#setup", 10.0)


def test_head_non_html_fragment_skips_anchor_fetch_without_redirect() -> None:
    result, fetch = _external_result(
        "https://example.com/manual.pdf#page=2",
        _RequestResult(
            200,
            "https://example.com/manual.pdf",
            None,
            content_type="application/pdf",
        ),
        _AnchorLookup(None, reason="destination returned HTTP 403 to GET"),
    )
    assert result.status == LinkStatus.OK
    fetch.assert_not_called()


def test_explicit_empty_redirect_fragment_is_not_restored() -> None:
    result, fetch = _external_result(
        "https://example.com/old#setup",
        _RequestResult(
            200,
            "https://example.com/new",
            301,
            redirect_fragment="",
        ),
        _AnchorLookup(set()),
    )
    assert result.status == LinkStatus.REDIRECT
    assert result.final_url == "https://example.com/new"
    fetch.assert_not_called()


def test_links_to_templates_and_myst_targets(tmp_path: Path) -> None:
    (tmp_path / "guide.md").write_text(
        "(setup)=\n# Getting started\n\n```{figure} plot.png\n:name: fig-plot\n```\n\n"
        "```\n(sample)=\n```\n",
        encoding="utf-8",
    )
    (tmp_path / "README.md").write_text(
        "[T]({{base}}/x.md)\n[A](guide.md#setup)\n[B](guide.md#fig-plot)\n"
        "[C](guide.md#sample)\n[D](guide.md#other)\n[E](missing.md)\n",
        encoding="utf-8",
    )
    results = run_checks(tmp_path, internal_only=True)
    assert {result.link.target: result.status for result in results} == {
        "guide.md#setup": LinkStatus.OK,
        "guide.md#fig-plot": LinkStatus.OK,
        "guide.md#sample": LinkStatus.BROKEN,
        "guide.md#other": LinkStatus.BROKEN,
        "missing.md": LinkStatus.BROKEN,
    }


def _check(root: Path) -> dict[str, LinkStatus]:
    return {r.link.target: r.status for r in run_checks(root, internal_only=True)}


def test_mdbook_includes_are_relative_to_the_page(tmp_path: Path) -> None:
    (tmp_path / "book.toml").touch()
    (tmp_path / "src/listings").mkdir(parents=True)
    (tmp_path / "src/listings/main.rs").touch()
    (tmp_path / "top.md").touch()
    (tmp_path / "src/page.md").write_text(
        "```rust\n{{#include listings/main.rs:2:4}}\n{{#include listings/gone.rs}}\n```\n"
        "{{#include ../top.md}} {{#include top.md}} {{#include listings}}\n"
    )
    assert _check(tmp_path) == {
        "listings/main.rs": LinkStatus.OK,
        "listings/gone.rs": LinkStatus.BROKEN,
        "../top.md": LinkStatus.OK,
        "top.md": LinkStatus.BROKEN,
        "listings": LinkStatus.BROKEN,
    }


def test_an_include_never_means_a_github_page(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / "page.md").write_text("{{#include ../../releases}} [link](../../issues)\n")
    assert _check(tmp_path) == {
        "../../releases": LinkStatus.REVIEW,
        "../../issues": LinkStatus.SKIPPED,
    }


def test_an_include_by_absolute_path_is_checked_only_inside_the_repository(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    for path in (repo / "inside.rs", tmp_path / "outside.rs"):
        path.touch()
    targets = [
        (folder / name).as_posix()
        for folder in (repo, tmp_path, repo / "..")
        for name in ("inside.rs", "outside.rs")
    ]
    (repo / "page.md").write_text("".join(f'{{{{#include "{target}"}}}}\n' for target in targets))
    outside = dict.fromkeys(targets[2:], LinkStatus.REVIEW)
    assert _check(repo) == {
        targets[0]: LinkStatus.OK,
        targets[1]: LinkStatus.BROKEN,
        **outside,
    }


def test_snippets_are_found_beside_the_page_or_above_it(tmp_path: Path) -> None:
    (tmp_path / "docs/guide").mkdir(parents=True)
    for name in ("LICENSE", "docs/abbr.md", "docs/guide/part.md"):
        (tmp_path / name).touch()
    (tmp_path / "docs/guide/page.md").write_text(
        '--8<-- "LICENSE"\n--8<-- "abbr.md"\n--8<-- "part.md:2:3"\n--8<-- "gone.md"\n'
    )
    found = dict.fromkeys(("LICENSE", "abbr.md", "part.md"), LinkStatus.OK)
    # Scanning one page finds the same folders once the repository is known.
    (tmp_path / ".git").mkdir()
    for root in (tmp_path, tmp_path / "docs/guide/page.md"):
        assert _check(root) == {**found, "gone.md": LinkStatus.BROKEN}


def test_a_snippet_outside_the_repository_is_not_checked(tmp_path: Path) -> None:
    repository = tmp_path / "repository"
    (repository / "docs").mkdir(parents=True)
    (repository / ".git").mkdir()
    (tmp_path / "outside.txt").touch()
    (repository / "LICENSE").touch()
    absolute = (tmp_path / "outside.txt").as_posix()
    targets = ("../outside.txt", "../gone.txt", absolute, "../LICENSE", "docs/../LICENSE")
    (repository / "docs/page.md").write_text("".join(f'--8<-- "{t}"\n' for t in targets))
    assert _check(repository) == {
        **dict.fromkeys(targets[:3], LinkStatus.REVIEW),
        **dict.fromkeys(targets[3:], LinkStatus.OK),
    }


def test_mkdocs_yml_says_where_snippets_are(tmp_path: Path) -> None:
    (tmp_path / "site/docs").mkdir(parents=True)
    for name in ("LICENSE", "site/top.md", "site/docs/part.md"):
        (tmp_path / name).touch()
    (tmp_path / "site/docs/page.md").write_text(
        '--8<-- "LICENSE"\n--8<-- "top.md"\n--8<-- "part.md"\n--8<-- "gone.md"\n'
    )
    # MkDocs runs beside its configuration or above it, so part.md needs a base_path.
    found = {"LICENSE": LinkStatus.OK, "top.md": LinkStatus.OK}
    unset = {**found, "part.md": LinkStatus.REVIEW, "gone.md": LinkStatus.BROKEN}
    is_set = {**found, "part.md": LinkStatus.OK, "gone.md": LinkStatus.REVIEW}
    base_path = "markdown_extensions:\n  - pymdownx.snippets:\n      base_path: [parts]\n"
    config, common = tmp_path / "site/mkdocs.yml", tmp_path / "common.yml"
    common.write_text(base_path)
    for text, expected in (
        ("# base_path: old\n", unset),
        (base_path, is_set),
        ("INHERIT: ../common.yml\n", is_set),
        ("INHERIT: '../common.yml'  # shared\n", is_set),
        ("INHERIT: missing.yml\n", unset),
        ("INHERIT: mkdocs.yml\n", unset),
    ):
        config.write_text(text)
        assert _check(tmp_path) == expected, text


def test_ignore_patterns_cover_transclusions(tmp_path: Path) -> None:
    (tmp_path / "page.md").write_text("{{#include generated/api.md}}\n")
    results = run_checks(tmp_path, internal_only=True, ignore_patterns=["^generated/"])
    assert [r.status for r in results] == [LinkStatus.SKIPPED]


@pytest.mark.parametrize(
    ("name", "text", "pages"),
    [
        ("book.toml", "", "src"),
        ("book.toml", "[book]\nsrc = 'text'\n", "text"),
        ("book.toml", "not toml", "src"),
        ("mkdocs.yml", "site_name: Docs\n", "docs"),
        ("mkdocs.yaml", "docs_dir: 'text'  # here\n", "text"),
        ("mkdocs.yml", 'docs_dir: "my docs"\n', "my docs"),
        ("mkdocs.yml", "docs_dir: my docs # here\n", "my docs"),
    ],
)
def test_transclusions_in_code_count_only_in_the_pages_of_a_site(
    tmp_path: Path, name: str, text: str, pages: str
) -> None:
    (tmp_path / name).write_text(text)
    syntax = "{{#include gone.md}}" if name == "book.toml" else '--8<-- "gone.md"'
    (tmp_path / pages).mkdir()
    for page in (tmp_path / "CONTRIBUTING.md", tmp_path / pages / "page.md"):
        page.write_text(f"```\n{syntax}\n```\n")
    results = run_checks(tmp_path, internal_only=True)
    assert [r.link.source_file for r in results] == [tmp_path / pages / "page.md"]
    assert results[0].status is LinkStatus.BROKEN


def test_mdx_pages_are_checked_by_the_rules_of_their_site(tmp_path: Path) -> None:
    (tmp_path / "guide").mkdir()
    for name in ("guide/index.mdx", "other.mdx", "logo.png"):
        (tmp_path / name).write_text("## Start {/* #begin */}\n")
    links = "/docs/colors @site/img/logo.png /logo.png ./gone ./other ./other.mdx#begin"
    links += " ./other#start #nope guide#begin"
    (tmp_path / "page.mdx").write_text("".join(f"[x]({link})\n" for link in links.split()))
    (tmp_path / "page.md").write_text("[x](/docs/gone) [x](other.mdx#no) [x](#none)\n")
    assert _check(tmp_path) == {
        "/docs/colors": LinkStatus.SKIPPED,
        "@site/img/logo.png": LinkStatus.SKIPPED,
        "/logo.png": LinkStatus.OK,
        "./gone": LinkStatus.BROKEN,
        "./other": LinkStatus.OK,
        "./other.mdx#begin": LinkStatus.OK,
        "./other#start": LinkStatus.OK,
        "#nope": LinkStatus.REVIEW,
        "guide#begin": LinkStatus.OK,
        "/docs/gone": LinkStatus.BROKEN,
        "other.mdx#no": LinkStatus.REVIEW,
        "#none": LinkStatus.BROKEN,
    }
