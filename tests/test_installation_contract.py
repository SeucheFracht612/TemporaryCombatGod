from __future__ import annotations

import tomllib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_core_install_and_console_entry_are_dependency_neutral() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))[
        "project"
    ]

    assert project["requires-python"] == ">=3.11"
    assert project["dependencies"] == []
    assert project["scripts"] == {"soc-rl": "soc_rl.cli:main"}
    assert project["optional-dependencies"]["gymnasium"] == ["gymnasium>=1.3,<2"]


def test_compatibility_document_makes_no_unqualified_game_support_claim() -> None:
    compatibility = (ROOT / "docs/COMPATIBILITY.md").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    assert "no unconditional supported-version list" in compatibility
    assert "does not contain canonical real-game qualification evidence" in compatibility
    assert "Exact hidden-RNG replay never establishes" in compatibility
    assert "./scripts/build-bridge.sh --build-only" in compatibility
    assert "docs/COMPATIBILITY.md" in readme
    assert "unqualified Songs of Conquest version as supported" in readme


def test_readme_documents_default_install_and_structured_cli_failures() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    assert "The default command builds and installs" in readme
    assert "./scripts/build-bridge.sh --build-only" in readme
    assert "compact JSON error on stderr" in readme
    assert "Offline artifact validators do not connect" in readme


def test_fake_quick_start_does_not_overclaim_real_bridge_coverage() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    assert "deterministic, capability-advertised subset" in readme
    assert "does not stand in for content discovery or real-game" in readme
