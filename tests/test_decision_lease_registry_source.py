from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCE_PATH = ROOT / "bridge/SocRlBridge/Game/DecisionLeaseRegistry.cs"
DOC_PATH = ROOT / "docs/DECISION_LEASE_REGISTRY.md"
RUNTIME_PROJECT = (
    ROOT
    / "tests/csharp/DecisionLeaseRegistryContract/DecisionLeaseRegistryContract.csproj"
)
NETSTANDARD_PROJECT = RUNTIME_PROJECT.with_name(
    "DecisionLeaseRegistryNetstandardCompile.csproj"
)


def _source() -> str:
    return SOURCE_PATH.read_text(encoding="utf-8")


def _section(source: str, start: str, end: str) -> str:
    return source.split(start, 1)[1].split(end, 1)[0]


def test_registry_is_private_and_has_no_wire_or_game_surface() -> None:
    source = _source()
    assert "internal sealed class DecisionLeaseRegistry : IDisposable" in source
    assert "internal sealed class DecisionLeaseExecutionFailedException" in source
    assert "public sealed class DecisionLeaseRegistry" not in source
    assert "internal sealed class DecisionLeasePrivateContext" in source
    assert "ISanitizedDecisionTerminalPayloadOwner" in source
    for forbidden in (
        "UnityEngine",
        "Newtonsoft",
        "JObject",
        "JToken",
        "JsonProperty",
        "JsonConvert",
        "System.Random",
        "BattleState",
        "IGameAdapter",
    ):
        assert forbidden not in source
    for forbidden_method in (
        "ToJson(",
        "FromJson(",
        "Serialize(",
        "Deserialize(",
        "Snapshot(",
        "Restore(",
        "Fork(",
        "Clone(",
    ):
        assert forbidden_method not in source


def test_token_is_exact_canonical_128_bit_base64url_from_os_csprng() -> None:
    source = _source()
    assert 'internal const string TokenPrefix = "dec_";' in source
    assert "internal const int TokenPayloadBytes = 16;" in source
    assert "internal const int TokenPayloadCharacters = 22;" in source
    assert "internal const int MaximumTokenCollisionAttempts = 32;" in source
    assert "RandomNumberGenerator.Create()" in source
    assert "_entropy.GetBytes(_bindingKey);" in source
    assert "_entropy.GetBytes(tokenPayload);" in source
    assert "TryDecodeCanonicalBase64Url128" in source
    assert "bitCount != 4" in source
    assert "accumulator != 0U" in source
    assert "EncodeBase64Url128(tokenPayload)" in source

    constructors = re.findall(
        r"internal DecisionLeaseRegistry\((.*?)\)\s*(?::|\{)", source, re.DOTALL
    )
    assert constructors
    assert all("RandomNumberGenerator" not in signature for signature in constructors)
    assert all("seed" not in signature.lower() for signature in constructors)


def test_registry_retains_keyed_bindings_not_token_or_raw_context_values() -> None:
    source = _source()
    assert "internal const int BindingKeyBytes = 32;" in source
    assert "new HMACSHA256(_bindingKey)" in source
    for domain in (
        "controller-owner",
        "battle-authority",
        "simulation-lineage",
        "complete-engine-state",
        "authoritative-actor",
        "canonical-public-agent-observation",
        "decision-token",
        "canonical-ordered-legal-action-set",
        "ordered-action-member-fingerprints",
        "exact-action-member-fingerprint",
        "exact-step-request-fingerprint",
    ):
        assert f'"{domain}"' in source

    active = _section(
        source, "private sealed class ActiveLease", "private sealed class TerminalLease"
    )
    terminal = _section(
        source, "private sealed class TerminalLease", "private readonly object _gate"
    )
    for retained in (active, terminal):
        assert "string Token" not in retained
        assert "string Owner" not in retained
        assert "string Battle" not in retained
        assert "string Lineage" not in retained
        assert "InternalId" not in retained
        assert "Ref;" not in retained
        assert "byte[] TokenBinding" in retained
        assert "byte[] OwnerBinding" in retained
        assert "byte[] BattleAuthorityBinding" in retained
        assert "byte[] SimulationLineageBinding" in retained
    for private_decision_binding in (
        "byte[] CompleteEngineStateBinding",
        "byte[] ActorBinding",
        "byte[] ObservationBinding",
    ):
        assert private_decision_binding in active
        assert private_decision_binding not in terminal


def test_private_context_binds_complete_state_actor_refs_and_public_projection() -> (
    None
):
    source = _source()
    context = _section(
        source,
        "internal sealed class DecisionLeasePrivateContext",
        "internal enum DecisionLeasePhase",
    )
    for required in (
        "completeEngineStateDigest",
        "activeTeamInternalId",
        "activeTroopInternalId",
        "activeCommanderInternalId",
        "activeTeamRef",
        "activeTroopRef",
        "activeCommanderRef",
        "canonicalPublicObservationDigest",
    ):
        assert required in context
    assert "TeamReferencePrefix" in context
    assert "TroopReferencePrefix" in context
    assert "CommanderReferencePrefix" in context
    assert "CopyCompleteEngineStateDigest" in context
    assert "CopyCanonicalPublicObservationDigest" in context
    assert "DecisionLeaseRegistry.Wipe(_completeEngineStateDigest)" in context
    assert "DecisionLeaseRegistry.Wipe(_canonicalPublicObservationDigest)" in context


def test_terminal_replay_has_a_minimal_authority_only_context() -> None:
    source = _source()
    replay_context = _section(
        source,
        "internal sealed class DecisionLeaseReplayAuthorityContext",
        "internal enum DecisionLeasePhase",
    )
    assert "string _controllerOwner" in replay_context
    assert "string _battleAuthority" in replay_context
    assert "string _simulationLineage" in replay_context
    for forbidden in (
        "EngineState",
        "InternalId",
        "ActiveTeam",
        "ActiveTroop",
        "ActiveCommander",
        "Observation",
        "OpaqueReference",
        "byte[]",
    ):
        assert forbidden not in replay_context

    replay_method = _section(
        source,
        "ReplayConsumedTerminalResult(",
        "internal void InvalidateAuthority(",
    )
    assert "DecisionLeaseReplayAuthorityContext authority" in replay_method
    assert "ComputeReplayAuthority(authority)" in replay_method
    assert "ReplayTerminalOrReject(" in replay_method
    assert "executeExactlyOnce" not in replay_method
    assert "DecisionLeasePrivateContext" not in replay_method
    assert "CompleteEngineState" not in replay_method
    assert "Actor" not in replay_method
    assert "Observation" not in replay_method


def test_state_machine_has_one_active_lease_per_battle_authority() -> None:
    source = _source()
    assert "ObservationIssued" in source
    assert "AuthoritativeActionSetBound" in source
    assert "FindActiveByBattleAuthority" in source
    issue = _section(
        source,
        "internal string IssueObservationLease(",
        "internal DecisionLeaseActionSetBindDisposition BindAuthoritativeActionSet(",
    )
    assert "var existing = FindActiveByBattleAuthority(" in issue
    assert "RetireActiveAsInvalidated(existing);" in issue
    assert issue.index("RetireActiveAsInvalidated(existing);") < issue.index(
        "_activeLeases.Add(replacement);"
    )
    assert "_activeLeases.Count >= _activeLeaseCapacity" in issue


def test_action_set_binding_is_order_exact_and_lost_ack_idempotent() -> None:
    source = _source()
    assert "internal enum DecisionLeaseActionSetBindDisposition" in source
    assert "NewlyBound" in source
    assert "AlreadyBound" in source
    bind = _section(
        source,
        "internal DecisionLeaseActionSetBindDisposition BindAuthoritativeActionSet(",
        "internal void AuthorizeBoundActionMember(",
    )
    assert "ActionSetMatches(active, actionSet)" in bind
    assert "DecisionLeaseActionSetBindDisposition.AlreadyBound" in bind
    assert "DecisionLeaseActionSetBindDisposition.NewlyBound" in bind
    assert "actionSet.TransferTo(active);" in bind
    assert "_boundMemberFingerprintCapacity" in bind
    compute_set = _section(
        source,
        "private ComputedActionSet ComputeActionSet(",
        "private byte[] ComputeOrderedMembersBinding(",
    )
    assert "exactOrderedMemberFingerprints.Count == 0" not in compute_set

    ordered = _section(
        source,
        "private byte[] ComputeOrderedMembersBinding(",
        "private byte[] ComputeTokenBinding(",
    )
    assert re.search(
        r"EncodeInt32\(\s*exactOrderedMemberFingerprints\.Count\s*\)", ordered
    )
    assert "EncodeInt32(index)" in ordered
    assert "exactOrderedMemberFingerprints[index]" in ordered
    assert "OrderedMembersBindingDomain" in ordered
    # Cleanup must wipe only registry-owned count/index frames, never caller-owned
    # member fingerprint arrays at even component positions.
    assert "Wipe(components[0]);" in ordered
    assert "for (var index = 1; index < components.Length; index += 2)" in ordered


def test_consume_installs_terminal_tombstone_before_exactly_once_callback() -> None:
    source = _source()
    consume = _section(
        source,
        "internal ISanitizedDecisionTerminalPayloadOwner ConsumeOrReplay(",
        "internal void InvalidateAuthority(",
    )
    for required in (
        "DecisionLeaseTerminalState.Executing",
        "AddTerminal(terminal);",
        "RemoveActive(active);",
        "executeExactlyOnce();",
        "DeepCloneOwned();",
        "DecisionLeaseTerminalState.Completed",
        "DecisionLeaseTerminalState.Failed",
    ):
        assert required in consume
    assert (
        consume.index("AddTerminal(terminal);")
        < consume.index("RemoveActive(active);")
        < consume.index("executeExactlyOnce();")
    )
    assert "ContainsMember(active.MemberBindings, actionBinding)" in consume
    assert "_executionInProgress = true;" in consume
    assert "_executionInProgress = false;" in consume


def test_terminal_retry_is_owner_context_action_and_request_exact() -> None:
    source = _source()
    replay = _section(
        source,
        "private ISanitizedDecisionTerminalPayloadOwner ReplayTerminalOrReject(",
        "private void RetireActiveAsInvalidated(",
    )
    assert "DecisionLeaseTerminalState.Completed" in replay
    assert "TerminalReplayAuthorityMatches(terminal, context)" in replay
    assert "terminal.ActionMemberBinding, actionBinding" in replay
    assert "terminal.RequestBinding, requestBinding" in replay
    assert "terminal.Payload.DeepCloneOwned()" in replay
    assert "executeExactlyOnce" not in replay
    authority_match = _section(
        source,
        "private static bool TerminalReplayAuthorityMatches(",
        "private static bool ActionSetMatches(",
    )
    assert "terminal.OwnerBinding" in authority_match
    assert "terminal.BattleAuthorityBinding" in authority_match
    assert "terminal.SimulationLineageBinding" in authority_match
    assert "CompleteEngineStateBinding" not in authority_match
    assert "ActorBinding" not in authority_match
    assert "ObservationBinding" not in authority_match
    terminal = _section(
        source, "private sealed class TerminalLease", "private readonly object _gate"
    )
    assert "ISanitizedDecisionTerminalPayloadOwner Payload" in terminal
    assert "byte[] ActionMemberBinding" in terminal
    assert "byte[] RequestBinding" in terminal


def test_bounds_metrics_and_cleanup_are_aggregate_and_explicit() -> None:
    source = _source()
    for exact_limit in (
        "DefaultActiveLeaseCapacity = 1024",
        "DefaultTerminalEntryCapacity = 4096",
        "DefaultMaximumMembersPerLease = 16384",
        "DefaultBoundMemberFingerprintCapacity = 65536",
    ):
        assert exact_limit in source
    assert "_terminalEntries.Count == _terminalEntryCapacity" in source
    assert "_terminalEntries.RemoveFirst();" in source
    assert "SafeDisposePayload(oldest.Payload);" in source
    assert "Wipe(_bindingKey);" in source
    assert "_entropy.Dispose();" in source
    assert "InvalidateAuthority(" in source
    assert "InvalidateAll()" in source

    metrics = _section(
        source,
        "internal sealed class DecisionLeaseRegistryMetrics",
        "internal sealed class DecisionLeasePrivateContext",
    )
    assert "string " not in metrics
    for forbidden in (
        "Owner",
        "Battle",
        "Lineage",
        "Reference",
        "InternalId",
        "Digest",
        "Fingerprint",
        "Hash",
    ):
        assert forbidden not in metrics


def test_failures_are_generic_and_never_format_private_values() -> None:
    source = _source()
    assert '"Decision lease request was rejected."' in source
    assert '$"' not in source
    assert "string.Format(" not in source
    assert "InnerException" not in source
    assert "DecisionLeaseRejectedException(" in source
    assert "throw new DecisionLeaseExecutionFailedException();" in source
    for sensitive in (
        "token +",
        "activeTeamRef +",
        "activeTroopRef +",
        "activeCommanderRef +",
        "completeEngineStateDigest +",
    ):
        assert sensitive not in source


def test_documentation_fixes_integration_and_ownership_contract() -> None:
    document = DOC_PATH.read_text(encoding="utf-8")
    assert "soc-decision-lease-registry/1" in document
    assert "connects it to controller" in document
    assert "Capability `/4` advertises the implementation" in document
    assert "intentionally absent from `EngineState`" in document
    assert "NewlyBound` or `AlreadyBound" in document
    assert "executeExactlyOnce" in document
    assert "same token, controller owner, battle" in document
    assert (
        "current complete state, actor, and public\n   observation are expected to differ"
        in document
    )
    assert "authoritative empty ordered mask is valid" in document
    assert "deliberately opaque and token-free" in document
    assert "never a successor\ndecision token" in document
    assert (
        "does not invalidate,\nreplace, or otherwise touch that later active lease"
        in document
    )
    assert "`DecisionLeaseReplayAuthorityContext` is a separate" in document
    assert "winning step may leave no active team" in document
    assert "ReplayConsumedTerminalResult" in document
    assert "accepts no execution callback" in document
    assert "Default hard limits" in document
    assert "Real-game qualification is still required" in document
    assert "Decision lease execution failed." in document
    assert "InvalidateBattleAuthority" in document
    assert "InvalidateActiveBattleAuthority" in document
    assert "AgentObservation" in document
    assert "LegalActionSet" in document


@pytest.mark.skipif(shutil.which("dotnet") is None, reason="dotnet SDK unavailable")
def test_executable_csharp_contract_harness() -> None:
    completed = subprocess.run(
        [
            "dotnet",
            "run",
            "--project",
            str(RUNTIME_PROJECT),
            "--configuration",
            "Release",
        ],
        cwd=ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stdout
    assert "runtime contract passed" in completed.stdout


@pytest.mark.skipif(shutil.which("dotnet") is None, reason="dotnet SDK unavailable")
def test_foundation_compiles_for_bridge_netstandard_target() -> None:
    completed = subprocess.run(
        [
            "dotnet",
            "build",
            str(NETSTANDARD_PROJECT),
            "--configuration",
            "Release",
        ],
        cwd=ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stdout
    assert "0 Warning(s)" in completed.stdout
    assert "0 Error(s)" in completed.stdout
