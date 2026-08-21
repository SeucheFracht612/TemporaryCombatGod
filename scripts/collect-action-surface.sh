#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$ROOT/reverse/decompiled/Lavapotion.SongsOfConquest.GameLogicLayer.Runtime"
OUT="$ROOT/reverse/action-surface"
rm -rf "$OUT"
mkdir -p "$OUT/files"

if [[ ! -d "$SRC" ]]; then
  echo "Missing decompiled source: $SRC" >&2
  echo "Run ./scripts/decompile-interesting.sh first." >&2
  exit 1
fi

copy_rel() {
  local rel="$1"
  local src="$SRC/$rel"
  if [[ -f "$src" ]]; then
    local dst="$OUT/files/${rel//\//__}"
    cp "$src" "$dst"
    echo "$rel" >> "$OUT/manifest.txt"
  else
    echo "MISSING $rel" >> "$OUT/missing.txt"
  fi
}

# Authoritative command API and battle state/facades.
for rel in \
  SongsOfConquest/Common/Battle/Facade/ICommonBattleCommandsFacade.cs \
  SongsOfConquest/Common/Battle/Facade/CommonBattleCommandsFacade.cs \
  SongsOfConquest/Common/Battle/ICommonBattleFacade.cs \
  SongsOfConquest/Common/Battle/IBattleState.cs \
  SongsOfConquest/Common/Battle/States/BattleState.cs \
  SongsOfConquest/Common/Battle/Facade/ICommonBattleTroopFacade.cs \
  SongsOfConquest/Common/Battle/Facade/CommonBattleTroopFacade.cs \
  SongsOfConquest/Common/Battle/Facade/ICommonBattleLevelFacade.cs \
  SongsOfConquest/Common/Battle/Facade/CommonBattleLevelFacade.cs \
  SongsOfConquest/Common/Battle/Facade/ICommonBattleQueueFacade.cs \
  SongsOfConquest/Common/Battle/Facade/CommonBattleQueueFacade.cs \
  SongsOfConquest/Common/Battle/Facade/ICommonBattleTeamFacade.cs \
  SongsOfConquest/Common/Battle/Facade/ICommonBattleCommanderFacade.cs \
  SongsOfConquest/Common/Battle/MoveBattleTroopCommand.cs \
  SongsOfConquest/Common/Battle/AttackBattleTroopCommand.cs \
  SongsOfConquest/Common/Battle/AttackBattleMapEntityCommand.cs \
  SongsOfConquest/Common/Battle/WaitBattleTurnCommand.cs \
  SongsOfConquest/Common/Battle/EndBattleTurnCommand.cs \
  SongsOfConquest/Common/Battle/UseTroopAbilityCommand.cs \
  SongsOfConquest/Common/Battle/CastBattleSpellCommand.cs
  do copy_rel "$rel"; done

# Existing AI candidate/action layer: useful for legal-action generation, not scoring.
for rel in \
  SongsOfConquest/Common/Ai/Battle/BattleDecisionInput.cs \
  SongsOfConquest/Common/Ai/Battle/Action/BattleMoveTroopAction.cs \
  SongsOfConquest/Common/Ai/Battle/Action/BattleAttackWithTroopAction.cs \
  SongsOfConquest/Common/Ai/Battle/Action/BattleTroopReasoningAction.cs \
  SongsOfConquest/Common/Ai/Battle/Options/BattleMovementOption.cs \
  SongsOfConquest/Common/Ai/Battle/Options/BattleMoveAndMeleeAttackOption.cs \
  SongsOfConquest/Common/Ai/Battle/Options/BattleMoveAndRangedAttackOption.cs \
  SongsOfConquest/Common/Ai/Battle/Options/BattleEndTurnOption.cs \
  SongsOfConquest/Common/Ai/Battle/Options/AbstractBattleCastSpellOption.cs \
  SongsOfConquest/Common/Ai/Battle/Options/AbstractTroopAbilityOption.cs
  do copy_rel "$rel"; done

# Include every small AI Action class and top-level battle option that exists.
while IFS= read -r -d '' file; do
  rel="${file#"$SRC/"}"
  copy_rel "$rel"
done < <(find "$SRC/SongsOfConquest/Common/Ai/Battle/Action" -maxdepth 1 -type f -name '*.cs' -print0 2>/dev/null || true)

sort -u -o "$OUT/manifest.txt" "$OUT/manifest.txt" 2>/dev/null || true
(
  cd "$ROOT/reverse"
  rm -f action-surface.zip
  zip -qr action-surface.zip action-surface
)
echo "Collected $(wc -l < "$OUT/manifest.txt" 2>/dev/null || echo 0) source files"
echo "Upload: $ROOT/reverse/action-surface.zip"
[[ ! -s "$OUT/missing.txt" ]] || { echo "Missing requested files:"; cat "$OUT/missing.txt"; }
