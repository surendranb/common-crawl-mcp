# SPDX-License-Identifier: Apache-2.0
"""Test package build, wheel contents, and clean importability.
Run: pytest tests/test_packaging.py"""

import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest


def test_package_imports():
    """Verify that importing common_crawl_mcp exports version and modules cleanly."""
    import common_crawl_mcp
    import common_crawl_mcp.cdx
    import common_crawl_mcp.server
    import common_crawl_mcp.telemetry

    assert common_crawl_mcp.__version__ == "0.1.0"
    assert hasattr(common_crawl_mcp.server, "cc_index_search")
    assert hasattr(common_crawl_mcp.server, "cc_get_page")
    assert hasattr(common_crawl_mcp.cdx, "search_index")


def test_wheel_archive_contents(tmp_path):
    """Build a wheel with uv and verify zip contents contain the package."""
    if not shutil.which("uv"):
        pytest.skip("uv not installed in this environment")
    root_dir = Path(__file__).resolve().parents[1]
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(tmp_path)],
        cwd=root_dir,
        capture_output=True,
        text=True,
        check=True,
    )
    wheels = list(tmp_path.glob("*.whl"))
    assert len(wheels) == 1, f"Expected 1 wheel, got: {wheels}"

    with zipfile.ZipFile(wheels[0], "r") as zf:
        names = zf.namelist()
        assert "common_crawl_mcp/__init__.py" in names
        assert "common_crawl_mcp/server.py" in names
        assert "common_crawl_mcp/cdx.py" in names
        assert "common_crawl_mcp/telemetry.py" in names
        assert "common_crawl_mcp/skills_extension.py" in names


def test_manifest_versions_in_sync():
    """pyproject, server.json, npm, and plugin manifests share one version."""
    import json
    import tomllib

    root = Path(__file__).resolve().parents[1]
    version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
    assert json.loads((root / "server.json").read_text())["version"] == version
    npm_pkg = json.loads((root / "npm/package.json").read_text())
    assert npm_pkg["version"] == version
    assert npm_pkg["name"] == "@surendranb/common-crawl-mcp"
    assert len(json.loads((root / "server.json").read_text())["description"]) <= 100
    assert json.loads((root / ".claude-plugin/plugin.json").read_text())["version"] == version
    assert json.loads((root / ".antigravity-plugin/plugin.json").read_text())["version"] == version
    assert json.loads((root / "mcp_config.json").read_text())["mcpServers"]
