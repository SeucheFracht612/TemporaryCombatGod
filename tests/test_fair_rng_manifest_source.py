from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "bridge/SocRlBridge/Game/FairStochasticRngManifest.cs"
DOC = ROOT / "docs/RNG_CALLSITE_MANIFEST.md"


def _source() -> str:
    return MANIFEST.read_text(encoding="utf-8")


def test_rng_manifest_is_controller_internal_and_cannot_self_qualify() -> None:
    source = _source()

    assert "internal static class FairStochasticRngManifest" in source
    assert 'Schema = "soc-fair-stochastic-rng-callsite-manifest/1"' in source
    assert 'ScannerVersion = "combatgod-il-rng-scanner/2"' in source
    assert "internal bool QualificationReady => false;" in source
    assert 'writer.Field("qualification_ready", "false")' in source
    assert "AgentObservation" not in source
    assert "competitive_search_ready" not in source
    assert "stochastic_branch_sampling" not in source


def test_loaded_runtime_scan_is_build_bound_and_detects_assembly_load_races() -> None:
    source = _source()

    assert "AppDomain.CurrentDomain.GetAssemblies()" in source
    assert '"Assembly-CSharp"' in source
    assert '"Lavapotion.SongsOfConquest.GameLogicLayer.Runtime"' in source
    assert 'name.StartsWith("Lavapotion."' in source
    assert "assembly_set_changed_during_scan" in source
    assert "required_runtime_assembly_missing" in source
    for identity_field in (
        "AssemblyName",
        "AssemblyVersion",
        "CultureName",
        "PublicKeyTokenHex",
        "ModuleName",
        "ModuleVersionId",
    ):
        assert identity_field in source
    assert "module.ModuleVersionId" in source


def test_il_parser_resolves_all_metadata_operands_and_fails_closed() -> None:
    source = _source()

    for operand in (
        "OperandType.InlineMethod",
        "OperandType.InlineField",
        "OperandType.InlineType",
        "OperandType.InlineTok",
        "OperandType.InlineString",
        "OperandType.InlineSig",
        "OperandType.InlineSwitch",
        "OperandType.InlineBrTarget",
        "OperandType.ShortInlineBrTarget",
    ):
        assert operand in source
    for resolver in (
        "Module.ResolveMethod(",
        "Module.ResolveField(",
        "Module.ResolveType(",
        "Module.ResolveMember(",
        "module.ResolveString(",
        "module.ResolveSignature(",
    ):
        assert resolver in source
    for failure in (
        "unknown_or_truncated_opcode",
        "invalid_or_unresolved_il_operand",
        "invalid_branch_target",
        "indirect_call_target_unresolved",
        "managed_method_body_missing",
        "assembly_types_partially_unavailable",
    ):
        assert failure in source
    assert "opCode == OpCodes.Calli" in source
    assert "RecordManagedMethodReference(" in source
    assert "FairStochasticManagedCallEdge" in source
    assert 'writer.Field("managed_call_count"' in source
    assert '"managed_call_graph_sha256"' in source
    assert "DerivedSystemRandomTypes" in source
    assert '"derived_system_random_type_count"' in source


def test_rng_calls_include_direct_indirect_and_named_helper_candidates() -> None:
    source = _source()

    for opcode in (
        "OpCodes.Call",
        "OpCodes.Callvirt",
        "OpCodes.Newobj",
        "OpCodes.Jmp",
        "OpCodes.Ldftn",
        "OpCodes.Ldvirtftn",
        "OpCodes.Ldtoken",
    ):
        assert opcode in source
    for runtime_type in (
        '"UnityEngine.Random"',
        '"System.Random"',
        '"Unity.Mathematics.Random"',
    ):
        assert runtime_type in source
    for helper in (
        '"Random"',
        '"GetRandom"',
        '"TakeRandom"',
        '"GetRandomValue"',
        '"InitState"',
        '"Range"',
        '"value"',
        '"get_value"',
    ):
        assert helper in source
    assert "FairStochasticRngHazard" in source
    assert "Function pointers and method tokens are retained" in source
    assert '"function_pointer"' in source
    assert '"method_token"' in source


def test_unresolved_indirect_calls_are_scoped_hazards_not_global_failures() -> None:
    source = _source()
    calli = source[source.index("case OperandType.InlineSig") :]
    calli = calli[: calli.index("case OperandType.InlineMethod")]

    assert "opCode == OpCodes.Calli" in calli
    assert "hazards.Add(new FairStochasticRngHazard(" in calli
    assert "issues.Add(" not in calli
    assert 'writer.Field("hazard_count"' in source


def test_deterministic_enumerable_range_is_not_an_rng_name_false_positive() -> None:
    source = _source()
    classify_start = source.index("private static string ClassifyRngTarget")
    classify_end = source.index("private static bool IsSystemRandomType", classify_start)
    classify = source[classify_start:classify_end]

    assert 'fullTypeName, "System.Linq.Enumerable"' in classify
    assert 'string.Equals(memberName, "Range"' in classify
    assert classify.index("System.Linq.Enumerable") < classify.index(
        "SuspiciousRandomMemberNames.Contains(memberName)"
    )
    assert "return null;" in classify


def test_manifest_digest_is_sorted_length_framed_and_path_free() -> None:
    source = _source()

    assert ".OrderBy(item => item.CanonicalKey, StringComparer.Ordinal)" in source
    assert "private static string IdentityKey(params string[] values)" in source
    assert "Encoding.UTF8.GetByteCount(value)" in source
    assert "SHA256.Create()" in source
    assert 'octet.ToString("x2", CultureInfo.InvariantCulture)' in source
    assert "assembly.Location" not in source
    assert "exception.Message" not in source
    assert "ex.Message" not in source


def test_runtime_callsite_ids_are_compact_derivatives_of_canonical_identity() -> None:
    source = _source()

    assert 'internal string CallsiteId => "rngcs:" +' in source
    assert "FairStochasticRngManifestResult.ComputeSha256(CanonicalKey)" in source
    assert "CallerMethod" in source
    assert "CalleeMethod" in source


def test_seed_and_sentinel_claims_remain_structurally_conservative() -> None:
    source = _source()

    assert '"exact_runtime_api_signature"' in source
    assert "IntegralShape(parameters[0].ParameterType" in source
    assert "new FairStochasticRngCallsite(" in source
    # The IL scanner never manufactures sentinel evidence; the final constructor
    # argument is null and qualification is permanently external.
    assert "ProvenSeedParameter(target),\n                null));" in source
    assert "internal bool QualificationReady => false;" in source

    document = DOC.read_text(encoding="utf-8")
    assert "Sentinel metadata therefore remains absent" in document
    assert "Reflection-generated" in document
    assert "native" in document
    assert "does not change bridge capabilities" in document
