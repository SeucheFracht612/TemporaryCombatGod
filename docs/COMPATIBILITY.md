# Compatibility and support status

This page separates locally testable package compatibility from real-game runtime
qualification. A schema parser, successful bridge compile, or fake-bridge test is
not evidence that a particular Songs of Conquest build is supported.

## Python package

- `pyproject.toml` requires Python 3.11 or newer.
- Public CI installs and tests the project on Python 3.11, 3.12, and 3.13 on Linux.
- The core package declares no third-party runtime dependencies.
- Gymnasium is optional through `gymnasium>=1.3,<2`; importing `soc_rl` does not
  import or require Gymnasium.
- The wheel includes `soc_rl/py.typed` and the `soc-rl` console entry point.

Install the core package from a checkout with:

```bash
python -m pip install .
```

For development or the optional Gymnasium adapter:

```bash
python -m pip install -e '.[dev]'
python -m pip install -e '.[gymnasium]'
```

The fake bridge and offline fixture, benchmark, replay, evaluation, and
qualification validators require no Songs of Conquest process. Commands that inspect
or control a live battle require the localhost bridge.

## Bridge build and installation

The public repository cannot compile the bridge in CI because it does not contain or
download proprietary game assemblies. A local build currently requires:

- a .NET SDK capable of building `netstandard2.1`;
- a legally installed Songs of Conquest copy exposing
  `SongsOfConquest_Data/Managed/UnityEngine.dll` and
  `UnityEngine.CoreModule.dll`;
- BepInEx 5 for the Windows/Mono game, initialized locally with `BepInEx.dll` and
  `0Harmony.dll` under `BepInEx/core`.

Set `SOC_GAME_DIR` to the game root or let `scripts/find-game.sh` inspect its known
Linux/Steam locations. The default command builds and installs:

```bash
export SOC_GAME_DIR="$(./scripts/find-game.sh)"
./scripts/build-bridge.sh
```

To build without changing the game installation:

```bash
./scripts/build-bridge.sh --build-only
```

The installer accepts no other operational arguments. It validates the local
references and compiled DLL, rejects filesystem-root, symlinked, or non-directory
plugin destinations, and only copies into
`BepInEx/plugins/SocRlBridge` below the validated game root. `--build-only` performs
no plugin copy. Each plugin file is staged and byte-verified in that destination
before an atomic rename, so a failed copy cannot truncate an existing working DLL;
pre-existing file symlinks are rejected as well.

The discovery and install scripts are currently exercised on Linux-style paths and
document the Proton/Wine BepInEx flow. Native Windows automation is not claimed by
the repository merely because the managed bridge may be buildable there.

## Songs of Conquest runtime status

There is currently no unconditional supported-version list. The tracked repository
does not contain canonical real-game qualification evidence establishing a complete
Songs of Conquest game-version, Unity-version, runtime-platform, content-profile,
fixture, and bridge-version tuple for release support.

The bridge reports the actually observed game, Unity, bridge, and platform identity.
Fixture probes and execution receipts must agree with that runtime before a fixture
can run. Exact-replay/search-isolation support is a separate qualification result;
competitive stochastic search requires independently qualified stochastic
continuations or explicit chance outcomes. Exact hidden-RNG replay never establishes
that claim.

When a game update or platform changes, treat the tuple as unqualified until the
fixture probes, canonical real-game qualification suite, lifecycle/leak checks, and
policy-boundary regressions have been rerun. See
[`FIXTURES.md`](FIXTURES.md), [`QUALIFICATION.md`](QUALIFICATION.md), and
[`SIMULATION.md`](SIMULATION.md) for those evidence contracts.

## CLI failure behavior

Bridge connection refusal, timeout, unexpected close, DNS failure, and malformed
bridge responses produce a single JSON object on stderr and a nonzero exit status.
They do not print a Python traceback. Bridge-declared command failures use the same
shape with `bridge_remote_error`. Offline validators retain their own structured
validation errors and never construct a bridge connection. Locally malformed
semantic content keys are likewise rejected before a bridge connection is opened.
