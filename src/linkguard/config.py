"""Configuration loading from pyproject.toml."""

import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class LinkguardConfig:
    """Settings loaded from [tool.linkguard] in pyproject.toml."""

    internal_only: bool = False
    strict_redirects: bool = False
    timeout: float = 10.0
    ignore_urls: list[str] = field(default_factory=list)


def find_pyproject(start_path: Path) -> Path | None:
    """Locate the nearest pyproject.toml at or above start_path."""
    current = start_path.resolve()
    if current.is_file():
        current = current.parent

    for directory in (current, *current.parents):
        candidate = directory / "pyproject.toml"
        if candidate.is_file():
            return candidate
    return None


def load_config(start_path: Path) -> LinkguardConfig:
    """Load [tool.linkguard] from pyproject.toml if present."""
    pyproject_path = find_pyproject(start_path)
    if pyproject_path is None:
        return LinkguardConfig()

    with pyproject_path.open("rb") as f:
        data = tomllib.load(f)

    section = data.get("tool", {}).get("linkguard", {})
    if not isinstance(section, dict):
        return LinkguardConfig()

    ignore_urls = section.get("ignore_urls", [])
    if not isinstance(ignore_urls, list):
        ignore_urls = []

    return LinkguardConfig(
        internal_only=bool(section.get("internal_only", False)),
        strict_redirects=bool(section.get("strict_redirects", False)),
        timeout=float(section.get("timeout", 10.0)),
        ignore_urls=[str(pattern) for pattern in ignore_urls],
    )
