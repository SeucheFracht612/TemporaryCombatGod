# Contributing to CombatGod

CombatGod is a public research platform. Contributions should improve the reusable
environment, simulator, contracts, tooling, or reference baselines rather than assume
a particular model, reward function, or training architecture.

## Legal and repository hygiene

Do not commit or attach Songs of Conquest binaries, BepInEx/Unity assemblies,
decompiled source, extracted assets, proprietary maps, or reverse-engineering output.
Interoperability investigation stays local. New project-owned editor maps must be
redistributable and accompanied by their source/provenance.

Run the hygiene gate before submitting:

```bash
python3 scripts/check-public-hygiene.py
```

The gate inspects filenames and bounded content in both the current candidate and all
reachable Git history. Deleting a committed payload is insufficient. See
[`docs/PUBLIC_REPOSITORY_HYGIENE.md`](docs/PUBLIC_REPOSITORY_HYGIENE.md) for the exact
scope, accepted small-asset formats, resource bounds, and report contract.

## Development setup

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -m pytest
```

The Python package must remain importable without Gym, PyTorch, JAX, or another ML
framework. Optional integrations belong behind explicit extras and adapters.

Bridge changes also require:

```bash
./scripts/build-bridge.sh
```

The bridge build uses locally installed game/runtime references but never packages
them. A successful compile is not runtime evidence.

## Correctness expectations

- Keep live rendering free of restore/rewind behavior.
- Use SoC's validators as the authority for action legality.
- Keep hidden RNG, serializer, built-in-AI, and network state out of policy data.
- Version and strictly validate public wire/artifact contracts.
- Own and release every simulation/snapshot resource on all paths.
- Treat stale live races as structured outcomes.
- Add a regression test for correctness fixes when practical.
- Never promote `search_ready` from implementation or fake-backend results.

Real-game simulator changes need saved, current-schema canonical qualification reports
for the affected supported build/fixtures. Attached branch diagnostics are not release
evidence.

## Pull requests

Keep changes focused and describe:

1. the contract or behavior changed;
2. tests and bridge build results;
3. real-game evidence, if applicable;
4. resource/cleanup implications; and
5. any public schema or compatibility impact.

Contributions are licensed under Apache-2.0 as described in [LICENSE](LICENSE).
