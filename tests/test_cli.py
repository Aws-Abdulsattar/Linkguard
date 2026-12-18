"""Tests for the linkguard CLI."""

import json
from pathlib import Path
from unittest.mock import patch

from linkguard.cli import main
from linkguard.models import CheckResult, LinkStatus


def test_cli_internal_only_clean(tmp_path: Path, capsys) -> None:
    (tmp_path / "README.md").write_text("# Hi\n\n[Self](#hi)\n", encoding="utf-8")
    exit_code = main([str(tmp_path), "--internal-only"])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert "1 ok, 0 redirects, 0 broken" in captured.out


def test_cli_strict_redirects_fails(tmp_path: Path, capsys) -> None:
    readme = tmp_path / "README.md"
    readme.write_text("[Moved](https://github.com/old/repo)\n", encoding="utf-8")

    def fake_external(link, timeout=10.0):
        return CheckResult(
            link=link,
            status=LinkStatus.REDIRECT,
            status_code=301,
            final_url="https://github.com/new/repo",
            message="Permanent redirect (301) -> https://github.com/new/repo",
        )

    with patch("linkguard.checker.check_external_link", side_effect=fake_external):
        exit_code = main([str(tmp_path), "--strict-redirects", "--json"])

    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert exit_code == 1
    assert data[0]["status"] == "redirect"
    assert data[0]["final_url"] == "https://github.com/new/repo"
