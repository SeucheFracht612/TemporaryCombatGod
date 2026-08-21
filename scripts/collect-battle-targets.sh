#!/usr/bin/env bash
set -euo pipefail

ROOT="${1:-reverse/decompiled}"
OUT="reverse/targets"
REPORT="$OUT/report"
FILES="$OUT/files"
ZIP="reverse/battle-targets.zip"

if [[ ! -d "$ROOT" ]]; then
  echo "Decompiled source directory not found: $ROOT" >&2
  echo "Run ./scripts/decompile-interesting.sh first." >&2
  exit 1
fi

command -v rg >/dev/null 2>&1 || {
  echo "ripgrep (rg) is required." >&2
  exit 1
}

rm -rf "$OUT"
mkdir -p "$REPORT" "$FILES"

# High-value types discovered in the game's metadata.
targets=(
  HotseatBattleAutoplayer
  IAutoplayer
  BattleClientInstaller
  IBattleStateFactory
  IServerBattleFacade
  BattleQueueUtilities
  IBattleTurnTimerManager
  BattleTurnTimerManager
  ServerBattleFacade
  IServerBattleMapEntityFacade
  IServerBattleCommanderFacade
  ServerBattleCommanderFacade
  IServerBattleLevelFacade
  ServerBattleLevelFacade
  IServerBattleQueueFacade
  ServerBattleQueueFacade
  ServerBattleSpellFacade
  IServerBattleTeamFacade
  ServerBattleTeamFacade
  IServerBattleTroopFacade
  ServerBattleTroopFacade
  ServerBattleCommandsFacade
  ServerBattleMapEntityFacade
  IServerCommandsFacade
  ServerCommandsFacade
  AdaptiveSimTurnsHelper
  ServerAdventureAiCommandAutoResponder
)

: > "$REPORT/target-hits.txt"
: > "$REPORT/target-files.txt"

for target in "${targets[@]}"; do
  echo "=== $target ===" >> "$REPORT/target-hits.txt"
  rg -n --glob '*.cs' -F "$target" "$ROOT" >> "$REPORT/target-hits.txt" || true
  rg -l --glob '*.cs' -F "$target" "$ROOT" >> "$REPORT/target-files.txt" || true
  echo >> "$REPORT/target-hits.txt"
done

sort -u "$REPORT/target-files.txt" -o "$REPORT/target-files.txt"

# Copy each matching source into a flat folder with collision-safe names.
while IFS= read -r src; do
  [[ -n "$src" ]] || continue
  rel="${src#${ROOT}/}"
  safe="${rel//\//__}"
  cp "$src" "$FILES/$safe"
done < "$REPORT/target-files.txt"

# Broader call-site reports: these are intentionally textual reports rather
# than copying hundreds of unrelated files.
rg -n --glob '*.cs' \
  'ServerBattleCommandsFacade|IServerBattleFacade|IBattleStateFactory|HotseatBattleAutoplayer|IAutoplayer' \
  "$ROOT" > "$REPORT/core-call-sites.txt" || true

rg -n --glob '*.cs' -i \
  'legal.*action|available.*action|valid.*action|can.*attack|can.*move|can.*cast|end.*turn|wait|defend|attack.*payload|move.*payload|spell.*payload|battle.*command' \
  "$ROOT" > "$REPORT/action-search.txt" || true

rg -n --glob '*.cs' -i \
  'serializeandcompressstate|serialize.*state|deserialize.*state|compress.*state|battle.*state|state.*battle|clone.*state|copy.*state' \
  "$ROOT" > "$REPORT/state-search.txt" || true

rg -n --glob '*.cs' -i \
  'random|rng|seed' "$ROOT" > "$REPORT/rng-search.txt" || true

rg -n --glob '*.cs' -i \
  'autoplay|autoplayer|ai.*battle|battle.*ai|utilityai|decision|utility.*score' \
  "$ROOT" > "$REPORT/ai-search.txt" || true

{
  echo "decompiled_root=$ROOT"
  echo "target_source_files=$(wc -l < "$REPORT/target-files.txt")"
  echo "copied_files=$(find "$FILES" -type f -name '*.cs' | wc -l)"
  echo "core_call_sites=$(wc -l < "$REPORT/core-call-sites.txt")"
  echo "action_hits=$(wc -l < "$REPORT/action-search.txt")"
  echo "state_hits=$(wc -l < "$REPORT/state-search.txt")"
  echo "rng_hits=$(wc -l < "$REPORT/rng-search.txt")"
  echo "ai_hits=$(wc -l < "$REPORT/ai-search.txt")"
} | tee "$REPORT/summary.txt"

rm -f "$ZIP"
(
  cd reverse
  zip -qr "battle-targets.zip" targets
)

echo
echo "Created: $ZIP"
echo "Upload that zip to me."
