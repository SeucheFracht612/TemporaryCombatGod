from __future__ import annotations

import re
import tomllib
from pathlib import Path

import soc_rl
from soc_rl.fake_bridge import FakeBridgeState


ROOT = Path(__file__).resolve().parents[1]


def test_release_version_is_identical_in_python_metadata_and_bridge():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    bridge_source = (ROOT / "bridge/SocRlBridge/BridgePlugin.cs").read_text(
        encoding="utf-8"
    )
    match = re.search(
        r'public const string Version\s*=\s*"([^"]+)"', bridge_source
    )

    assert match is not None, "BridgeMetadata.Version is missing"
    assert pyproject["project"]["version"] == soc_rl.__version__ == match.group(1)
    ping = FakeBridgeState().call("ping", {})
    assert ping["bridge_version"] == soc_rl.__version__
    assert ping["protocol"] == "soc-rl/0.1"
    assert all(
        isinstance(ping[field], str) and ping[field]
        for field in ("game_version", "unity_version", "runtime_platform")
    )


def test_typed_package_marker_is_included_in_project_metadata() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    assert (ROOT / "src/soc_rl/py.typed").is_file()
    assert "py.typed" in pyproject["tool"]["setuptools"]["package-data"]["soc_rl"]
