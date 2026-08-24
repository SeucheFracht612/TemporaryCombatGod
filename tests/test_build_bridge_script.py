from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _isolated_checkout(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    checkout = tmp_path / "checkout"
    scripts = checkout / "scripts"
    project = checkout / "bridge" / "SocRlBridge"
    scripts.mkdir(parents=True)
    project.mkdir(parents=True)
    build_script = scripts / "build-bridge.sh"
    shutil.copy2(ROOT / "scripts" / "build-bridge.sh", build_script)
    build_script.chmod(0o755)
    (project / "SocRlBridge.csproj").write_text("<Project />", encoding="utf-8")

    game = tmp_path / "SongsOfConquest"
    core = game / "BepInEx" / "core"
    managed = game / "SongsOfConquest_Data" / "Managed"
    core.mkdir(parents=True)
    managed.mkdir(parents=True)
    for path in (
        core / "BepInEx.dll",
        core / "0Harmony.dll",
        managed / "UnityEngine.dll",
        managed / "UnityEngine.CoreModule.dll",
    ):
        path.write_bytes(b"test-only-local-reference")

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    dotnet = fake_bin / "dotnet"
    dotnet.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
[[ "$1" == "build" ]]
project="$2"
bridge_dir="$(cd "$(dirname "$project")" && pwd)"
out="$bridge_dir/bin/Release/netstandard2.1"
mkdir -p "$out"
printf 'bridge' > "$out/SocRlBridge.dll"
printf 'json' > "$out/Newtonsoft.Json.dll"
""",
        encoding="utf-8",
    )
    dotnet.chmod(0o755)
    environment = dict(os.environ)
    environment["SOC_GAME_DIR"] = str(game)
    environment["PATH"] = f"{fake_bin}{os.pathsep}{environment['PATH']}"
    return build_script, game, environment


def _run(
    script: Path, environment: dict[str, str], *arguments: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(script), *arguments],
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )


def test_unknown_build_bridge_arguments_fail_before_discovery(tmp_path: Path) -> None:
    script, _, environment = _isolated_checkout(tmp_path)
    environment.pop("SOC_GAME_DIR")

    result = _run(script, environment, "--unknown")

    assert result.returncode == 64
    assert "Unknown argument: --unknown" in result.stderr
    assert "Usage:" in result.stderr
    assert "Could not locate" not in result.stderr


def test_build_only_compiles_but_does_not_install(tmp_path: Path) -> None:
    script, game, environment = _isolated_checkout(tmp_path)

    result = _run(script, environment, "--build-only")

    assert result.returncode == 0, result.stderr
    assert "built without installation" in result.stdout
    assert not (game / "BepInEx" / "plugins").exists()
    assert (
        script.parents[1]
        / "bridge/SocRlBridge/bin/Release/netstandard2.1/SocRlBridge.dll"
    ).is_file()


def test_default_build_installs_only_into_validated_plugin_directory(
    tmp_path: Path,
) -> None:
    script, game, environment = _isolated_checkout(tmp_path)

    result = _run(script, environment)

    destination = game / "BepInEx" / "plugins" / "SocRlBridge"
    assert result.returncode == 0, result.stderr
    assert (destination / "SocRlBridge.dll").read_bytes() == b"bridge"
    assert (destination / "Newtonsoft.Json.dll").read_bytes() == b"json"
    assert list(destination.glob(".*.tmp.*")) == []
    assert str(destination) in result.stdout


def test_install_rejects_symlinked_plugin_destination(tmp_path: Path) -> None:
    script, game, environment = _isolated_checkout(tmp_path)
    outside = tmp_path / "outside-plugins"
    outside.mkdir()
    (game / "BepInEx" / "plugins").symlink_to(outside, target_is_directory=True)

    result = _run(script, environment)

    assert result.returncode == 5
    assert "Refusing to install through a symlinked" in result.stderr
    assert not (outside / "SocRlBridge.dll").exists()


def test_install_rejects_symlinked_existing_plugin_file(tmp_path: Path) -> None:
    script, game, environment = _isolated_checkout(tmp_path)
    destination = game / "BepInEx" / "plugins" / "SocRlBridge"
    destination.mkdir(parents=True)
    outside = tmp_path / "outside-plugin.dll"
    outside.write_bytes(b"keep-existing-plugin")
    (destination / "SocRlBridge.dll").symlink_to(outside)

    result = _run(script, environment)

    assert result.returncode == 5
    assert "Refusing to replace a symlinked plugin file" in result.stderr
    assert outside.read_bytes() == b"keep-existing-plugin"
    assert (destination / "SocRlBridge.dll").is_symlink()
    assert list(destination.glob(".*.tmp.*")) == []
