#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'MSG'
Usage: ./scripts/build-bridge.sh [--build-only]

Default: build the bridge and install it into the validated BepInEx plugin directory.
--build-only: compile and verify the bridge output without copying plugin files.
MSG
}

mode="build-and-install"
if (( $# > 1 )); then
  echo "Unexpected arguments: $*" >&2
  usage >&2
  exit 64
fi
if (( $# == 1 )); then
  case "$1" in
    --build-only)
      mode="build-only"
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      usage >&2
      exit 64
      ;;
  esac
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ -n "${SOC_GAME_DIR:-}" ]]; then
  game_dir="$SOC_GAME_DIR"
else
  game_dir="$("$ROOT/scripts/find-game.sh")"
fi
if [[ ! -d "$game_dir" ]]; then
  echo "Songs of Conquest directory does not exist: $game_dir" >&2
  exit 2
fi
game_dir="$(realpath -- "$game_dir")"
if [[ "$game_dir" == "/" ]]; then
  echo "Refusing to use the filesystem root as SOC_GAME_DIR" >&2
  exit 2
fi
export SOC_GAME_DIR="$game_dir"

if [[ ! -f "$game_dir/BepInEx/core/BepInEx.dll" ]]; then
  cat >&2 <<MSG
BepInEx is not installed (or not initialized) at:
  $game_dir/BepInEx/core/BepInEx.dll

Install BepInEx 5 for the Windows/Mono game first, launch the game once under Proton,
then rerun this script.
MSG
  exit 2
fi

MANAGED="$game_dir/SongsOfConquest_Data/Managed"
for required in \
  "$game_dir/BepInEx/core/0Harmony.dll" \
  "$MANAGED/UnityEngine.dll" \
  "$MANAGED/UnityEngine.CoreModule.dll"; do
  if [[ ! -f "$required" ]]; then
    echo "Required local bridge reference is missing: $required" >&2
    exit 3
  fi
done

dotnet build "$ROOT/bridge/SocRlBridge/SocRlBridge.csproj" -c Release

OUT="$ROOT/bridge/SocRlBridge/bin/Release/netstandard2.1"
if [[ ! -f "$OUT/SocRlBridge.dll" ]]; then
  echo "Bridge build did not produce the expected output: $OUT/SocRlBridge.dll" >&2
  exit 4
fi

if [[ "$mode" == "build-only" ]]; then
  echo
  echo "Bridge built without installation:"
  echo "  $OUT/SocRlBridge.dll"
  exit 0
fi

PLUGIN_ROOT="$game_dir/BepInEx/plugins"
DEST="$PLUGIN_ROOT/SocRlBridge"
if [[ -L "$game_dir/BepInEx" || -L "$PLUGIN_ROOT" || -L "$DEST" ]]; then
  echo "Refusing to install through a symlinked BepInEx/plugin destination: $DEST" >&2
  exit 5
fi
if [[ -e "$PLUGIN_ROOT" && ! -d "$PLUGIN_ROOT" ]]; then
  echo "BepInEx plugin root is not a directory: $PLUGIN_ROOT" >&2
  exit 5
fi
if [[ -e "$DEST" && ! -d "$DEST" ]]; then
  echo "Bridge plugin destination is not a directory: $DEST" >&2
  exit 5
fi
mkdir -p "$PLUGIN_ROOT"
plugin_root="$(realpath -- "$PLUGIN_ROOT")"
if [[ "$plugin_root" != "$game_dir/BepInEx/plugins" ]]; then
  echo "Refusing unexpected BepInEx plugin destination: $plugin_root" >&2
  exit 5
fi
mkdir -p "$DEST"

bridge_install_temp_path=""
cleanup_bridge_install_temp() {
  if [[ -n "$bridge_install_temp_path" \
    && ( "$bridge_install_temp_path" == "$DEST"/.SocRlBridge.dll.tmp.* \
      || "$bridge_install_temp_path" == "$DEST"/.Newtonsoft.Json.dll.tmp.* ) ]]; then
    rm -f -- "$bridge_install_temp_path"
  fi
}
trap cleanup_bridge_install_temp EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

atomic_install_file() {
  local source_path="$1"
  local destination_path="$2"
  local destination_name
  local temporary_path

  destination_name="$(basename -- "$destination_path")"
  if [[ -L "$destination_path" ]]; then
    echo "Refusing to replace a symlinked plugin file: $destination_path" >&2
    return 5
  fi
  if [[ -e "$destination_path" && ! -f "$destination_path" ]]; then
    echo "Plugin destination is not a regular file: $destination_path" >&2
    return 5
  fi

  temporary_path="$(mktemp -- "$DEST/.${destination_name}.tmp.XXXXXX")"
  bridge_install_temp_path="$temporary_path"
  if ! cp -- "$source_path" "$temporary_path"; then
    rm -f -- "$temporary_path"
    bridge_install_temp_path=""
    return 6
  fi
  if ! chmod 0644 -- "$temporary_path"; then
    rm -f -- "$temporary_path"
    bridge_install_temp_path=""
    return 6
  fi
  if ! cmp -s -- "$source_path" "$temporary_path"; then
    echo "Plugin staging verification failed: $destination_name" >&2
    rm -f -- "$temporary_path"
    bridge_install_temp_path=""
    return 6
  fi
  # The temporary file lives in the destination directory, so rename publishes a
  # complete DLL atomically and leaves an existing working plugin untouched if any
  # staging step fails.
  if ! mv -fT -- "$temporary_path" "$destination_path"; then
    rm -f -- "$temporary_path"
    bridge_install_temp_path=""
    return 6
  fi
  bridge_install_temp_path=""
}

atomic_install_file "$OUT/SocRlBridge.dll" "$DEST/SocRlBridge.dll"
if [[ -f "$OUT/Newtonsoft.Json.dll" ]]; then
  atomic_install_file "$OUT/Newtonsoft.Json.dll" "$DEST/Newtonsoft.Json.dll"
fi

echo
echo "Bridge built and installed to:"
echo "  $DEST"
echo
echo "Expected plugin:"
echo "  $DEST/SocRlBridge.dll"
echo
echo "Restart Songs of Conquest after rebuilding the bridge."
