#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
GAME_DIR="${1:-$($ROOT/scripts/find-game.sh)}"
MANAGED="$GAME_DIR/SongsOfConquest_Data/Managed"
ILSPY="${ILSPY_CMD:-$HOME/.dotnet/tools/ilspycmd}"
OUT="$ROOT/reverse/fixture-runtime"
SELECTED="$OUT/selected"
LOGS="$OUT/logs"

if [[ ! -d "$MANAGED" ]]; then
  echo "Managed directory not found: $MANAGED" >&2
  exit 1
fi
if [[ ! -x "$ILSPY" ]]; then
  echo "ilspycmd not found or not executable: $ILSPY" >&2
  exit 1
fi

mkdir -p "$SELECTED" "$LOGS"
rm -f "$SELECTED"/*.cs "$LOGS"/*.stderr.txt

types=(
  "Lavapotion.SongsOfConquest.GameLogicLayer.Runtime.dll|SongsOfConquest.Server.Adventure.Map.Provider.IInternalLevelSerializer"
  "Lavapotion.SongsOfConquest.GameLogicLayer.Runtime.dll|SongsOfConquest.Server.Adventure.Map.Provider.InternalLevelSerializer"
  "Lavapotion.SongsOfConquest.GameLogicLayer.Runtime.dll|SongsOfConquest.Server.Adventure.Map.Provider.ILocalLevelSerializer"
  "Lavapotion.SongsOfConquest.GameLogicLayer.Runtime.dll|SongsOfConquest.Server.Adventure.Map.Provider.LocalLevelSerializer"
  "Lavapotion.SongsOfConquest.GameLogicLayer.Runtime.dll|SongsOfConquest.Server.Adventure.Map.Provider.CommonLevelLoader"
  "Lavapotion.SongsOfConquest.GameLogicLayer.Runtime.dll|SongsOfConquest.Common.BattleOnly.BattleOnlyLobbyStateFactory"
  "Lavapotion.SongsOfConquest.GameLogicLayer.Runtime.dll|SongsOfConquest.Common.Battle.InitiateBattleCommand"
  "Lavapotion.SongsOfConquest.GameLogicLayer.Runtime.dll|SongsOfConquest.Common.Battle.States.BattleState"
  "Lavapotion.SongsOfConquest.GameLogicLayer.Runtime.dll|SongsOfConquest.Common.Battle.Debugging.AOLoadBattleFromPredefinedState"
  "Lavapotion.SongsOfConquest.SetupLayer.Runtime.dll|SongsOfConquest.Server.Battle.BattleStateFactory"
  "Lavapotion.SongsOfConquest.SetupLayer.Runtime.dll|SongsOfConquest.Common.Battle.BattleManager"
  "Lavapotion.SongsOfConquest.UILayer.Runtime.dll|SongsOfConquest.Common.BattleOnly.BattleOnlyUtility"
  "Lavapotion.SongsOfConquest.LevelEditor.Runtime.dll|SongsOfConquest.LevelEditor.SerializationLevelEditorFacade"
  "Lavapotion.SongsOfConquest.LevelEditor.Runtime.dll|SongsOfConquest.LevelEditor.PlayTool"
)

: > "$OUT/provenance.tsv"
printf 'assembly\tsha256\n' >> "$OUT/provenance.tsv"
for assembly in \
  Lavapotion.SongsOfConquest.GameLogicLayer.Runtime.dll \
  Lavapotion.SongsOfConquest.SetupLayer.Runtime.dll \
  Lavapotion.SongsOfConquest.UILayer.Runtime.dll \
  Lavapotion.SongsOfConquest.LevelEditor.Runtime.dll; do
  path="$MANAGED/$assembly"
  if [[ ! -f "$path" ]]; then
    echo "Required assembly missing: $path" >&2
    exit 2
  fi
  digest="$(sha256sum "$path" | cut -d' ' -f1)"
  printf '%s\t%s\n' "$assembly" "$digest" >> "$OUT/provenance.tsv"
done

for entry in "${types[@]}"; do
  assembly="${entry%%|*}"
  type="${entry#*|}"
  safe="${assembly%.dll}__${type//./__}"
  destination="$SELECTED/$safe.cs"
  error_log="$LOGS/$safe.stderr.txt"
  echo "Inspecting $type"
  if ! "$ILSPY" -r "$MANAGED" -t "$type" "$MANAGED/$assembly" \
      > "$destination" 2> "$error_log"; then
    echo "Failed to inspect $type; see $error_log" >&2
    exit 3
  fi
  if [[ ! -s "$destination" ]]; then
    echo "Inspection returned no source for $type" >&2
    exit 4
  fi
done

printf '%s\n' \
  'Local interoperability evidence only.' \
  '' \
  'Everything below reverse/ is gitignored. Never copy generated source, game' \
  'assemblies, or extracted assets into the public repository. Re-run this collector' \
  'after every supported Songs of Conquest update before changing fixture lifecycle' \
  'bindings.' > "$OUT/README.txt"

printf 'Fixture runtime evidence written to %s\n' "$OUT"
