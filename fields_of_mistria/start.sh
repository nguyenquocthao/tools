#!/usr/bin/env bash
# Start Fields of Mistria in its private window. See docs/LINUX_SETUP.md.
set -euo pipefail

tools="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
python="${MISTRIA_PYTHON:-$HOME/.local/share/window-control/venv/bin/python}"
game_dir="${MISTRIA_GAME_DIR:-$HOME/.var/app/com.valvesoftware.Steam/.local/share/Steam/steamapps/common/Fields of Mistria}"
data_dir="${MISTRIA_DATA_DIR:-$HOME/.local/share/mistria-private}"

mkdir -p "$data_dir"
exec "$python" "$tools/window_control.py" private --show --detach --size 1280x800 \
  --timeout 30 --session "${MISTRIA_SESSION:-mistria}" --cwd "$game_dir" -- \
  env SDL_VIDEO_FORCE_EGL=1 LIBGL_ALWAYS_SOFTWARE=1 LD_LIBRARY_PATH="$game_dir" \
  XDG_DATA_HOME="$data_dir" SteamAppId=2142790 SteamGameId=2142790 \
  "$game_dir/FieldsOfMistria"
