#!/usr/bin/env bash
set -euo pipefail

app_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
flashhead_dir="${FLASHHEAD_DIR:-$app_dir/vendor/SoulX-FlashHead}"
if [[ ! -f "$flashhead_dir/flash_head/configs/infer_params.yaml" ]]; then
  echo "Cannot find SoulX-FlashHead at $flashhead_dir. Set FLASHHEAD_DIR or clone it under vendor/." >&2
  exit 1
fi

cd -- "$flashhead_dir"
export FLASHHEAD_DIR="$PWD"
export AVATAR_MODE=flashhead
export PYTHONPATH="$app_dir:$FLASHHEAD_DIR${PYTHONPATH:+:$PYTHONPATH}"
exec python -m uvicorn avatar.app:app --host "${AVATAR_HOST:-127.0.0.1}" \
  --port "${AVATAR_PORT:-8000}" --workers 1 --ws websockets --ws-max-size 6291456
