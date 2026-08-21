#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$ROOT/reverse/decompiled"
REPORT="$ROOT/reverse/report"
mkdir -p "$REPORT"

if [[ ! -d "$SRC" ]]; then
  echo "No decompiled source tree at $SRC" >&2
  echo "Run ./scripts/decompile-interesting.sh first." >&2
  exit 1
fi

if ! command -v rg >/dev/null 2>&1; then
  echo "ripgrep (rg) is required for this scan." >&2
  exit 1
fi

PATTERN='battle|combat|autoplay|auto.?play|wielder|troop|unit.?stack|stack|spell|essence|turn|round|initiative|action|command|simulation|simulat|random|seed|rng|save|serial|snapshot|clone|copy|utility.?ai|decision|evaluator|agent|army|hex|grid'

# High-value source files: filenames/paths themselves indicate likely relevance.
find "$SRC" -type f -name '*.cs' -print \
  | grep -Ei "$PATTERN" \
  | sed "s#^$ROOT/##" \
  | sort -u > "$REPORT/candidate-source-files.txt" || true

# Type declarations whose names contain a useful keyword.
rg -n -i --glob '*.cs' \
  '^\s*(public|internal|private|protected|sealed|abstract|static|partial|readonly|ref|unsafe|new|\s)*\s*(class|interface|struct|enum|delegate)\s+[^ :<{]*(battle|combat|autoplay|wielder|troop|stack|spell|turn|round|initiative|action|command|simulation|random|seed|rng|save|serial|snapshot|utility|decision|evaluator|agent|army|hex|grid)[^ :<{]*' \
  "$SRC" > "$REPORT/candidate-type-declarations.txt" || true

# Context hits are useful for generic class names that call battle/autoplay APIs.
rg -n -i --glob '*.cs' "$PATTERN" "$SRC" \
  > "$REPORT/decompiled-keyword-hits.txt" || true

printf 'candidate source files: '
wc -l < "$REPORT/candidate-source-files.txt"
printf 'candidate type declarations: '
wc -l < "$REPORT/candidate-type-declarations.txt"
printf 'keyword hits: '
wc -l < "$REPORT/decompiled-keyword-hits.txt"

echo
echo '=== First candidate type declarations ==='
sed -n '1,250p' "$REPORT/candidate-type-declarations.txt"
echo
echo '=== First candidate files ==='
sed -n '1,250p' "$REPORT/candidate-source-files.txt"
echo
echo "Report written to: $REPORT"
