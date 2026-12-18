<<<<<<< HEAD
# linkguard

Check your Markdown documentation for **broken links**, **missing `#heading` anchors**, and **permanent redirects (301/308)**—such as GitHub links broken or redirected after a username or repository rename.

## Features

- **Internal link & anchor checks:** Verifies relative file paths, images, and GitHub-style `#heading` anchors.
- **Redirect detection:** Flags `301`/`308` permanent redirects and prints the final destination URL so you can update stale links before they break.
- **Zero runtime dependencies:** Uses Python 3.11+ standard library only for fast installs in CI.
- **CI & GitHub Action ready:** Exits with code `1` on failures and supports `--json` output.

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

# Ignore specific URLs by regex
linkguard . --ignore-url "localhost|example\.com"

# Machine-readable JSON output
linkguard . --json
```

## GitHub Actions Usage

Add this to `.github/workflows/links.yml` in any repository:

```yaml
name: Check Links
on: [push, pull_request]

jobs:
  links:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: Aws-Abdulsattar/linkguard@v0.1.0
        with:
          strict-redirects: "true"
```

## Contributing

See [CONTRIBUTING.md](./CONTRIBUTING.md) for local setup and testing instructions.

## License

[MIT](./LICENSE)
=======
# linkguard
>>>>>>> 0684ab78b478458b68da33e599ac4422f2d5a512
