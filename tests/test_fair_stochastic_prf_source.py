from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "bridge/SocRlBridge/Game/FairStochasticPrf.cs"


def _source() -> str:
    return SOURCE.read_text(encoding="utf-8")


def test_prf_uses_reserved_domains_and_standard_keyed_primitives() -> None:
    source = _source()

    for domain in (
        "combatgod.fair-stochastic/session/v1",
        "combatgod.fair-stochastic/node/v1",
        "combatgod.fair-stochastic/unity/v1",
        "combatgod.fair-stochastic/instance-seed/v1",
        "combatgod.fair-stochastic/sentinel-retry/v1",
    ):
        assert domain in source
    assert "HMACSHA256" in source
    assert "RandomNumberGenerator.Create()" in source
    assert "RFC 5869 test case 1" in source
    assert "3cb25f25faacd57a90434f64d0362f2a" in source


def test_node_derivation_has_only_parent_action_sample_set_and_sample_inputs() -> None:
    source = _source()
    start = source.index("internal static FairStochasticDerivedMaterial DeriveSample")
    end = source.index("internal static byte[] DeriveSentinelRetry", start)
    method = source[start:end]

    assert "parentLineageKey" in method
    assert "semanticAction" in method
    assert "sampleSetId" in method
    assert "sampleIndex" in method
    for forbidden in (
        "requestId",
        "sessionId",
        "stateHash",
        "EngineState",
        "DateTime",
        "Guid",
        "UnityEngine.Random",
    ):
        assert forbidden not in method

    assert "RequireSampleSetId(sampleSetId)" in method
    assert "sampleSetIdentity" in method


def test_semantic_action_identity_removes_only_display_labels_and_sorts_keys() -> None:
    source = _source()

    assert 'clone.Remove("spell")' in source
    assert 'clone.Remove("ability")' in source
    assert ".OrderBy(property => property.Name, StringComparer.Ordinal)" in source
    assert "JTokenType.Float" not in source
    assert "unsupported token" in source
    assert "WriteInt32BigEndian" in source


def test_seed_material_is_fixed_width_owned_and_wiped() -> None:
    source = _source()

    assert "internal const int KeyBytes = 32" in source
    assert "controllerSeed.Length != KeyBytes" in source
    assert "System.Threading.Volatile.Write" in source
    assert "finally" in source
    assert "FairStochasticPrf.Wipe(_nodeKey)" in source
    assert "FairStochasticPrf.Wipe(_unityMaterial)" in source
    assert "FairStochasticPrf.Wipe(_instanceSeedMaterial)" in source


def test_prf_helper_cannot_publish_runtime_qualification() -> None:
    source = _source()

    assert "qualification_ready" not in source
    assert "real_game_qualified" not in source
    assert "competitive_search_ready" not in source
    assert "AgentObservation" not in source
