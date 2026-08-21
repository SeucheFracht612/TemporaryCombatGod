#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export SOC_GAME_DIR="${SOC_GAME_DIR:-$($ROOT/scripts/find-game.sh)}"

if [[ ! -f "$SOC_GAME_DIR/BepInEx/core/BepInEx.dll" ]]; then
  cat >&2 <<MSG
BepInEx is not installed (or not initialized) at:
  $SOC_GAME_DIR/BepInEx/core/BepInEx.dll

Install BepInEx 5 for the Windows/Mono game first, launch the game once under Proton,
then rerun this script.
MSG
  exit 2
fi

MANAGED="$SOC_GAME_DIR/SongsOfConquest_Data/Managed"
for required in "$MANAGED/UnityEngine.dll" "$MANAGED/UnityEngine.CoreModule.dll"; do
  if [[ ! -f "$required" ]]; then
    echo "Required Unity managed assembly is missing: $required" >&2
    exit 3
  fi
done

dotnet build "$ROOT/bridge/SocRlBridge/SocRlBridge.csproj" -c Release

OUT="$ROOT/bridge/SocRlBridge/bin/Release/netstandard2.1"
DEST="$SOC_GAME_DIR/BepInEx/plugins/SocRlBridge"
mkdir -p "$DEST"
cp -f "$OUT/SocRlBridge.dll" "$DEST/"
if [[ -f "$OUT/Newtonsoft.Json.dll" ]]; then
  cp -f "$OUT/Newtonsoft.Json.dll" "$DEST/"
fi

echo
echo "Bridge built and installed to:"
echo "  $DEST"
echo
echo "Expected plugin:"
echo "  $DEST/SocRlBridge.dll"
echo
echo "Restart Songs of Conquest after rebuilding the bridge."
