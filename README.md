# linkguard

[![PyPI version](https://img.shields.io/pypi/v/linkguard-cli)](https://pypi.org/project/linkguard-cli/)
[![PyPI downloads](https://img.shields.io/pypi/dm/linkguard-cli)](https://pypi.org/project/linkguard-cli/)
[![CI](https://github.com/Aws-Abdulsattar/Linkguard/actions/workflows/ci.yml/badge.svg)](https://github.com/Aws-Abdulsattar/Linkguard/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/pypi/pyversions/linkguard-cli)](https://pypi.org/project/linkguard-cli/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](./LICENSE)

Check your Markdown documentation for **broken links**, **missing `#heading` anchors**, and **permanent redirects (301/308)**—such as GitHub links broken or redirected after a username or repository rename.

Most link checkers only ask "does this URL respond?". Linkguard also asks
"does it still point where you wrote it?"—a permanent redirect means the
target moved, and the link will break the day the redirect is removed.
Linkguard flags those, and `--fix-redirects` rewrites them in place.

## Example Output

```text
$ linkguard . --fix-redirects
[BROKEN]   README.md:14 -> ./docs/missing.md
           Target does not exist: docs/missing.md
[FIXED]    README.md:22 -> https://github.com/old-user/repo
           Permanent redirect (301) -> https://github.com/new-user/repo

Fixed 1 redirected link(s).

Summary: 12 ok, 1 redirects, 1 broken, 0 reviews, 0 skipped.
```

## Features

- **Markdown autolinks:** Checks HTTP and HTTPS URLs in angle brackets, such as `<https://example.com/docs>`. Email addresses and examples in code spans or fenced blocks are skipped.
- **Internal link & anchor checks:** Verifies relative file paths, images, and GitHub-style `#heading` anchors. Duplicate headings skip suffixes already used by earlier headings, including ones ending in `-1` or `-2`.
  Labels can span lines and contain balanced brackets, as in `[@dependabot[bot]](updates.md)`.
  Angle brackets preserve spaces and parentheses in the target, as in `[Guide](<docs v2(1).md> 'Title')`.
  Single-quoted, double-quoted and parenthesized titles are separate from the path.
  HTML `id` and `name` attributes on any element also count as anchors.
  So does the id of an attr_list at the end of a heading, such as `## Setup { #install }`, `{: #install}` or `{ id="9.7.0" }`; the attr_list stays out of the heading's slug.
  So do MyST targets: `(label)=` on its own line, and the `:name:` option of a directive.
  Destinations with a template expression, such as `{{ base }}/guide.md`, are skipped.
  Heading anchors keep inline link labels and omit images. For example, `## [Guide](docs.md)` gives `#guide` and `## Title [![CI](badge.svg)](ci-url)` gives `#title-`.
  Defined reference links use their labels too. HTML tags and emphasis markers drop out, entities are decoded, and underscores in names like `snake_case` stay.
- **Included files:** Checks that the files mdBook (`{{#include listing.rs:2:10}}`, `rustdoc_include` and `playground`) and MkDocs snippets (`--8<-- "part.md"`) copy into a page exist.
  An mdBook path is relative to the page. A snippet is looked up beside the page and in the folders above it, up to the repository root. It is reported as `[REVIEW]` if it isn't there and `mkdocs.yml` sets `base_path`, if it is only below the folder of a `mkdocs.yml` that sets none, or if its path can lead out of the repository.
  In code and HTML comments, these count only on pages of the book or site, which are below `src` or `docs` unless `book.toml` or `mkdocs.yml` names another folder. The same goes for the block form of a snippet. Elsewhere they are examples.
- **MDX pages:** Checks `.mdx` files too, without their imports, exports and expressions in braces.
  A link that starts with `/` or `@site/` and matches no file is a route of the site and is skipped. A heading anchor that isn't found is `[REVIEW]`, since a component can add headings. The heading ids `{#id}` and `{/* #id */}` count.
  `--ignore-url '\.mdx$'` leaves these files out.
- **HTML images:** Checks single- and double-quoted `src` values in `<img>` tags alongside Markdown images.
- **Redirect detection:** Flags `301`/`308` permanent redirects and prints the final destination URL so you can update stale links before they break.
- **External anchor review:** When an external link carries a `#fragment`, Linkguard fetches the destination HTML and looks for a matching `id` or `name`. A missing or unconfirmable anchor is reported as `[REVIEW]`, not broken, because headings may render client-side. `--fix-redirects` still rewrites a permanent redirect, preserving the written fragment when the redirect target omits one, while leaving the review warning visible. Fragments into non-HTML files are only flagged after a permanent redirect.
- **Zero runtime dependencies:** Uses Python 3.11+ standard library only for fast installs in CI.
- **CI & GitHub Action ready:** Exits with code `1` on failures and supports `--json` output.
- **Tested on real repositories:** See [real-repository testing](./docs/real-repository-testing.md) for results on httpx, the Rust Book, mkdocs-material, and more—including the known limits.

## Installation

```bash
pip install linkguard-cli
# or run without installing:
uvx linkguard-cli .
```

## Usage

```bash
# Scan the current repository
linkguard .

# Fast offline check (internal files & anchors only)
linkguard . --internal-only

# Fail CI if any link permanently redirects (e.g., renamed GitHub user/repo)
linkguard . --strict-redirects

# Fail CI if no Markdown files are found (e.g., a typo'd path)
linkguard . --fail-on-empty

# Automatically rewrite permanent redirects to their final URL
linkguard . --fix-redirects

# Ignore specific URLs by regex
linkguard . --ignore-url "localhost|example\.com"

# Machine-readable JSON output
linkguard . --json
```

## Configuration (`pyproject.toml`)

You can configure defaults in `[tool.linkguard]`:

```toml
[tool.linkguard]
internal_only = false
strict_redirects = true
fail_on_empty = true
timeout = 10.0
ignore_urls = ["localhost", "example\\.com"]
```

## GitHub Actions Usage

Add this to `.github/workflows/links.yml` in any repository (PR annotations are emitted automatically in GitHub Actions):

```yaml
name: Check Links
on: [push, pull_request]

permissions:
  contents: read

jobs:
  links:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: Aws-Abdulsattar/Linkguard@v0.6.0
        with:
          strict-redirects: "true"
```

### Action inputs

| Input | Default | Description |
| --- | --- | --- |
| `path` | `.` | File or directory to scan |
| `internal-only` | `false` | Only check internal file paths and heading anchors |
| `strict-redirects` | `false` | Treat permanent redirects (301/308) as failures |
| `fail-on-empty` | `false` | Fail when no Markdown files are found |
| `fix-redirects` | `false` | Rewrite permanent redirects to their final URL |
| `ignore-url` | _(empty)_ | Regex pattern for URLs or paths to skip |
| `timeout` | `10` | HTTP request timeout in seconds |

The Action passes inputs through environment variables (never shell
interpolation), pins its external actions to full commit SHAs, and runs
the exact code from the tag or SHA you pinned—not whatever PyPI serves
today. Pinning the Action itself to a full commit SHA works the same way.

## pre-commit

```yaml
repos:
  - repo: https://github.com/Aws-Abdulsattar/Linkguard
    rev: v0.6.0
    hooks:
      - id: linkguard
```

## Exit codes

- `0` — clean (redirects only fail with `--strict-redirects`, and
  `[REVIEW]` warnings do not fail on their own). A scan
  that finds no Markdown files also passes by default (use
  `--fail-on-empty` to make it exit `1`), with a `[WARNING]` that
  nothing was checked (JSON output reports `files_scanned` and
  `warning`), so an empty scan never looks like a checked one.
- `1` — broken links found, unfixed redirects in strict mode, or an
  empty scan with `--fail-on-empty`
- `2` — usage or configuration error (bad path, invalid regex or config)

## Contributing

See [CONTRIBUTING.md](./CONTRIBUTING.md) for local setup and testing instructions.

## License

[MIT](./LICENSE)
