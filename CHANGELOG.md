# Changelog

All notable changes to linkguard are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Check that the files a page includes with mdBook's `{{#include}}`, `{{#rustdoc_include}}` and `{{#playground}}`, or with a MkDocs snippet (`--8<--`), exist. A snippet is `[REVIEW]` when only `base_path` can tell whether MkDocs finds it (#70).
- Check links in `.mdx` files, without reading imports, exports and expressions in braces. A link that starts with `/` or `@site/` and matches no file is skipped as a route of the site, a missing heading anchor is `[REVIEW]`, and `{/* #id */}` sets the id of a heading. `--ignore-url '\.mdx$'` leaves these files out (#65).

### Fixed

- Keep combining marks (Unicode Mn and Mc), such as Devanagari and Thai vowel signs, in heading anchors, as GitHub does, so a link to `### दिशानिर्देश` as `#दिशानिर्देश` is no longer reported broken (#56).
- Treat a text-fragment directive (`#:~:text=...`) in an internal link as a browser highlight rather than a missing heading anchor, checking only the file part (and any heading before `:~:`) (#131).
- Check inline links and images when spaces, tabs or line breaks surround the destination (#96).
- Collect the first heading of a file that starts with a UTF-8 BOM, so links to its anchor are no longer reported broken, and a redirected link on its first line is rewritten without dropping the BOM (#130).
- Report a malformed external URL, such as one with a space in the host or an invalid IPv6 address, as broken instead of aborting the whole scan with a traceback (#129).

- Recognize a code fence that opens on the line of a list marker, as in ``- ```bash``, instead of taking its closing fence for an opening one, which hid every later link and heading. A fence without an end now ends with its list item (#123).
- Find the links of a list item that follow a paragraph line without the item's indentation (#123).
- Avoid quadratic regex backtracking on long lines of unmatched `[`, repeated `<a ` or `_a ` openings, unfinished link destinations, and headings with many `[` and a single `]`: reference labels are bounded at CommonMark's 999-character limit while heading links, emphasis and HTML tags are scanned in one linear pass, with destination lookups cached by position and HTML attribute values opened only after `=` (#128).

## [0.6.0] - 2026-12-31

Thank you to the twelve contributors behind this release:
@haseemajaz, @aditya0015raj, @shi1720, @AryanCodes352,
@Orange-Kirk, @qiaobochi040726-source, @IamWasee, @GodBoii,
@aprasad-atlassian, @Nitjsefnie, @FieldHacker, and @sunxiuguo.

### Added

- Report external `#fragment` links as `[REVIEW]` when the anchor is missing from, or cannot be confirmed in, the destination HTML, instead of calling them broken. Permanent redirects keep their fragment when rewritten with `--fix-redirects`, while the review warning remains visible (#52).
- Resolve links to rendered pages, such as `./routing` or `ch03.html` in VitePress and mdBook projects, to their Markdown source before reporting them broken, and check their anchors there. An anchor on a link to a folder is checked in its `index.md`, unless the folder has a README or a page of the same name beside it (#68).
- Skip links to a repository's own GitHub pages, such as `../../releases` in the root README, instead of reporting them as missing files. Any other link that leaves the repository is reported as `[REVIEW]`, whatever exists beside the checkout (#105).
- Skip links to template expressions, whose destination contains `{{` or `{%`, instead of reporting them as missing files, and recognize MyST targets as anchors: `(label)=` on its own line and the `:name:` option of a directive (#69).

### Fixed

- End raw HTML anchor-scanning blocks at their enclosing list item, and keep comment markers in multiline quoted attributes literal so later heading anchors remain visible. Respect ordered-list paragraph interruption and clear exited list state before top-level fences and blockquotes, preserve lazy list paragraphs and reference-looking continuation text, and recognize bare list markers and ASCII ordered markers. Keep standalone or lazy Setext-like text in its paragraph when appropriate, and avoid repeated suffix scans in deeply nested list markers (#115).

- Avoid false missing-anchor reports when a heading and a generated duplicate suffix share an ID (#98).
- Ignore multi-line HTML comments when collecting heading anchors, so a commented-out code fence no longer hides every later heading (#95).
- Recognize ATX headings inside blockquotes, including nested quotes and duplicate heading suffixes (#58).
- Check links between code spans in double backticks and between stray backticks in different table rows. A code span now ends at a run of as many backticks as it started with, and a table row no longer runs on to the next (#90).
- Check inline links with nested brackets, multiline labels and single-quoted or parenthesized titles. Redirect fixes use the destination line even when the label starts earlier (#66).
- Close a fenced code block only at a fence of the same character that is at least as long and has no info string, so documentation that shows Markdown inside Markdown is no longer scanned out of step (#63).
- Build heading anchors from visible text, ignoring HTML tags, emphasis marks and reference targets while preserving identifiers and code (#64).
- Skip links in indented Markdown code and respect escaped link-label brackets, while retaining paragraph and list continuations (#79).
- Read complete angle-bracket destinations that contain parentheses and ignore parenthesised reference definitions (#81).
- Recognize `id` and `name` anchors on any HTML element so links to terms, spans, and other elements pass validation (#57).
- Decode backslash escapes in Markdown link destinations (`\(`, `\)`, `\ `, ...), so links such as `file\(1\).md` and `my\ file.md` are checked against `file(1).md` and `my file.md` instead of reported broken (#80).
- Skip destinations with a URI scheme (`vscode:`, `obsidian://`, `doi:`, ...) or a protocol-relative `//host` target instead of reporting them as broken file paths; relative/absolute paths and http(s) links are unchanged (#54).
- Skip YAML frontmatter when collecting links and heading anchors, so its last line is no longer read as a heading that can hide a broken link (#67).
- Add regression tests confirming that leading and trailing emoji in headings keep the hyphens from adjacent spaces, as GitHub does (#53).

## [0.5.0] - 2026-12-24

Thank you to the twelve contributors behind this release:
@pawanshrivas7, @rajvveer, @MarioZhang420, @Divyanshgupta2580,
@sandeshbagmare, @ganesk1298, @yehochanan1, @aditya0015raj,
@sultanofficial717, @Anand0295, @gravion-ux, and @jayantkjais.

### Fixed

- Rewrite redirected inline Markdown links whose destinations contain HTML entities (#71).
- Skip HTML comments (single-line and multi-line) when extracting links and reference definitions (#49).
- Decode HTML entities such as `&amp;` in link destinations before checking them, so the checked target matches the rendered link (#51).
- Accept GitHub line anchors (`#L10`, `#L10-L20`, `?plain=1#L5`) and `#user-content-<slug>` heading anchors when the target file exists, instead of reporting them broken (#59).

- Recognise setext headings (`Heading` underlined with `=` or `-`) when collecting anchors, so links to them are no longer reported broken (#29).
- Build heading anchors from link labels and omit images and badges, preserving surrounding spaces as hyphens (`Title [![CI](badge.svg)](ci-url)` → `#title-`) (#38).
- Accept `#top` anchors case-insensitively without a matching heading, while still checking that the target file exists (#37).
- Keep balanced parentheses in Markdown link and image targets, including both parts of a badge link (#36).
- Validate GitHub Action timeout, path and ignore-url inputs before running Linkguard, with escaped error annotations.
- Heading anchors now match GitHub's slug rules for punctuation between spaces: "Tools & Utilities" anchors as `#tools--utilities`, so valid links to such headings are no longer reported broken.

### Added

- Extract the outer link of a badge image inside a link (`[![alt](image)](target)`); both the image and the target are now checked.

- Check quoted `src` attributes on HTML `<img>` tags, including external URLs.
- Extract full, collapsed, and shortcut Markdown reference links and images, including case-insensitive labels and optional titles.

### Changed

- Improved exit-code-2 error messages in `cli.py` and `config.py` with example
  values and fix hints (nonexistent path, invalid timeout, invalid TOML, and
  wrong `[tool.linkguard]` setting types).

## [0.4.0] - 2026-12-20

The community release: every feature below was contributed by a
first-time external contributor. Thank you @briandicky09,
@dantebo3010, @Eljees, and @aaizaghafoor1-collab.

### Added

- Check Markdown HTTP and HTTPS autolinks such as `<https://example.com>`.
- `--fail-on-empty` flag, `fail_on_empty` config setting, and `fail-on-empty`
  GitHub Action input to fail CI when no Markdown files are found.
- Extract `href` values from HTML `<a href="...">` and `<a href='...'>`
  tags (skipping code spans, fenced blocks, and ignored URI schemes) so
  internal paths, `#anchors`, and external URLs are checked like Markdown
  links.

### Changed

- Expanded `CONTRIBUTING.md` into a full contributor guide.
- Documentation and Question issue templates.

### Fixed

- `--ignore-url` patterns now match source file paths on Windows by normalising them with `as_posix()` (#10).

## [0.3.0] - 2026-12-19

### Fixed

- Scanning a root whose path contains `build`, `dist`, or
  `node_modules` no longer silently checks nothing.
- Percent-encoded internal paths and anchors resolve correctly.
- Underscores in headings keep their GitHub anchor form.
- `--fix-redirects` no longer counts links it did not rewrite.
- Explicit anchors (`{#custom-id}`, HTML `id=`/`name=`, footnote
  `#fn:` anchors) are recognised.

### Changed

- GitHub Action inputs are passed through the environment instead of
  being interpolated into the shell script, external actions are
  pinned to full commit SHAs, and the Action runs the exact code from
  its own checkout instead of the latest PyPI release.
- Invalid `--ignore-url` regexes, invalid timeouts, and malformed
  `pyproject.toml` config now fail with a clear error and exit code 2
  instead of a traceback. A scan finding no Markdown files passes with
  an explicit warning (JSON: `files_scanned` and `warning`) instead of
  looking like a checked-and-clean scan.
- GitHub Actions annotations escape document-controlled values.

### Added

- `fix-redirects` input for the GitHub Action.
- Automated tests for the Action itself, plus real-repository testing
  notes in `docs/real-repository-testing.md`.
- Dependabot configuration for GitHub Actions and dev dependencies.
- pre-commit hook definition.

## [0.2.0] - 2026-12-18

### Added

- `--fix-redirects` to rewrite permanent redirects in place.
- `[tool.linkguard]` configuration in `pyproject.toml`.
- GitHub Actions PR annotations.

## [0.1.0] - 2026-12-18

### Added

- Initial release: internal link and heading-anchor checks, permanent
  redirect (301/308) detection, `--internal-only`,
  `--strict-redirects`, `--ignore-url`, `--json`, and the composite
  GitHub Action.
