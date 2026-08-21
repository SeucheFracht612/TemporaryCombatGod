#!/usr/bin/env bash
set -euo pipefail

ROOT="${1:-reverse/decompiled}"
OUT="reverse/spell-targeting"
ZIP="reverse/spell-targeting.zip"

if [[ ! -d "$ROOT" ]]; then
  echo "Decompiled source root not found: $ROOT" >&2
  echo "Expected the existing ILSpy output at reverse/decompiled." >&2
  exit 1
fi

rm -rf "$OUT"
mkdir -p "$OUT/files" "$OUT/report"

# Copy a deliberately small set of spell-rule and target-generation sources.
patterns=(
  'CommonSpellHandler.cs'
  'ICommonSpellHandler.cs'
  'ServerSpellHandler.cs'
  'SpellTargetType.cs'
  'SpellTargetDefinition.cs'
  'SpellTier.cs'
  'SpellTypes.cs'
  'SpellEffectType.cs'
  'SpellTeleportDestination.cs'
  'ISpellDefinition.cs'
  'SpellDefinition.cs'
  'BattleDecisionInput.cs'
  'BattleSpell*Option.cs'
  '*Spell*Target*.cs'
  '*Target*Spell*.cs'
  '*CastSpell*.cs'
  '*ExplosiveSeeds*.cs'
  'RepelIntoExplosiveFungiSpellScenarioOption.cs'
)

: > "$OUT/report/copied-files.txt"
for pattern in "${patterns[@]}"; do
  while IFS= read -r -d '' file; do
    rel="${file#$ROOT/}"
    safe="${rel//\//__}"
    cp "$file" "$OUT/files/$safe"
    printf '%s\n' "$rel" >> "$OUT/report/copied-files.txt"
  done < <(find "$ROOT" -type f -name "$pattern" -print0 2>/dev/null)
done

sort -u "$OUT/report/copied-files.txt" -o "$OUT/report/copied-files.txt"

# Call-site / semantic reports are often more useful than filenames alone.
rg -n -i \
  'CanCast\(|GetTargetsForSpell|GetTargetsAtPoints|AmountOfTargets|RelativeTargetTiles|TargetType|SpellTargetType|MaxTeleportRange|TeleportDestination|ExplosiveSeeds|targetPoints|TargetPositions' \
  "$ROOT" \
  > "$OUT/report/targeting-call-sites.txt" || true

rg -n -i \
  'class .*Spell|interface .*Spell|enum Spell|struct Spell' \
  "$ROOT" \
  > "$OUT/report/spell-type-declarations.txt" || true

# Find likely client-side target-selection controllers even if their filenames
# don't contain the exact patterns above.
rg -l -i \
  'CanCast\(|targetPoints|TargetPositions|AmountOfTargets|SpellTargetType' \
  "$ROOT" \
  | sort -u \
  > "$OUT/report/likely-targeting-files.txt" || true

# Copy the first bounded set of likely targeting files too. This keeps the zip
# small while catching generic input/controller classes with non-obvious names.
head -n 120 "$OUT/report/likely-targeting-files.txt" | while IFS= read -r file; do
  [[ -f "$file" ]] || continue
  rel="${file#$ROOT/}"
  safe="${rel//\//__}"
  cp -n "$file" "$OUT/files/$safe" 2>/dev/null || true
done

{
  echo "spell targeting collector"
  echo "source_root=$ROOT"
  echo "copied_files=$(find "$OUT/files" -type f | wc -l)"
  echo "targeting_call_sites=$(wc -l < "$OUT/report/targeting-call-sites.txt")"
  echo "likely_targeting_files=$(wc -l < "$OUT/report/likely-targeting-files.txt")"
} | tee "$OUT/report/summary.txt"

rm -f "$ZIP"
(
  cd reverse
  zip -qr spell-targeting.zip spell-targeting
)

echo
echo "Created: $ZIP"
