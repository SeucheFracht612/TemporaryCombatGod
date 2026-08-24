"""Runtime-backed benchmark match ownership.

The benchmark manifest deliberately separates engine-only fixture metadata from
policy initialization.  This module supplies the production match-factory side of
that boundary: it creates one server-only fixture simulation, converts the already
validated engine receipt into benchmark provenance, and transfers exactly one
cleanup obligation to :class:`BenchmarkMatchSession`.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from .battle_role import BattleRoleBijection
from .benchmarks import (
    BenchmarkExecutionReceipt,
    BenchmarkMatchRequest,
    BenchmarkMatchSession,
)
from .client import BridgeClient
from .env import IsolatedSimulationEnv
from .evaluation import ComponentMetadata

FIXTURE_BENCHMARK_MATCH_FACTORY_NAME = "soc-rl-fixture-match-factory"
FIXTURE_BENCHMARK_MATCH_FACTORY_VERSION = "1"


class FixtureMatchOpenCleanupError(RuntimeError):
    """A failed fixture-open rollback whose simulation remains reachable.

    Construction failures happen before a :class:`BenchmarkMatchSession` exists,
    so the regular benchmark cleanup error cannot own this resource.  Retaining the
    environment here preserves an explicit retry path instead of orphaning the
    claimed server battle.
    """

    def __init__(
        self,
        environment: IsolatedSimulationEnv,
        cause: BaseException,
    ) -> None:
        if not isinstance(environment, IsolatedSimulationEnv):
            raise TypeError("cleanup error requires an isolated simulation")
        if not isinstance(cause, BaseException):
            raise TypeError("cleanup error cause must be an exception")
        self.environment = environment
        self.cleanup_cause = cause
        super().__init__("fixture benchmark open rollback failed; retry is available")

    def retry_cleanup(self) -> None:
        """Retry the exact still-owned simulation cleanup."""

        _destroy_owned_fixture(self.environment)


class FixtureBenchmarkMatchFactory:
    """Create benchmark matches through ``battle.fixture.create``.

    The bridge client and resulting low-level environment are controller resources.
    They are never passed to a policy factory or decision callback.  The caller owns
    the client connection; closing a match destroys only its isolated simulation.
    """

    component = ComponentMetadata(
        FIXTURE_BENCHMARK_MATCH_FACTORY_NAME,
        FIXTURE_BENCHMARK_MATCH_FACTORY_VERSION,
    )

    def __init__(self, client: BridgeClient) -> None:
        if not callable(getattr(client, "call", None)):
            raise TypeError("client.call must be callable")
        self._client = client

    def open_match(self, request: BenchmarkMatchRequest) -> BenchmarkMatchSession:
        if not isinstance(request, BenchmarkMatchRequest):
            raise TypeError("request must be a BenchmarkMatchRequest")

        environment = IsolatedSimulationEnv.create_fixture(
            self._client,
            deepcopy(dict(request.fixture_descriptor)),
        )
        try:
            observation = environment.observe()
            battle = observation["battle"]
            role_bindings = BattleRoleBijection(
                attacker_team_ref=battle["attacking_team_ref"],
                defender_team_ref=battle["defending_team_ref"],
            )
            receipt = _benchmark_receipt(
                request,
                environment.creation_info,
                role_bindings=role_bindings,
            )
            session = BenchmarkMatchSession(
                environment=environment,
                role_bindings=role_bindings,
                receipt=receipt,
                close_callback=lambda: _destroy_owned_fixture(environment),
            )
        except BaseException as primary:
            try:
                _destroy_owned_fixture(environment)
            except BaseException as cleanup_cause:  # noqa: BLE001 - retain ownership
                cleanup = FixtureMatchOpenCleanupError(
                    environment,
                    cleanup_cause,
                )
                raise BaseExceptionGroup(
                    "fixture benchmark open and rollback both failed",
                    [primary, cleanup],
                ) from None
            raise
        return session


def _benchmark_receipt(
    request: BenchmarkMatchRequest,
    creation_info: dict[str, Any],
    *,
    role_bindings: BattleRoleBijection,
) -> BenchmarkExecutionReceipt:
    """Convert one validated fixture receipt without widening policy data."""

    raw = deepcopy(dict(creation_info))
    runtime = dict(raw["runtime"])
    backend = dict(raw["backend"])
    rng = dict(raw["rng"])
    setup = dict(raw["setup_applied"])
    teams = list(raw["teams"])
    by_side = {team["side"]: team for team in teams}
    if set(by_side) != {"attacker", "defender"} or len(teams) != 2:
        raise ValueError("fixture receipt must contain exactly attacker and defender")

    descriptor = request.fixture_descriptor
    if raw["fixture_id"] != descriptor["fixture_id"]:
        raise ValueError("fixture receipt fixture_id disagrees with match request")
    if raw["fixture_descriptor_sha256"] != request.fixture_descriptor_sha256:
        raise ValueError("fixture receipt digest disagrees with match request")
    if rng["battle_rng_seed"] != request.battle_rng_seed:
        raise ValueError("fixture receipt battle RNG seed disagrees with match request")
    if rng["unity_rng_seed"] != request.unity_rng_seed:
        raise ValueError("fixture receipt Unity RNG seed disagrees with match request")

    return BenchmarkExecutionReceipt(
        suite_id=request.suite_id,
        match_id=request.match_id,
        fixture_id=raw["fixture_id"],
        fixture_descriptor_sha256=raw["fixture_descriptor_sha256"],
        battle_rng_seed=rng["battle_rng_seed"],
        unity_rng_seed=rng["unity_rng_seed"],
        rng_semantics=rng["semantics"],
        runtime={
            "game_version": runtime["game_version"],
            "unity_version": runtime["unity_version"],
            "runtime_platform": runtime["runtime_platform"],
            "content_profile": runtime["content_profile"],
        },
        execution_backend=raw["execution_backend"],
        backend_component=ComponentMetadata(
            backend["bridge_name"],
            backend["bridge_version"],
        ),
        server_only=raw["server_only"],
        renderer_created=raw["renderer_created"],
        role_bindings=role_bindings,
        setup_applied=setup,
    )


def _destroy_owned_fixture(environment: IsolatedSimulationEnv) -> None:
    if environment.destroy() is not True:
        raise RuntimeError(
            "owned fixture simulation disappeared before clean destroy proof"
        )


__all__ = [
    "FIXTURE_BENCHMARK_MATCH_FACTORY_NAME",
    "FIXTURE_BENCHMARK_MATCH_FACTORY_VERSION",
    "FixtureBenchmarkMatchFactory",
    "FixtureMatchOpenCleanupError",
]
