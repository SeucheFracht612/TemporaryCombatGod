from __future__ import annotations

import argparse
import hashlib
import json
import random
import socketserver
import threading
from copy import deepcopy
from typing import Any

from .actions import ACTION_SCHEMA
from .observation import OBSERVATION_SCHEMA
from .protocol import DEFAULT_HOST, DEFAULT_PORT, PROTOCOL_VERSION


class FakeBattle:
    """Tiny deterministic simulator used only to exercise platform plumbing."""

    def __init__(self) -> None:
        self.snapshots: dict[str, dict[str, Any]] = {}
        self.reset(0)

    def reset(self, seed: int | None) -> dict[str, Any]:
        self.seed = int(seed or 0)
        self.rng = random.Random(self.seed)
        self.turn = 0
        self.a_hp = 5
        self.b_hp = 5
        return self.observe()

    @property
    def active_player(self) -> str:
        return "A" if self.turn % 2 == 0 else "B"

    @property
    def active_team(self) -> int:
        return 0 if self.active_player == "A" else 1

    @property
    def active_troop(self) -> int:
        return 0 if self.active_player == "A" else 1

    def observe_raw(self) -> dict[str, Any]:
        return {
            "schema": "fake-battle-raw/1",
            "seed": self.seed,
            "turn": self.turn,
            "active_player": self.active_player,
            "stacks": [
                {"id": "A0", "owner": "A", "hp": self.a_hp},
                {"id": "B0", "owner": "B", "hp": self.b_hp},
            ],
            "state_hash": self.state_hash(),
        }

    def observe(self) -> dict[str, Any]:
        terminal = self.terminal()
        a_alive = self.a_hp > 0
        b_alive = self.b_hp > 0
        if a_alive and b_alive:
            a_outcome = b_outcome = "draw" if terminal else "inconclusive"
            winner_team_id = loser_team_id = None
        elif a_alive:
            a_outcome, b_outcome = "victory", "defeat"
            winner_team_id, loser_team_id = 0, 1
        elif b_alive:
            a_outcome, b_outcome = "defeat", "victory"
            winner_team_id, loser_team_id = 1, 0
        else:
            a_outcome = b_outcome = "draw"
            winner_team_id = loser_team_id = None
        active_troop = None if terminal else self.active_troop
        active_team = None if terminal else self.active_team
        state_hash = self.state_hash()
        return {
            "schema": OBSERVATION_SCHEMA,
            "control": {
                "battle_identifier": "fake-battle",
                "state_hash": state_hash,
            },
            "battle": {
                "active": not terminal,
                "finalized": terminal,
                "quick_battle": True,
                "attacking_team_id": 0,
                "defending_team_id": 1,
            },
            "board": {
                "width": 3,
                "height": 1,
                "map_type": "Battle",
                "cells": [
                    {
                        "position": {"x": 0, "y": 0},
                        "elevation": 0,
                        "walkable_static": True,
                        "terrain": {
                            "theme_id": 0,
                            "type_id": 3,
                            "custom_type_id": 0,
                            "decoration_id": 0,
                            "effect_id": 0,
                            "water_id": 0,
                            "standalone_decoration_id": 0,
                            "road_id": 0,
                            "bridge_id": 0,
                        },
                        "occupant_troop_id": 0 if a_alive else None,
                        "map_entity_ids": [],
                        "blocking_map_entity_ids": [],
                        "interaction_map_entity_ids": [],
                    },
                    {
                        "position": {"x": 1, "y": 0},
                        "elevation": 0,
                        "walkable_static": True,
                        "terrain": {
                            "theme_id": 0,
                            "type_id": 3,
                            "custom_type_id": 0,
                            "decoration_id": 0,
                            "effect_id": 0,
                            "water_id": 0,
                            "standalone_decoration_id": 0,
                            "road_id": 0,
                            "bridge_id": 0,
                        },
                        "occupant_troop_id": None,
                        "map_entity_ids": [100],
                        "blocking_map_entity_ids": [100],
                        "interaction_map_entity_ids": [],
                    },
                    {
                        "position": {"x": 2, "y": 0},
                        "elevation": 0,
                        "walkable_static": True,
                        "terrain": {
                            "theme_id": 0,
                            "type_id": 3,
                            "custom_type_id": 0,
                            "decoration_id": 0,
                            "effect_id": 0,
                            "water_id": 0,
                            "standalone_decoration_id": 0,
                            "road_id": 0,
                            "bridge_id": 0,
                        },
                        "occupant_troop_id": 1 if b_alive else None,
                        "map_entity_ids": [],
                        "blocking_map_entity_ids": [],
                        "interaction_map_entity_ids": [],
                    },
                ],
            },
            "turn": {
                "round": self.turn // 2,
                "turn_index": self.turn,
                "active_troop_id": active_troop,
                "active_team_id": active_team,
            },
            "teams": [
                {"id": 0, "role": "attacker", "name": "A", "faction_index": 0, "alive": a_alive},
                {"id": 1, "role": "defender", "name": "B", "faction_index": 1, "alive": b_alive},
            ],
            "troops": [
                {
                    "id": 0,
                    "team_id": 0,
                    "reference": "fake_a",
                    "position": {"x": 0, "y": 0},
                    "alive": a_alive,
                    "stack_size": 1 if a_alive else 0,
                    "health": {"current_unit": max(self.a_hp, 0), "stack_total": max(self.a_hp, 0), "max_per_unit": 5},
                    "action_economy": {
                        "moves_left": 0,
                        "moves_taken": 0,
                        "attacks_left": 1 if active_troop == 0 else 0,
                        "attacks_made": 0,
                        "retaliations_left": 1,
                        "retaliations_made": 0,
                    },
                    "stats": {"initiative": 10, "movement": 0, "defense": 0, "melee_offense": 1, "ranged_offense": 0},
                    "statuses": [],
                    "restrictions": [],
                },
                {
                    "id": 1,
                    "team_id": 1,
                    "reference": "fake_b",
                    "position": {"x": 2, "y": 0},
                    "alive": b_alive,
                    "stack_size": 1 if b_alive else 0,
                    "health": {"current_unit": max(self.b_hp, 0), "stack_total": max(self.b_hp, 0), "max_per_unit": 5},
                    "action_economy": {
                        "moves_left": 0,
                        "moves_taken": 0,
                        "attacks_left": 1 if active_troop == 1 else 0,
                        "attacks_made": 0,
                        "retaliations_left": 1,
                        "retaliations_made": 0,
                    },
                    "stats": {"initiative": 9, "movement": 0, "defense": 0, "melee_offense": 1, "ranged_offense": 0},
                    "statuses": [],
                    "restrictions": [],
                },
            ],
            "commanders": [],
            "initiative": [] if terminal else [
                {
                    "index": 0,
                    "troop_id": active_troop,
                    "round": self.turn // 2,
                    "has_waited": False,
                    "starting_position": {"x": 0 if active_troop == 0 else 2, "y": 0},
                }
            ],
            "map_entities": [
                {
                    "id": 100,
                    "blueprint_id": 7,
                    "name_key": "BattleMapEntities/FakeBarrier/Name",
                    "category": "obstacle",
                    "position": {"x": 1, "y": 0},
                    "enabled": True,
                    "visible": True,
                    "owner_team_id": None,
                    "blocking": {
                        "mode": "all",
                        "points": [{"x": 1, "y": 0}],
                    },
                    "interaction_points": [],
                    "health": {"current": 3, "max": 3, "lost": 0},
                }
            ],
            "result": {
                "terminal": terminal,
                "finalized": terminal,
                "winner_team_id": winner_team_id,
                "loser_team_id": loser_team_id,
                "draw": terminal and a_outcome == "draw",
                "outcomes": [
                    {
                        "team_id": 0,
                        "role": "attacker",
                        "outcome": a_outcome,
                        "alive_stacks": 1 if a_alive else 0,
                        "units_remaining": 1 if a_alive else 0,
                    },
                    {
                        "team_id": 1,
                        "role": "defender",
                        "outcome": b_outcome,
                        "alive_stacks": 1 if b_alive else 0,
                        "units_remaining": 1 if b_alive else 0,
                    },
                ],
                "casualties": {
                    "complete": True,
                    "teams": [
                        {
                            "team_id": 0,
                            "complete": True,
                            "tracked_stacks": 1,
                            "units_before_fight": 1,
                            "units_remaining_tracked": 1 if a_alive else 0,
                            "units_lost": 0 if a_alive else 1,
                        },
                        {
                            "team_id": 1,
                            "complete": True,
                            "tracked_stacks": 1,
                            "units_before_fight": 1,
                            "units_remaining_tracked": 1 if b_alive else 0,
                            "units_lost": 0 if b_alive else 1,
                        },
                    ],
                },
            },
            "completeness": {
                "terrain": "layers_and_static_walkability",
                "map_entities": "visible_geometry_identity_health",
                "troops": "core",
                "commanders": "identity_and_essence",
                "battle_result": "outcome_and_casualties",
                "missing": ["spells", "troop_abilities"],
            },
        }

    def status(self) -> dict[str, Any]:
        terminal = self.terminal()
        return {
            "schema": "soc-battle-status/0.4",
            "battle_identifier": "fake-battle",
            "state_hash": self.state_hash(),
            "is_active": not terminal,
            "is_finalized": terminal,
            "round": self.turn // 2,
            "turn": self.turn,
            "actor": None
            if terminal
            else {"troop_id": self.active_troop, "team_id": self.active_team},
            "board": {"width": 1, "height": 1},
        }

    def terminal(self) -> bool:
        return self.a_hp <= 0 or self.b_hp <= 0 or self.turn >= 20

    def legal_actions(self) -> list[dict[str, Any]]:
        if self.terminal():
            return []
        enemy_x = 2 if self.active_team == 0 else 0
        return [
            {"type": "attack", "troop_id": self.active_troop, "team_id": self.active_team, "target": {"x": enemy_x, "y": 0}},
            {
                "type": "use_troop_ability",
                "troop_id": self.active_troop,
                "team_id": self.active_team,
                "ability_id": 12,
                "ability": "FakeFocusedStrike",
                "target": {"x": enemy_x, "y": 0},
            },
            {"type": "end_turn", "troop_id": self.active_troop, "team_id": self.active_team},
        ]

    def spell_choice(self) -> dict[str, Any]:
        return {
            "type": "cast_spell_choice",
            "team_id": self.active_team,
            "spell_id": 99,
            "spell": "FakeTwoTargetSpell",
            "targeting": {
                "mode": "factorized",
                "target_count": 2,
                "target_type": "Tiles",
                "effect_type": "Summon",
                "options_rpc": "battle.spell_target_options",
                "initial_option_count": 3,
            },
        }

    def action_set(self) -> dict[str, Any]:
        status = self.status()
        actions = self.legal_actions()
        spells = [] if self.terminal() else [self.spell_choice()]
        return {
            "schema": ACTION_SCHEMA,
            "battle_identifier": "fake-battle",
            "state_hash": status["state_hash"],
            "actor": status["actor"],
            "complete": True,
            "incomplete_reasons": [],
            "concrete_count": len(actions),
            "spell_action_count": len(spells),
            "count": len(actions) + len(spells),
            "actions": actions,
            "spell_actions": spells,
        }

    def step(self, action: dict[str, Any], expected: dict[str, Any] | None = None) -> dict[str, Any]:
        if self.terminal():
            raise ValueError("battle already terminal")

        expected = expected or {}
        current_hash = self.state_hash()
        stale_reason = None
        if expected.get("state_hash") not in (None, current_hash):
            stale_reason = "state_hash_changed"
        elif expected.get("troop_id") not in (None, self.active_troop):
            stale_reason = "current_troop_changed"
        elif expected.get("team_id") not in (None, self.active_team):
            stale_reason = "current_team_changed"

        if stale_reason is not None:
            observation = self.observe()
            state_hash = observation["control"]["state_hash"]
            return {
                "observation": observation,
                "reward": 0.0,
                "terminated": self.terminal(),
                "truncated": False,
                "info": {
                    "fake": True,
                    "accepted": False,
                    "stale_action": True,
                    "stale_reason": stale_reason,
                    "state_hash": state_hash,
                    "observation_materialization_passes": 1,
                    "observation_state_changed_during_materialization": False,
                    "observation_materialization_state_hashes": [state_hash, state_hash],
                },
            }

        legal = self.legal_actions()
        is_spell = (
            action.get("type") == "cast_spell"
            and action.get("team_id") == self.active_team
            and action.get("spell_id") == 99
            and len(action.get("targets", [])) == 2
            and len({(int(p["x"]), int(p["y"])) for p in action.get("targets", [])}) == 2
        )
        if action not in legal and not is_spell:
            raise ValueError(f"illegal action: {action!r}")

        active_a = self.turn % 2 == 0
        damage = 0
        if action["type"] == "attack":
            damage = 1 + self.rng.randrange(2)
        elif action["type"] == "use_troop_ability":
            damage = 1
        elif action["type"] == "cast_spell":
            damage = 2
        if damage:
            if active_a:
                self.b_hp -= damage
            else:
                self.a_hp -= damage

        self.turn += 1
        terminated = self.terminal()
        reward = 0.0
        if terminated:
            if self.a_hp > self.b_hp:
                reward = 1.0
            elif self.b_hp > self.a_hp:
                reward = -1.0
        observation = self.observe()
        state_hash_after = observation["control"]["state_hash"]
        return {
            "observation": observation,
            "reward": reward,
            "terminated": terminated,
            "truncated": self.turn >= 20 and self.a_hp > 0 and self.b_hp > 0,
            "info": {
                "fake": True,
                "accepted": True,
                "stale_action": False,
                "state_hash_after": state_hash_after,
                "observation_materialization_passes": 1,
                "observation_state_changed_during_materialization": False,
                "observation_materialization_state_hashes": [
                    state_hash_after,
                    state_hash_after,
                ],
            },
        }

    def _state(self) -> dict[str, Any]:
        return {
            "seed": self.seed,
            "turn": self.turn,
            "a_hp": self.a_hp,
            "b_hp": self.b_hp,
            "rng_state": repr(self.rng.getstate()),
        }

    def state_hash(self) -> str:
        raw = json.dumps(self._state(), sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(raw).hexdigest()

    def save(self) -> tuple[str, str]:
        state_hash = self.state_hash()
        snapshot_id = f"fake-{state_hash[:16]}"
        self.snapshots[snapshot_id] = {
            "seed": self.seed,
            "turn": self.turn,
            "a_hp": self.a_hp,
            "b_hp": self.b_hp,
            "rng_state": self.rng.getstate(),
        }
        return snapshot_id, state_hash

    def load(self, snapshot_id: str) -> dict[str, Any]:
        state = deepcopy(self.snapshots[snapshot_id])
        self._restore_state(state)
        return self.observe()

    def _restore_state(self, state: dict[str, Any]) -> None:
        self.seed = state["seed"]
        self.turn = state["turn"]
        self.a_hp = state["a_hp"]
        self.b_hp = state["b_hp"]
        self.rng = random.Random()
        self.rng.setstate(state["rng_state"])

    def branch_step(
        self,
        snapshot_id: str,
        action: dict[str, Any],
        expected: dict[str, Any] | None = None,
        include_debug_state: bool = False,
    ) -> dict[str, Any]:
        live = {
            "seed": self.seed,
            "turn": self.turn,
            "a_hp": self.a_hp,
            "b_hp": self.b_hp,
            "rng_state": self.rng.getstate(),
        }
        debug_state = None
        try:
            self._restore_state(deepcopy(self.snapshots[snapshot_id]))
            result = deepcopy(self.step(action, expected))
            if include_debug_state:
                debug_state = {
                    "seed": self.seed,
                    "turn": self.turn,
                    "a_hp": self.a_hp,
                    "b_hp": self.b_hp,
                }
        finally:
            self._restore_state(live)
        return {
            "step": result,
            "base_restored": True,
            "rng_state_restored": True,
            "presentation_suppressed": True,
            "debug_state": debug_state,
            "debug_runtime": {"fake": True} if include_debug_state else None,
        }


class FakeBridgeState:
    def __init__(self) -> None:
        self.battle = FakeBattle()
        self.simulations: dict[str, FakeBattle] = {}
        self.lock = threading.RLock()

    def call(self, method: str, params: dict[str, Any]) -> Any:
        with self.lock:
            if method == "battle.sim.create":
                simulation_id = str(params.get("simulation_id") or f"fake-sim-{len(self.simulations)+1}")
                if simulation_id in self.simulations:
                    raise ValueError(f"simulation already exists: {simulation_id}")
                clone = FakeBattle()
                clone._restore_state({
                    "seed": self.battle.seed,
                    "turn": self.battle.turn,
                    "a_hp": self.battle.a_hp,
                    "b_hp": self.battle.b_hp,
                    "rng_state": self.battle.rng.getstate(),
                })
                self.simulations[simulation_id] = clone
                return {
                    "schema": "soc-isolated-sim-create/0.4.4",
                    "created": True,
                    "simulation_id": simulation_id,
                    "simulation_battle_identifier": simulation_id,
                    "source_battle_identifier": "fake-battle",
                    "source_state_hash": self.battle.state_hash(),
                    "simulation_state_hash": clone.state_hash(),
                    "source_unchanged": True,
                    "server_only": True,
                    "renderer_attached": False,
                    "context_frozen": True,
                    "simulation_backend": "fake-isolated",
                }
            if method == "battle.sim.destroy":
                simulation_id = str(params["simulation_id"])
                destroyed = self.simulations.pop(simulation_id, None) is not None
                return {
                    "schema": "soc-isolated-sim-destroy/0.4.4",
                    "simulation_id": simulation_id,
                    "destroyed": destroyed,
                    "source_unchanged": True,
                }
            if method == "battle.sim.list":
                return {
                    "schema": "soc-isolated-sim-list/0.4.4",
                    "count": len(self.simulations),
                    "simulations": [
                        {
                            "simulation_id": simulation_id,
                            "source_battle_identifier": "fake-battle",
                            "source_state_hash": battle.state_hash(),
                            "state_hash": battle.state_hash(),
                            "active": not battle.terminal(),
                            "finalized": battle.terminal(),
                        }
                        for simulation_id, battle in sorted(self.simulations.items())
                    ],
                }
            if method == "battle.sim.metrics":
                simulation_snapshot_count = sum(len(sim.snapshots) for sim in self.simulations.values())
                live_snapshot_count = len(self.battle.snapshots)
                return {
                    "schema": "soc-sim-metrics/0.4.5",
                    "simulation_count": len(self.simulations),
                    "frozen_simulation_count": len(self.simulations),
                    "snapshot_count": simulation_snapshot_count + live_snapshot_count,
                    "simulation_snapshot_count": simulation_snapshot_count,
                    "live_snapshot_count": live_snapshot_count,
                    "active_battle_count": 1 + len(self.simulations),
                    "managed_heap_bytes": 10_000_000,
                    "working_set_bytes": 100_000_000,
                    "private_memory_bytes": 90_000_000,
                    "gc_collections": {"gen0": 0, "gen1": 0, "gen2": 0},
                    "timestamp_utc": "fake",
                }
            if method == "battle.sim.drift_diagnostics":
                simulation_id = str(params["simulation_id"])
                simulation = self.simulations[simulation_id]
                raw_state = simulation.observe_raw()
                return {
                    "schema": "soc-sim-drift-diagnostics/0.4.5.8",
                    "simulation_id": simulation_id,
                    "immediate_state_hash": simulation.state_hash(),
                    "current_state_hash": simulation.state_hash(),
                    "drifted": False,
                    "immediate_state": raw_state,
                    "current_state": raw_state,
                    "runtime": {
                        "context_type": "fake",
                        "context_detached_from_parent": True,
                        "context_removed_from_tickable_manager": True,
                        "context_removed_from_late_tickable_manager": True,
                        "local_tickables": [],
                        "local_late_tickables": [],
                        "server_response_subscribers": [],
                        "bacteria_change_set_dirty": False,
                        "bacteria_modifier_sets": 0,
                        "suppressed_client_dispatch_messages": 0,
                        "last_suppressed_client_dispatch_messages": 0,
                    },
                    "last_step_utc": None,
                }
            if method.startswith("battle.sim."):
                simulation_id = str(params["simulation_id"])
                simulation = self.simulations[simulation_id]
                suffix = method[len("battle.sim."):]
                nested_method = "battle." + suffix
                nested_params = dict(params)
                nested_params.pop("simulation_id", None)
                previous = self.battle
                self.battle = simulation
                try:
                    return self.call(nested_method, nested_params)
                finally:
                    self.battle = previous

            if method == "ping":
                return {"bridge": "fake", "bridge_version": "0.5.1.1", "protocol": PROTOCOL_VERSION}
            if method == "capabilities":
                return {
                    "game_bound": False,
                    "fake_battle": True,
                    "battle_reset": True,
                    "battle_observe": True,
                    "battle_observe_raw": True,
                    "battle_status": True,
                    "battle_action_set": True,
                    "battle_spell_target_options": True,
                    "battle_resolve_spell_choice": True,
                    "battle_legal_actions": True,
                    "battle_step": True,
                    "battle_state_restore": True,
                    "battle_state_release": True,
                    "deterministic_replay": True,
                    "rng_state_restore": True,
                    "atomic_branch_step": True,
                    "branch_determinism_test": True,
                    "live_restore_renderer_safe": False,
                    "isolated_simulation": True,
                    "isolated_simulation_available": True,
                    "isolated_simulation_status": "verified_fake",
                    "battle_sim_create": True,
                    "battle_sim_destroy": True,
                    "battle_sim_step": True,
                    "battle_sim_branch_step": True,
                    "battle_sim_metrics": True,
                    "simulation_qualification": True,
                    "isolated_simulation_context_freezing": True,
                    "isolated_simulation_step_settling": True,
                    "search_ready": True,
                    "simulation_backend": "fake-isolated",
                    "observation_schema": OBSERVATION_SCHEMA,
                    "action_schema": ACTION_SCHEMA,
                    "action_surface_complete": True,
                    "supported_action_types": ["attack", "end_turn", "cast_spell", "use_troop_ability"],
                }
            if method == "battle.reset":
                obs = self.battle.reset(params.get("seed"))
                return {"observation": obs, "info": {"fake": True}}
            if method == "battle.status":
                return self.battle.status()
            if method == "battle.observe":
                return self.battle.observe()
            if method == "battle.observe_raw":
                return self.battle.observe_raw()
            if method == "battle.action_set":
                return self.battle.action_set()
            if method == "battle.spell_target_options":
                selected = [dict(p) for p in params.get("selected_targets", [])]
                state_hash = self.battle.state_hash()
                expected = params.get("expected_state_hash")
                if expected not in (None, state_hash):
                    return {
                        "schema": "soc-spell-targets/0.4.2-factorized1",
                        "battle_identifier": "fake-battle",
                        "state_hash": state_hash,
                        "spell_id": int(params.get("spell_id", 99)),
                        "stale": True,
                        "stale_reason": "state_hash_changed",
                        "complete": False,
                        "can_cast": False,
                        "selected_targets": selected,
                        "options": [],
                    }
                target_count = 2
                pool = [{"x": 0, "y": 0}, {"x": 1, "y": 0}, {"x": 2, "y": 0}]
                complete = len(selected) == target_count
                options = [] if complete else [p for p in pool if p not in selected]
                return {
                    "schema": "soc-spell-targets/0.4.2-factorized1",
                    "battle_identifier": "fake-battle",
                    "state_hash": state_hash,
                    "actor": {"troop_id": self.battle.active_troop, "team_id": self.battle.active_team},
                    "stale": False,
                    "spell_id": int(params.get("spell_id", 99)),
                    "spell": "FakeTwoTargetSpell",
                    "target_count": target_count,
                    "target_index": len(selected),
                    "target_type": "Tiles",
                    "effect_type": "Summon",
                    "selected_targets": selected,
                    "complete": complete,
                    "can_cast": complete and len({(p["x"], p["y"]) for p in selected}) == 2,
                    "options_complete": True,
                    "options": options,
                    "diagnostics": {"spell_validation_calls": 0, "spell_target_candidate_checks": len(pool), "search_nodes": 0},
                }
            if method == "battle.resolve_spell_choice":
                state_hash = self.battle.state_hash()
                expected = params.get("expected_state_hash")
                if expected not in (None, state_hash):
                    return {
                        "schema": "soc-spell-resolution/0.4.3.3",
                        "battle_identifier": "fake-battle",
                        "state_hash": state_hash,
                        "resolved": False,
                        "stale_action": True,
                        "stale_reason": "state_hash_changed",
                        "incomplete": False,
                        "incomplete_reason": None,
                        "resolution_exhausted": False,
                        "resolution_nodes": 0,
                        "action": None,
                    }
                return {
                    "schema": "soc-spell-resolution/0.4.3.3",
                    "battle_identifier": "fake-battle",
                    "state_hash": state_hash,
                    "spell_id": 99,
                    "spell": "FakeTwoTargetSpell",
                    "resolved": True,
                    "stale_action": False,
                    "stale_reason": None,
                    "incomplete": False,
                    "incomplete_reason": None,
                    "resolution_exhausted": False,
                    "resolution_nodes": 3,
                    "action": {
                        "type": "cast_spell",
                        "team_id": self.battle.active_team,
                        "spell_id": 99,
                        "spell": "FakeTwoTargetSpell",
                        "targets": [{"x": 0, "y": 0}, {"x": 1, "y": 0}],
                    },
                    "diagnostics": {"elapsed_ms": 0.01},
                }
            if method == "battle.legal_actions":
                return self.battle.legal_actions()
            if method == "battle.step":
                return self.battle.step(dict(params["action"]), dict(params.get("expected") or {}))
            if method == "battle.branch_step":
                return self.battle.branch_step(
                    str(params["snapshot_id"]),
                    dict(params["action"]),
                    dict(params.get("expected") or {}),
                    bool(params.get("include_debug_state", False)),
                )
            if method == "battle.save_state":
                snapshot_id, state_hash = self.battle.save()
                return {"snapshot_id": snapshot_id, "state_hash": state_hash, "battle_identifier": "fake-battle"}
            if method == "battle.load_state":
                return self.battle.load(str(params["snapshot_id"]))
            if method == "battle.release_state":
                snapshot_id = str(params["snapshot_id"])
                released = self.battle.snapshots.pop(snapshot_id, None) is not None
                return {"snapshot_id": snapshot_id, "released": released}
            raise KeyError(f"unknown method: {method}")


class Handler(socketserver.StreamRequestHandler):
    state: FakeBridgeState

    def handle(self) -> None:
        for raw in self.rfile:
            request: dict[str, Any] | None = None
            try:
                request = json.loads(raw)
                if request.get("protocol") != PROTOCOL_VERSION:
                    raise ValueError("protocol mismatch")
                result = self.state.call(request["method"], request.get("params") or {})
                response = {
                    "protocol": PROTOCOL_VERSION,
                    "id": request.get("id"),
                    "ok": True,
                    "result": result,
                }
            except Exception as exc:  # fake server should return errors over the wire
                response = {
                    "protocol": PROTOCOL_VERSION,
                    "id": request.get("id") if request else None,
                    "ok": False,
                    "error": {"code": type(exc).__name__, "message": str(exc)},
                }
            self.wfile.write((json.dumps(response, separators=(",", ":")) + "\n").encode())
            self.wfile.flush()


def make_server(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT):
    state = FakeBridgeState()

    class BoundHandler(Handler):
        pass

    BoundHandler.state = state
    server = socketserver.ThreadingTCPServer((host, port), BoundHandler)
    server.daemon_threads = True
    server.allow_reuse_address = True
    return server


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()
    with make_server(args.host, args.port) as server:
        print(f"fake SoC bridge listening on {args.host}:{args.port}")
        server.serve_forever()


if __name__ == "__main__":
    main()
