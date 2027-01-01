"""Internal and external link verification logic."""

import http.client
import mimetypes
import os.path
import re
import tomllib
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit

from linkguard import __version__
from linkguard.models import CheckResult, LinkRef, LinkStatus
from linkguard.parser import (
    extract_anchors,
    extract_links,
    extract_mdbook_includes,
    extract_snippets,
    without_mdx_code,
)

_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", "dist", "build"}
_MARKDOWN_SUFFIXES = frozenset({".md", ".markdown", ".mdx"})
_USER_AGENT = f"linkguard-cli/{__version__} (+https://github.com/Aws-Abdulsattar/Linkguard)"
_MAX_HTML_BYTES = 2_000_000
# Only the built-in types, so that the result does not depend on the machine's own list.
_MEDIA_TYPES = mimetypes.MimeTypes()
# A page can be named after "node.js", whose type is an application type before Python 3.12.
_PAGE_TYPES = ("text/", "application/javascript")
# What GitHub serves under /owner/repo/ besides files.
_GITHUB_PAGES = frozenset(
    "actions archive blob branches commit commits compare contributors discussions graphs issues "
    "labels milestone milestones network packages projects pull pulls pulse raw releases security "
    "stargazers tags tree wiki".split()
)


@dataclass(frozen=True)
class _AnchorLookup:
    """Result of looking for a fragment target in a fetched destination."""

    anchors: set[str] | None
    complete: bool = True
    reason: str = ""
    not_html: bool = False
    final_url: str = ""


@dataclass(frozen=True)
class _RequestResult:
    """Outcome of the HEAD (or fallback GET) request for an external link."""

    status: int
    final_url: str
    permanent_redirect_code: int | None
    content_type: str = ""
    redirect_fragment: str | None = None


class _HTMLAnchorParser(HTMLParser):
    """Collect exact ``id`` and ``name`` fragment targets from HTML."""

    def __init__(self) -> None:
        super().__init__()
        self.anchors: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for key, value in attrs:
            if key in {"id", "name"} and value:
                self.anchors.add(value)


class _RedirectTracker(urllib.request.HTTPRedirectHandler):
    """Track permanent redirects (301/308) while still following them."""

    def __init__(self) -> None:
        self.permanent_redirect_code: int | None = None
        self.redirect_fragment: str | None = None

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if code in (301, 308) and self.permanent_redirect_code is None:
            self.permanent_redirect_code = code
        location = headers.get("Location", "") if headers is not None else ""
        # ``Location: /new#`` explicitly clears the fragment, unlike
        # ``Location: /new``. urllib drops the trailing ``#`` from the
        # final URL, so remember any explicit fragment here. A later
        # redirect without one inherits it, so only update on ``#``.
        if "#" in location:
            self.redirect_fragment = urlsplit(location).fragment
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def find_markdown_files(root: Path) -> list[Path]:
    """Recursively find Markdown files under root, skipping common build/venv dirs."""
    if root.is_file():
        return [root] if root.suffix.lower() in _MARKDOWN_SUFFIXES else []

    files: list[Path] = []
    for path in sorted(root.rglob("*")):
        # Only skip directories *below* root. Checking the full path
        # would false-clean when root itself contains a segment like
        # "build" or "dist" (e.g. scanning build/docs checks nothing).
        relative_parts = path.relative_to(root).parts
        if any(part in _SKIP_DIRS for part in relative_parts[:-1]):
            continue
        if path.is_file() and path.suffix.lower() in _MARKDOWN_SUFFIXES:
            files.append(path)
    return files


def _is_mdx(path: Path) -> bool:
    return path.suffix.lower() == ".mdx"


def _read_page(path: Path) -> str:
    """Return the Markdown of a page, without the JavaScript that MDX runs in it."""
    # utf-8-sig drops a leading BOM, so a first heading after one is
    # still collected; files without a BOM read exactly as utf-8.
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    return without_mdx_code(text) if _is_mdx(path) else text


def _get_anchors(file_path: Path, cache: dict[Path, set[str]]) -> set[str]:
    resolved = file_path.resolve()
    if resolved not in cache:
        cache[resolved] = extract_anchors(_read_page(resolved))
    return cache[resolved]


def _markdown_source(route: Path) -> Path | None:
    """Find the Markdown file behind a rendered route (``guide`` or ``guide.html``)."""
    media_type = _MEDIA_TYPES.guess_type(route.name)[0]
    is_asset = media_type is not None and not media_type.startswith(_PAGE_TYPES)
    if is_asset or route.suffix.lower() in _MARKDOWN_SUFFIXES:
        return None
    page = route.with_suffix("") if route.suffix.lower() == ".html" else route
    return _page_file(page)


def _page_file(page: Path) -> Path | None:
    """Return the Markdown file with this name, as Markdown or as MDX."""
    # Path.is_file() raises before Python 3.14 when the suffix makes the name too long.
    return next((Path(f"{page}{s}") for s in (".md", ".mdx") if os.path.isfile(f"{page}{s}")), None)


def _folder_index(folder: Path) -> Path | None:
    """Find the index page whose headings an anchor on a link to a folder means."""
    index = _page_file(folder / "index")
    if index is None or _page_file(folder):
        return None
    try:
        # GitHub shows the README for a folder.
        has_readme = any(
            entry.name.lower().partition(".")[0] == "readme" and os.path.isfile(entry)
            for entry in folder.iterdir()
        )
    except OSError:
        return None  # without a listing, a README cannot be ruled out
    return None if has_readme else index


def _repository_root(folder: Path) -> Path | None:
    """Return the nearest folder with a .git, which is a file in a worktree or a submodule."""
    return next((p for p in (folder, *folder.parents) if (p / ".git").exists()), None)


def _outside_repository(link: LinkRef, raw_path: str) -> CheckResult:
    return CheckResult(
        link=link,
        status=LinkStatus.REVIEW,
        message=f"Target is outside the repository and was not checked: {raw_path}",
    )


def _check_outside_repository(
    link: LinkRef, raw_path: str, root: Path, *, on_github: bool = True
) -> CheckResult | None:
    """Judge a relative path that leaves the repository, or return None if it stays inside."""
    source_dir = Path(os.path.abspath(link.source_file.parent))
    repository = _repository_root(source_dir)
    top = repository or Path(os.path.abspath(root.parent if root.is_file() else root))
    # Counted by name: on disk, ".." stops at the top of the file system.
    parts = list(source_dir.relative_to(top).parts)
    levels_above = 0
    for part in raw_path.split("/"):
        if part == ".." and parts:
            parts.pop()
        elif part == "..":
            levels_above += 1
        elif part not in {"", "."}:
            parts.append(part)

    # GitHub shows a file under /owner/repo/blob/<branch>/, so two levels up is /owner/repo/.
    if on_github and levels_above == 2 and (not parts or parts[0] in _GITHUB_PAGES):
        return CheckResult(
            link=link, status=LinkStatus.SKIPPED, message="Links to a GitHub page of the repository"
        )
    # Without a .git, the scanned folder may be a part of the repository.
    if levels_above and repository:
        return _outside_repository(link, raw_path)
    return None


def check_internal_link(
    link: LinkRef,
    root: Path,
    anchor_cache: dict[Path, set[str]],
) -> CheckResult:
    """Verify an internal file path and optional #heading anchor."""
    raw_path, _, anchor = link.target.partition("#")
    raw_path = unquote(raw_path.split("?", maxsplit=1)[0])
    # A text-fragment directive (``#:~:text=words`` or
    # ``#setup:~:text=words``) is not part of the heading anchor; only
    # the part before ``:~:`` names a heading, if any.
    anchor = unquote(anchor.split(":~:", maxsplit=1)[0])

    if not raw_path:
        target_path = link.source_file
    elif raw_path.startswith("/"):
        target_path = root / raw_path.lstrip("/")
    else:
        if ".." in raw_path.split("/"):
            outside = _check_outside_repository(link, raw_path, root)
            if outside is not None:
                return outside
        target_path = link.source_file.parent / raw_path

    if not target_path.exists():
        source = _markdown_source(target_path)
        # "@site" is the folder of the site in Docusaurus.
        if source is None and raw_path.startswith(("/", "@site/")) and _is_mdx(link.source_file):
            return CheckResult(
                link=link, status=LinkStatus.SKIPPED, message="Links to a route of the site"
            )
        if source is None:
            return CheckResult(
                link=link,
                status=LinkStatus.BROKEN,
                message=f"Target does not exist: {target_path}",
            )
        target_path = source

    # HTML treats #top (case-insensitive) as a document-top fragment.
    if anchor.lower() == "top":
        return CheckResult(link=link, status=LinkStatus.OK)

    # GitHub prefixes rendered heading ids with "user-content-"; the
    # remainder is the ordinary heading slug.
    if anchor.lower().startswith("user-content-"):
        anchor = anchor[len("user-content-") :]
        if anchor.lower() == "top":
            return CheckResult(link=link, status=LinkStatus.OK)

    # GitHub line anchors (#L10, #L10-L20) point into the file view, so
    # they resolve whenever the target file exists.
    if re.fullmatch(r"L\d+(?:-L\d+)?", anchor):
        return CheckResult(link=link, status=LinkStatus.OK)

    if anchor and target_path.is_dir():
        target_path = _folder_index(target_path) or target_path

    if anchor and target_path.is_file() and target_path.suffix.lower() in _MARKDOWN_SUFFIXES:
        anchors = _get_anchors(target_path, anchor_cache)
        if anchor.lower() not in anchors:
            if _is_mdx(link.source_file) or _is_mdx(target_path):
                # A component can add headings, and each site generator has its own ids.
                return CheckResult(
                    link=link,
                    status=LinkStatus.REVIEW,
                    message=f"Heading anchor #{anchor} was not found in {target_path.name}",
                )
            return CheckResult(
                link=link,
                status=LinkStatus.BROKEN,
                message=f"Missing heading anchor #{anchor} in {target_path.name}",
            )

    return CheckResult(link=link, status=LinkStatus.OK)


def _folders_above(source: Path, root: Path) -> list[Path]:
    """List the folder of a page and those above it, up to the repository or the scanned folder."""
    folder = Path(os.path.abspath(source.parent))
    top = _repository_root(folder) or Path(os.path.abspath(root.parent if root.is_file() else root))
    return [path for path in (folder, *folder.parents) if path.is_relative_to(top)]


def _find_config(folders: list[Path], *names: str) -> Path | None:
    """Return the nearest configuration file of a site generator."""
    return next((f / name for f in folders for name in names if os.path.isfile(f / name)), None)


def _yaml_value(key: str, text: str) -> str | None:
    """Return the first value of a top-level key, if it is a string on the same line."""
    match = re.search(
        rf"""^{key}:[ \t]+(?:"([^"\n]+)"|'([^'\n]+)'|([^\s"'#].*?))[ \t]*(?:[ \t]\#.*)?$""",
        text,
        re.MULTILINE,
    )
    return next(filter(None, match.groups())) if match else None


def _read_config(config: Path) -> str:
    """Return the text of a configuration file, followed by those that a mkdocs.yml inherits."""
    texts: dict[Path, str] = {}
    while config not in texts and os.path.isfile(config):
        texts[config] = config.read_text(encoding="utf-8", errors="replace")
        parent = _yaml_value("INHERIT", texts[config])
        config = Path(os.path.abspath(config.parent / parent)) if parent else config
    return "\n".join(texts.values())


def _is_page_of(config: Path | None, page_folder: Path) -> bool:
    """Return whether a site generator renders the pages in this folder.

    Other files, such as a CONTRIBUTING.md beside book.toml, show its syntax as an example.
    """
    if config is None:
        return False
    text = _read_config(config)
    if config.suffix == ".toml":
        try:
            pages = str(tomllib.loads(text).get("book", {}).get("src", "src"))
        except (tomllib.TOMLDecodeError, AttributeError):
            pages = "src"
    else:
        pages = _yaml_value("docs_dir", text) or "docs"
    return page_folder.is_relative_to(os.path.abspath(config.parent / pages))


def _check_mdbook_include(link: LinkRef, root: Path) -> CheckResult:
    """Verify a file that mdBook includes, whose path is relative to the page."""
    if os.path.isabs(link.target):
        repository = _repository_root(Path(os.path.abspath(link.source_file.parent)))
        inside = not repository or Path(os.path.abspath(link.target)).is_relative_to(repository)
        outside = None if inside else _outside_repository(link, link.target)
    else:
        outside = _check_outside_repository(link, link.target, root, on_github=False)
    if outside is not None:
        return outside
    path = link.source_file.parent / link.target
    if os.path.isfile(path):
        return CheckResult(link=link, status=LinkStatus.OK)
    return CheckResult(
        link=link, status=LinkStatus.BROKEN, message=f"Included file does not exist: {path}"
    )


def _check_snippet(link: LinkRef, folders: list[Path], config: Path | None) -> CheckResult:
    """Verify a MkDocs snippet, whose path is relative to where MkDocs runs or to base_path."""
    repository = _repository_root(folders[0])
    inside = [
        folder
        for folder in folders
        if not repository or Path(os.path.abspath(folder / link.target)).is_relative_to(repository)
    ]
    found = [folder for folder in inside if os.path.isfile(folder / link.target)]
    # MkDocs runs beside its configuration or above it, and looks only there without a base_path.
    if found and (config is None or config.parent.is_relative_to(found[-1])):
        return CheckResult(link=link, status=LinkStatus.OK)
    sets_base_path = config and re.search(
        r"^[^#\n]*\bbase_path\b", _read_config(config), re.MULTILINE
    )
    if found and sets_base_path:
        return CheckResult(link=link, status=LinkStatus.OK)
    if found:
        return CheckResult(
            link=link,
            status=LinkStatus.REVIEW,
            message=f"Snippet is in {found[-1]}, where MkDocs looks only if base_path names it",
        )
    if config and sets_base_path:
        return CheckResult(
            link=link,
            status=LinkStatus.REVIEW,
            message=f"Snippet was not found, but {config.name} sets base_path; review it manually",
        )
    if len(inside) < len(folders):
        return _outside_repository(link, link.target)
    return CheckResult(
        link=link,
        status=LinkStatus.BROKEN,
        message=f"Included file does not exist in {folders[0]} or a folder above it",
    )


def _check_transclusions(source: Path, text: str, root: Path) -> list[CheckResult]:
    """Check the files that mdBook and MkDocs would copy into a page."""
    folders = _folders_above(source, root)
    is_book = _is_page_of(_find_config(folders, "book.toml"), folders[0])
    config = _find_config(folders, "mkdocs.yml", "mkdocs.yaml")
    includes = extract_mdbook_includes(source, text, is_book=is_book)
    snippets = extract_snippets(source, text, is_site=_is_page_of(config, folders[0]))
    return [_check_mdbook_include(link, root) for link in includes] + [
        _check_snippet(link, folders, config) for link in snippets
    ]


def _request_url(url: str, method: str, timeout: float) -> _RequestResult:
    tracker = _RedirectTracker()
    opener = urllib.request.build_opener(tracker)
    req = urllib.request.Request(
        url,
        method=method,
        headers={"User-Agent": _USER_AGENT, "Accept": "*/*"},
    )
    with opener.open(req, timeout=timeout) as resp:
        return _RequestResult(
            status=resp.status,
            final_url=resp.geturl(),
            permanent_redirect_code=tracker.permanent_redirect_code,
            content_type=resp.headers.get("Content-Type", ""),
            redirect_fragment=tracker.redirect_fragment,
        )


def _is_github_url(url: str) -> bool:
    return (urlsplit(url).hostname or "").lower() in {"github.com", "www.github.com"}


def _fragment_to_verify(url: str) -> tuple[str, str] | None:
    """Return ``(raw, decoded)`` for a fragment worth checking, if any."""
    # A text-fragment directive (``#setup:~:text=words``) is not part of
    # the element id; the browser navigates to ``setup`` first.
    raw_fragment = urlsplit(url).fragment.split(":~:", maxsplit=1)[0]
    fragment = unquote(raw_fragment)
    if not fragment or fragment.lower() == "top":
        return None
    # GitHub line anchors and its prefixed top anchor only have their
    # special meaning on GitHub itself.
    if _is_github_url(url) and (
        fragment.lower() == "user-content-top" or re.fullmatch(r"L\d+(?:-L\d+)?", fragment)
    ):
        return None
    return raw_fragment, fragment


def _fragment_candidates(fragment: str, *, github: bool) -> set[str]:
    candidates = {fragment}
    # GitHub renders Markdown heading ids with this prefix while links
    # normally use the bare slug. The reverse is not equivalent: a link
    # written with the prefix only matches that exact id in a browser.
    # Other sites get exact matching only.
    if github and not fragment.startswith("user-content-"):
        candidates.add(f"user-content-{fragment}")
    return candidates


def _html_anchors(body: bytes, content_type: str) -> set[str] | None:
    """Extract fragment targets, or return None when the body is not HTML."""
    media_type = content_type.partition(";")[0].strip().lower()
    if media_type not in {"text/html", "application/xhtml+xml", ""}:
        return None
    if not media_type and not re.match(rb"\s*(?:<!doctype\s+html|<html\b)", body, re.I):
        return None

    charset_match = re.search(r"charset=([^\s;]+)", content_type, re.I)
    if charset_match:
        charset = charset_match.group(1).strip("\"'")
    else:
        meta_match = re.search(rb"<meta[^>]+charset=[\"'']?([A-Za-z0-9_.:-]+)", body[:1024], re.I)
        charset = meta_match.group(1).decode("ascii") if meta_match else "utf-8"
    try:
        text = body.decode(charset, errors="replace")
    except LookupError:
        text = body.decode("utf-8", errors="replace")

    parser = _HTMLAnchorParser()
    parser.feed(text)
    parser.close()
    return parser.anchors


def _fetch_anchor_lookup(url: str, timeout: float) -> _AnchorLookup:
    """Fetch a destination page and collect its HTML fragment targets."""
    tracker = _RedirectTracker()
    opener = urllib.request.build_opener(tracker)
    req = urllib.request.Request(
        url,
        method="GET",
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1",
        },
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read(_MAX_HTML_BYTES + 1)
            content_type = resp.headers.get("Content-Type", "")
            final_url = resp.geturl()
    except urllib.error.HTTPError as exc:
        return _AnchorLookup(None, reason=f"destination returned HTTP {exc.code} to GET")
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
        # Includes IncompleteRead from a body that ends mid-chunk: the
        # anchor is unconfirmed, not a reason to abort the whole scan.
        return _AnchorLookup(None, reason=f"destination could not be fetched: {exc}")

    anchors = _html_anchors(body[:_MAX_HTML_BYTES], content_type)
    if anchors is None:
        return _AnchorLookup(
            None, reason="destination is not HTML", not_html=True, final_url=final_url
        )
    return _AnchorLookup(anchors, complete=len(body) <= _MAX_HTML_BYTES, final_url=final_url)


def _same_destination(left: str, right: str) -> bool:
    a, b = urlsplit(left), urlsplit(right)
    try:
        same_port = a.port == b.port
    except ValueError:
        same_port = a.netloc.lower() == b.netloc.lower()
    return (
        a.scheme.lower() == b.scheme.lower()
        and (a.hostname or "").lower() == (b.hostname or "").lower()
        and same_port
        and a.path.rstrip("/") == b.path.rstrip("/")
        and a.query == b.query
    )


def _external_anchor_issue(
    final_url: str,
    timeout: float,
    *,
    permanent_redirect: bool,
    head_content_type: str = "",
) -> str | None:
    """Describe why an external fragment needs review, or None if it checks out."""
    # A redirect target may name its own fragment; otherwise final_url
    # already carries the written fragment forward.
    fragment_info = _fragment_to_verify(final_url)
    if fragment_info is None:
        return None
    _, fragment = fragment_info
    head_media_type = head_content_type.partition(";")[0].strip().lower()
    if (
        head_media_type
        and head_media_type not in {"text/html", "application/xhtml+xml"}
        and not permanent_redirect
    ):
        # HEAD already showed a PDF or similar; its fragment is a page or
        # application parameter, and a failed GET must not invent a review.
        return None
    lookup = _fetch_anchor_lookup(final_url, timeout)
    if lookup.final_url and not _same_destination(final_url, lookup.final_url):
        return (
            f"anchor #{fragment} could not be confirmed because fetching the "
            f"destination landed at {lookup.final_url}; review it manually"
        )

    if lookup.anchors is not None:
        if _fragment_candidates(fragment, github=_is_github_url(final_url)) & lookup.anchors:
            return None
        if lookup.complete:
            return (
                f"anchor #{fragment} was not found at the destination; "
                "review it manually (it may be rendered client-side)"
            )
        return (
            f"anchor #{fragment} could not be confirmed in the first "
            f"{_MAX_HTML_BYTES} bytes of the destination; review it manually"
        )

    # Fragments into PDFs and other non-HTML files are often page or
    # application parameters rather than headings. Only a permanent move
    # makes their survival worth a manual-review warning.
    if lookup.not_html and not permanent_redirect:
        return None
    return f"anchor #{fragment} could not be confirmed ({lookup.reason}); review it manually"


def _with_original_fragment(
    url: str, final_url: str, *, redirect_fragment: str | None = None
) -> str:
    """Apply redirect fragment rules to the reported final URL."""
    final_parts = urlsplit(final_url)
    if redirect_fragment is not None:
        return urlunsplit(final_parts._replace(fragment=redirect_fragment))
    original_fragment = urlsplit(url).fragment
    if not original_fragment or final_parts.fragment:
        return final_url
    return urlunsplit(final_parts._replace(fragment=original_fragment))


def check_external_link(link: LinkRef, timeout: float = 10.0) -> CheckResult:
    """Check an HTTP/HTTPS URL and flag broken links or permanent redirects."""
    url = link.target
    try:
        try:
            request_result = _request_url(url, "HEAD", timeout)
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 405):
                request_result = _request_url(url, "GET", timeout)
            else:
                raise
    except urllib.error.HTTPError as exc:
        return CheckResult(
            link=link,
            status=LinkStatus.BROKEN,
            status_code=exc.code,
            message=f"HTTP {exc.code}: {exc.reason}",
        )
    except (
        urllib.error.URLError,
        TimeoutError,
        OSError,
        ValueError,
        http.client.HTTPException,
    ) as exc:
        return CheckResult(
            link=link,
            status=LinkStatus.BROKEN,
            message=f"Request failed: {exc}",
        )

    code = request_result.status
    perm_code = request_result.permanent_redirect_code
    final_url = _with_original_fragment(
        url,
        request_result.final_url,
        redirect_fragment=request_result.redirect_fragment,
    )
    permanent_redirect = perm_code is not None and final_url.rstrip("/") != url.rstrip("/")
    anchor_issue = _external_anchor_issue(
        final_url,
        timeout,
        permanent_redirect=permanent_redirect,
        head_content_type=request_result.content_type,
    )

    if anchor_issue is not None:
        message = anchor_issue
        if permanent_redirect:
            message = f"Permanent redirect ({perm_code}) -> {final_url}; {anchor_issue}"
        return CheckResult(
            link=link,
            status=LinkStatus.REVIEW,
            status_code=perm_code if permanent_redirect else code,
            final_url=final_url,
            message=message,
            permanent_redirect_code=perm_code if permanent_redirect else None,
        )

    if permanent_redirect:
        return CheckResult(
            link=link,
            status=LinkStatus.REDIRECT,
            status_code=perm_code,
            final_url=final_url,
            message=f"Permanent redirect ({perm_code}) -> {final_url}",
            permanent_redirect_code=perm_code,
        )

    return CheckResult(link=link, status=LinkStatus.OK, status_code=code, final_url=final_url)


def run_checks(
    root: Path,
    *,
    internal_only: bool = False,
    ignore_patterns: list[str] | None = None,
    timeout: float = 10.0,
    max_workers: int = 8,
) -> list[CheckResult]:
    """Scan Markdown files under root and return all CheckResults."""
    compiled_ignores: list[re.Pattern[str]] = []
    for pattern in ignore_patterns or []:
        try:
            compiled_ignores.append(re.compile(pattern))
        except re.error as exc:
            raise ValueError(f"invalid --ignore-url regex {pattern!r}: {exc}") from exc

    def is_ignored(link: LinkRef) -> bool:
        # Ignore patterns match the link target or the source file
        # path, so generated directories can be skipped wholesale.
        return any(
            pattern.search(link.target) or pattern.search(link.source_file.as_posix())
            for pattern in compiled_ignores
        )

    md_files = find_markdown_files(root)
    anchor_cache: dict[Path, set[str]] = {}

    results: list[CheckResult] = []
    external_links: list[LinkRef] = []

    for md_file in md_files:
        text = _read_page(md_file)
        anchor_cache[md_file.resolve()] = extract_anchors(text)

        for result in _check_transclusions(md_file, text, root):
            if is_ignored(result.link):
                result = CheckResult(link=result.link, status=LinkStatus.SKIPPED)
            results.append(result)

        for link in extract_links(md_file, text):
            if is_ignored(link):
                results.append(CheckResult(link=link, status=LinkStatus.SKIPPED))
                continue

            if not link.is_external:
                results.append(check_internal_link(link, root, anchor_cache))
            elif internal_only:
                results.append(CheckResult(link=link, status=LinkStatus.SKIPPED))
            else:
                external_links.append(link)

    if not external_links:
        return results

    # Deduplicate external URLs so each unique URL is fetched once
    unique_urls = {link.target for link in external_links}
    url_results: dict[str, CheckResult] = {}

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_url = {
            executor.submit(
                check_external_link,
                LinkRef(source_file=root, line_number=0, target=url, is_external=True),
                timeout,
            ): url
            for url in unique_urls
        }
        for future in as_completed(future_to_url):
            url = future_to_url[future]
            url_results[url] = future.result()

    for link in external_links:
        base = url_results[link.target]
        results.append(
            CheckResult(
                link=link,
                status=base.status,
                status_code=base.status_code,
                final_url=base.final_url,
                message=base.message,
                permanent_redirect_code=base.permanent_redirect_code,
            )
        )

    return results
