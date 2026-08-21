#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
GAME_DIR="${1:-$($ROOT/scripts/find-game.sh)}"
MANAGED="$GAME_DIR/SongsOfConquest_Data/Managed"
REPORT="$ROOT/reverse/report"
mkdir -p "$REPORT" "$REPORT/types" "$REPORT/logs" "$REPORT/metadata"

if [[ ! -d "$MANAGED" ]]; then
  echo "Managed directory not found: $MANAGED" >&2
  echo "Detected game root: $GAME_DIR" >&2
  exit 1
fi

printf 'game_dir=%s\nmanaged_dir=%s\n' "$GAME_DIR" "$MANAGED" | tee "$REPORT/paths.txt"

if [[ -f "$GAME_DIR/SongsOfConquest_Data/globalgamemanagers" ]]; then
  strings "$GAME_DIR/SongsOfConquest_Data/globalgamemanagers" \
    | grep -E '^[0-9]{4}\.[0-9]+\.[0-9]+[a-z][0-9]+' \
    | head -n 1 \
    | tee "$REPORT/unity-version.txt" || true
fi

find "$MANAGED" -maxdepth 1 -type f -name '*.dll' -printf '%f\n' \
  | sort > "$REPORT/managed-dlls.txt"

interesting=(
  "Lavapotion.SongsOfConquest.Autoplay.Runtime.dll"
  "Lavapotion.SongsOfConquest.GameLogicLayer.Runtime.dll"
  "Lavapotion.UtilityAI.dll"
  "Lavapotion.Pathfinding.dll"
  "Lavapotion.MapGenerator.dll"
  "Lavapotion.SongsOfConquest.SetupLayer.Runtime.dll"
  "Lavapotion.SongsOfConquest.UILayer.Runtime.dll"
)

: > "$REPORT/interesting-dlls.txt"
for name in "${interesting[@]}"; do
  path="$MANAGED/$name"
  if [[ -f "$path" ]]; then
    sha256sum "$path" | tee -a "$REPORT/interesting-dlls.txt"
  else
    echo "MISSING  $name" | tee -a "$REPORT/interesting-dlls.txt"
  fi
done

if ! command -v ilspycmd >/dev/null 2>&1; then
  cat <<'MSG'

ilspycmd is not on PATH. For the current shell:
  export PATH="$PATH:$HOME/.dotnet/tools"
MSG
  exit 1
fi

printf '\nilspycmd version:\n'
ilspycmd --version || ilspycmd -v || true

rm -f "$REPORT"/types/*.txt "$REPORT"/metadata/*.txt "$REPORT"/logs/*.stderr.txt \
      "$REPORT/suspicious-types.txt" "$REPORT/type-listing-mode.txt"

failed=0
for name in "${interesting[@]}"; do
  path="$MANAGED/$name"
  [[ -f "$path" ]] || continue
  safe="${name%.dll}"
  out="$REPORT/types/$safe.txt"
  meta="$REPORT/metadata/$safe.typedef.txt"
  err="$REPORT/logs/$safe.stderr.txt"

  echo "Listing types: $name"
  # ILSpy's high-level type listing builds a decompiler type system, so point it
  # at the full Unity Managed directory for dependency resolution.
  if ilspycmd -r "$MANAGED" -l c,i,s,d,e "$path" >"$out" 2>"$err" && [[ -s "$out" ]]; then
    lines="$(wc -l < "$out")"
    echo "  $lines entities (resolved type-system listing)"
    echo "$safe=resolved" >> "$REPORT/type-listing-mode.txt"
    continue
  fi

  echo "  High-level listing failed/empty; using raw TypeDef metadata fallback."
  # --dump-table reads ECMA-335 metadata directly and does not need referenced
  # assemblies to resolve. This is enough to discover exact type names.
  if ilspycmd --dump-table TypeDef "$path" >"$meta" 2>>"$err" && [[ -s "$meta" ]]; then
    cp "$meta" "$out"
    lines="$(wc -l < "$out")"
    echo "  $lines metadata rows"
    echo "$safe=metadata" >> "$REPORT/type-listing-mode.txt"
  else
    echo "  FAILED: both resolved listing and TypeDef fallback failed (see $err)" >&2
    failed=1
  fi
done

cat "$REPORT"/types/*.txt 2>/dev/null \
  | grep -Ei 'battle|combat|autoplay|auto.*play|wielder|troop|unit|stack|spell|essence|turn|round|initiative|action|command|simulation|simulat|random|seed|rng|save|serial|snapshot|clone|copy|pathfind|utility|decision|evaluator|agent|army|hex|grid' \
  | sort -u > "$REPORT/suspicious-types.txt" || true

printf '\n=== Most interesting type/metadata rows ===\n'
sed -n '1,400p' "$REPORT/suspicious-types.txt"
printf '\nSuspicious row count: '
wc -l < "$REPORT/suspicious-types.txt"
printf 'Listing modes:\n'
cat "$REPORT/type-listing-mode.txt" 2>/dev/null || true
printf 'Full report: %s\n' "$REPORT"

if [[ "$failed" -ne 0 ]]; then
  echo >&2
  echo "One or more assemblies could not even expose TypeDef metadata." >&2
  echo "Zip reverse/report and send it to me." >&2
  exit 2
fi
