from __future__ import annotations

import tomllib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_package_declares_readme_license_and_typed_marker() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    assert project["project"]["readme"] == "README.md"
    assert project["project"]["license"] == "Apache-2.0"
    assert project["project"]["license-files"] == ["LICENSE"]
    assert (ROOT / "LICENSE").read_text(encoding="utf-8").startswith(
        "                                 Apache License"
    )
    assert (ROOT / "src/soc_rl/py.typed").is_file()


def test_public_ci_fetches_history_and_runs_release_gates() -> None:
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")

    assert "fetch-depth: 0" in workflow
    assert "python -m pytest" in workflow
    assert "python scripts/check-public-hygiene.py" in workflow
    assert "python -m build" in workflow
    assert "Smoke-test wheel in a fresh environment" in workflow
    assert "pip install --no-deps dist/*.whl" in workflow
    assert "joinpath('py.typed').is_file()" in workflow
    assert 'bin/soc-rl\" --help' in workflow
    assert "test_bridge_source_safety.py" in workflow
    assert "proprietary assemblies" in workflow


def test_public_contract_typecheck_is_strict_and_ci_gated() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    mypy = project["tool"]["mypy"]
    checked = set(mypy["files"])

    assert "mypy>=1.14,<2" in project["project"]["optional-dependencies"]["dev"]
    assert mypy["strict"] is True
    assert mypy["warn_unused_configs"] is True
    # Directory targets make every current and future package module part of the
    # strict public typing gate; a hand-maintained file allowlist can silently omit
    # a newly exported module.
    assert {"src/soc_rl", "typing_tests"} <= checked
    assert (ROOT / "typing_tests/public_runtime_contracts.py").is_file()
    assert (ROOT / "typing_tests/stochastic_qualification_runner.py").is_file()

    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "python -m mypy" in workflow


def test_optional_gymnasium_extra_is_narrow_and_exercised_in_ci() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    extras = project["project"]["optional-dependencies"]

    assert extras["gymnasium"] == ["gymnasium>=1.3,<2"]
    assert "gymnasium>=1.3,<2" in extras["dev"]
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert ".[dev,gymnasium]" in workflow
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert ".[gymnasium]" in readme
    assert "docs/GYMNASIUM.md" in readme


def test_contribution_policy_forbids_proprietary_material_and_model_lock_in() -> None:
    text = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")

    assert "decompiled source" in text
    assert "must remain importable without Gym, PyTorch, JAX" in text
    assert "Never promote `search_ready`" in text
