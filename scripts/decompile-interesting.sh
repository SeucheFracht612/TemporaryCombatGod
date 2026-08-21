#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
GAME_DIR="${1:-$($ROOT/scripts/find-game.sh)}"
MANAGED="$GAME_DIR/SongsOfConquest_Data/Managed"
OUT="$ROOT/reverse/decompiled"
LOG="$ROOT/reverse/report/logs"

command -v ilspycmd >/dev/null 2>&1 || {
  echo 'ilspycmd is required. Add it to PATH with:' >&2
  echo '  export PATH="$PATH:$HOME/.dotnet/tools"' >&2
  exit 1
}

mkdir -p "$OUT" "$LOG"
assemblies=(
  "Lavapotion.SongsOfConquest.Autoplay.Runtime.dll"
  "Lavapotion.SongsOfConquest.GameLogicLayer.Runtime.dll"
  "Lavapotion.UtilityAI.dll"
)

for name in "${assemblies[@]}"; do
  path="$MANAGED/$name"
  [[ -f "$path" ]] || { echo "Skipping missing $name"; continue; }
  dir="$OUT/${name%.dll}"
  err="$LOG/decompile-${name%.dll}.stderr.txt"
  rm -rf "$dir"
  mkdir -p "$dir"
  echo "Decompiling $name ..."
  if ! ilspycmd -p -r "$MANAGED" -o "$dir" "$path" 2>"$err"; then
    echo "Failed to decompile $name; see $err" >&2
    exit 2
  fi
  count="$(find "$dir" -type f | wc -l)"
  echo "  wrote $count files"
done

echo
echo "Decompiled sources written to: $OUT"
echo "Useful first search:"
printf "  rg -n -i 'battle|combat|autoplay|action|command|turn|round|seed|random|rng|serialize|save|snapshot|utility|decision' '%s'\n" "$OUT"
