#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
GAME="$($ROOT/scripts/find-game.sh)"
MANAGED="$GAME/SongsOfConquest_Data/Managed"
OUT="$ROOT/reverse/simulation-runtime"
DEC="$OUT/decompiled"
SEL="$OUT/selected"
REPORT="$OUT/report"

if ! command -v ilspycmd >/dev/null 2>&1; then
  echo "ilspycmd is required" >&2
  exit 1
fi

rm -rf "$OUT"
mkdir -p "$DEC" "$SEL" "$REPORT"

assemblies=(
  "$MANAGED/Lavapotion.Networking.dll"
  "$MANAGED/Lavapotion.SongsOfConquest.SetupLayer.Runtime.dll"
  "$MANAGED/Lavapotion.SongsOfConquest.GameLogicLayer.Runtime.dll"
)

for asm in "${assemblies[@]}"; do
  [[ -f "$asm" ]] || { echo "missing assembly: $asm" >&2; exit 1; }
  name="$(basename "$asm" .dll)"
  echo "Decompiling $name ..."
  mkdir -p "$DEC/$name"
  ilspycmd -p -r "$MANAGED" -o "$DEC/$name" "$asm" \
    >"$REPORT/$name.stdout.txt" 2>"$REPORT/$name.stderr.txt"
done

# We care about the server command queue/response lifecycle and the battle pool.
rg -l -i \
  'class .*CommandProcessor|interface I(Server)?CommandProcessor|ProcessServerRequest|ProcessServerResponse|OnResponseExecuted|ResponseProcessType|pending|queue|Tick\(|LateTick\(|IAsyncTaskProcessor|class BattleManager|ClaimBattlefield|UnclaimBattlefield|CreateBattle\(|class Context' \
  "$DEC" > "$REPORT/candidate-files.txt" || true

while IFS= read -r file; do
  [[ -f "$file" ]] || continue
  rel="${file#$DEC/}"
  safe="${rel//\//__}"
  cp "$file" "$SEL/$safe"
done < "$REPORT/candidate-files.txt"

rg -n -i -C 4 \
  'ProcessServerRequest|ProcessServerResponse|OnResponseExecuted|ResponseProcessType|Tick\(|LateTick\(|pending|queue|ClaimBattlefield|UnclaimBattlefield|CreateBattle\(' \
  "$DEC" > "$REPORT/key-hits.txt" || true

cat > "$REPORT/README.txt" <<TXT
Collected for CombatGod isolated-simulation debugging.
Focus: command/response queue lifecycle, context ticking, async task processing,
and BattleManager claim/unclaim/reset behavior.
TXT

ZIP="$ROOT/reverse/simulation-runtime.zip"
rm -f "$ZIP"
(
  cd "$ROOT/reverse"
  zip -qr "simulation-runtime.zip" "simulation-runtime/selected" "simulation-runtime/report"
)

echo "Wrote: $ZIP"
echo "Selected files: $(find "$SEL" -type f | wc -l)"
