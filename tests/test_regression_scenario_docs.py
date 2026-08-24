from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DOCUMENT = ROOT / "docs/REGRESSION_SCENARIOS.md"


def test_release_scenario_commands_use_isolated_qualification_suite() -> None:
    text = DOCUMENT.read_text(encoding="utf-8")

    assert text.count("soc-rl sim-qualify --fixture-id") == 4
    assert "soc-rl sim-qualification-suite" in text
    assert "--require-simulation-search-ready" in text
    assert "branch-test --allow-attached-branching --repeats" not in text
    assert "diagnostic-only" in text
