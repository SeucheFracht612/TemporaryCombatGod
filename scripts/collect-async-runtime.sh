#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

GAME="$(./scripts/find-game.sh)"
MANAGED="$GAME/SongsOfConquest_Data/Managed"
OUT="$ROOT/reverse/async-runtime"
SRC="$OUT/src"
UTIL_DECOMP="$OUT/utilities-decompiled"
GL_DECOMP="$ROOT/reverse/decompiled"
rm -rf "$OUT"
mkdir -p "$SRC" "$UTIL_DECOMP"

command -v ilspycmd >/dev/null || { echo 'ilspycmd not found' >&2; exit 1; }
command -v rg >/dev/null || { echo 'ripgrep (rg) not found' >&2; exit 1; }

UTIL_DLL="$MANAGED/Lavapotion.Utilities.dll"
[[ -f "$UTIL_DLL" ]] || { echo "Missing $UTIL_DLL" >&2; exit 1; }

echo "Decompiling Lavapotion.Utilities.dll ..."
ilspycmd -p -o "$UTIL_DECOMP" -r "$MANAGED" "$UTIL_DLL" >/dev/null 2>"$OUT/ilspy-utilities.stderr.txt"

# Copy every source file that participates in Async completion/scheduling.
mapfile -t async_files < <(rg -l -i \
  'class[[:space:]]+Async|struct[[:space:]]+Async|interface[[:space:]]+IAsync|Async<|MakePrecompleted|\.Wait\(|Complete\(|IsCompleted|Async.*Tick|Tick.*Async|Update.*Async|Scheduler|Continuation' \
  "$UTIL_DECOMP" --glob '*.cs' | sort -u)
for f in "${async_files[@]}"; do
  rel="${f#$UTIL_DECOMP/}"
  dest="$SRC/Lavapotion.Utilities__${rel//\//__}"
  cp "$f" "$dest"
done

# Reuse the full decompilation we already made earlier. If it is absent, make a
# temporary GameLogic decompilation so the collector is self-contained.
if [[ ! -d "$GL_DECOMP" ]] || ! rg -q 'AttackBattleTroopCommand' "$GL_DECOMP" --glob '*.cs' 2>/dev/null; then
  GL_DECOMP="$OUT/gamelogic-decompiled"
  mkdir -p "$GL_DECOMP"
  echo "Existing GameLogic decompilation not found; decompiling it ..."
  ilspycmd -p -o "$GL_DECOMP" -r "$MANAGED" \
    "$MANAGED/Lavapotion.SongsOfConquest.GameLogicLayer.Runtime.dll" \
    >/dev/null 2>"$OUT/ilspy-gamelogic.stderr.txt"
fi

# Copy the concrete attack/response/reactive path and any command builder that
# uses BuildAsync. This is the path whose deferred continuation appears to turn
# post-action hash A into B on the next Unity frame.
mapfile -t game_files < <(rg -l -i \
  'AttackBattleTroopCommand|DamageBattleTroopCommand|CalculatedDamageBattleTroopCommand|TroopAttackReactiveSystem|UpdateBattleQueueReactiveSystem|BuildAsync\(|Async<' \
  "$GL_DECOMP" --glob '*.cs' | sort -u)
for f in "${game_files[@]}"; do
  rel="${f#$GL_DECOMP/}"
  dest="$SRC/GameLogic__${rel//\//__}"
  cp "$f" "$dest"
done

# Networking files from the already-created targeted dump, if present.
if [[ -d "$ROOT/reverse/simulation-runtime/selected" ]]; then
  for name in \
    'Lavapotion.Networking__Lavapotion.Networking__AbstractCommandResponseBuilder.cs' \
    'Lavapotion.Networking__Lavapotion.Networking.Commands__ServerCommandProcessor.cs' \
    'Lavapotion.Networking__Lavapotion.Networking.Commands__ServerCommandDispatchQueue.cs' \
    'Lavapotion.Networking__Lavapotion.Networking.Containment__Context.cs'; do
    [[ -f "$ROOT/reverse/simulation-runtime/selected/$name" ]] && \
      cp "$ROOT/reverse/simulation-runtime/selected/$name" "$SRC/$name"
  done
fi

# Capture the current BepInEx log too. Reproduce ONE sim-quiescence immediately
# before running this collector if possible; do not run the full qualification.
LOG="$GAME/BepInEx/LogOutput.log"
if [[ -f "$LOG" ]]; then
  tail -n 1200 "$LOG" > "$OUT/BepInEx-LogOutput-tail.txt"
fi

{
  echo "game=$GAME"
  echo "utilities_async_files=${#async_files[@]}"
  echo "gamelogic_files=${#game_files[@]}"
  echo "generated_utc=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
} > "$OUT/summary.txt"

ZIP="$ROOT/reverse/async-runtime.zip"
rm -f "$ZIP"
(cd "$ROOT/reverse" && zip -qr "$ZIP" async-runtime)
echo "Wrote: $ZIP"
cat "$OUT/summary.txt"
