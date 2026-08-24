"""Compile-only checks for the qualification-only capability boundary."""

from collections.abc import Mapping, Sequence
from typing import Any

from soc_rl.stochastic import (
    FairStochasticProbeResult,
    FairStochasticRuntimePreflight,
    StochasticSamplingMode,
)
from soc_rl.stochastic_frame_qualification import (
    FairStochasticFrameQualificationAbortResult,
    FairStochasticFrameQualificationBeginResult,
    FairStochasticFrameQualificationCheckResult,
    FairStochasticFrameQualificationFinalizeResult,
    FairStochasticFrameQualificationLeaseCredentials,
    FrameQualificationPhase,
)
from soc_rl.stochastic_qualification_runner import (
    FairStochasticQualificationPlan,
    FairStochasticQualificationRunReport,
    FairStochasticQualificationRunner,
    QualificationOnlyFairStochasticBackend,
)


class QualificationBackend:
    def qualification_runtime_preflight(self) -> FairStochasticRuntimePreflight:
        raise NotImplementedError

    def qualification_probe(
        self,
        actions: Sequence[Mapping[str, Any]],
        *,
        controller_seed: bytearray,
        samples_per_action: int,
    ) -> FairStochasticProbeResult:
        raise NotImplementedError

    def qualification_run(
        self,
        *,
        qualification_run_id: str,
        fixture_id: str,
        latent_visibility_inventory_sha256: str,
        preflight: FairStochasticRuntimePreflight,
        actions: Sequence[Mapping[str, Any]],
        controller_seed: bytearray,
        plan: FairStochasticQualificationPlan,
    ) -> Mapping[str, Any]:
        raise NotImplementedError

    def qualification_frame_begin(
        self,
        *,
        qualification_run_id: str,
        preflight: FairStochasticRuntimePreflight,
        actions: Sequence[Mapping[str, Any]],
        sampling_mode: StochasticSamplingMode,
        phase: FrameQualificationPhase,
        controller_seed: bytearray | None,
        required_check_count: int,
        credentials: FairStochasticFrameQualificationLeaseCredentials,
    ) -> FairStochasticFrameQualificationBeginResult:
        raise NotImplementedError

    def qualification_frame_check(
        self,
        *,
        credentials: FairStochasticFrameQualificationLeaseCredentials,
        phase: FrameQualificationPhase,
        expected_check_index: int,
        required_check_count: int,
        previous_frame_count: int,
    ) -> FairStochasticFrameQualificationCheckResult:
        raise NotImplementedError

    def qualification_frame_finalize(
        self,
        *,
        credentials: FairStochasticFrameQualificationLeaseCredentials,
        phase: FrameQualificationPhase,
        required_check_count: int,
    ) -> FairStochasticFrameQualificationFinalizeResult:
        raise NotImplementedError

    def qualification_frame_abort(
        self,
        *,
        credentials: FairStochasticFrameQualificationLeaseCredentials,
        phase: FrameQualificationPhase,
    ) -> FairStochasticFrameQualificationAbortResult:
        raise NotImplementedError


backend: QualificationOnlyFairStochasticBackend = QualificationBackend()
runner = FairStochasticQualificationRunner(backend)


def run_external_check(
    actions: Sequence[Mapping[str, Any]],
    exact_report: Mapping[str, Any],
    exact_runtime_binding: Mapping[str, Any],
) -> FairStochasticQualificationRunReport:
    return runner.run(
        actions,
        fixture_id="typing-fixture",
        latent_visibility_inventory_sha256="0" * 64,
        exact_simulation_report=exact_report,
        exact_simulation_runtime_binding=exact_runtime_binding,
    )
