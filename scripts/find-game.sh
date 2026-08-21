#!/usr/bin/env bash
set -euo pipefail

# Explicit override always wins.
if [[ -n "${SOC_GAME_DIR:-}" ]]; then
  if [[ ! -d "$SOC_GAME_DIR" ]]; then
    echo "SOC_GAME_DIR does not exist: $SOC_GAME_DIR" >&2
    exit 1
  fi
  realpath "$SOC_GAME_DIR"
  exit 0
fi

# Steam has used both display-name and compact directory names for SoC across
# installs. Check common Linux/Proton layouts without embedding a developer's
# username or machine-specific absolute path.
steam_roots=(
  "$HOME/.steam/debian-installation"
  "$HOME/.local/share/Steam"
  "$HOME/.steam/steam"
  "$HOME/.steam"
)

game_names=("SongsOfConquest" "Songs of Conquest")

for root in "${steam_roots[@]}"; do
  for game_name in "${game_names[@]}"; do
    candidate="$root/steamapps/common/$game_name"
    if [[ -d "$candidate" ]]; then
      realpath "$candidate"
      exit 0
    fi
  done
done

# Final fallback for reachable non-default library layouts/symlinks.
for root in "${steam_roots[@]}"; do
  [[ -d "$root" ]] || continue
  result="$({
    find -L "$root" -maxdepth 8 -type d \
      \( -path '*/steamapps/common/SongsOfConquest' -o -path '*/steamapps/common/Songs of Conquest' \) \
      -print -quit 2>/dev/null || true
  })"
  if [[ -n "$result" ]]; then
    realpath "$result"
    exit 0
  fi
done

cat >&2 <<'MSG'
Could not locate Songs of Conquest automatically.
Set it manually, for example:
  export SOC_GAME_DIR="/path/to/steamapps/common/SongsOfConquest"
MSG
exit 1
