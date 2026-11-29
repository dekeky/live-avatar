#!/usr/bin/env bash
set -euo pipefail

APP_DIR="/opt/gpt-human"
LOG_DIR="$APP_DIR/logs"
ENV_FILE="$APP_DIR/.env"

mkdir -p "$LOG_DIR"
set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a
FLASH_PY="${FLASH_PY:-/usr/local/miniconda3/envs/avatar-flash/bin/python}"
TTS_PY="${TTS_PY:-/usr/local/miniconda3/envs/py312/bin/python}"
web_host="${AVATAR_HOST:-0.0.0.0}"
web_port="${AVATAR_PORT:-8000}"
startup_timeout="${AVATAR_STARTUP_TIMEOUT:-300}"
check_host="$web_host"
[[ "$check_host" != 0.0.0.0 ]] || check_host=127.0.0.1
[[ "$check_host" != :: ]] || check_host=::1
[[ "$check_host" != *:* ]] || check_host="[$check_host]"

export PYTHONUNBUFFERED=1
unset HF_ENDPOINT HF_HUB_OFFLINE

stop_port() {
  local port="$1"
  local pids
  pids="$(netstat -tlnp 2>/dev/null | awk -v p=":$port\$" '$4 ~ p {print}' | grep -oE '[0-9]+/[^ ]+' | cut -d/ -f1 || true)"
  if [[ -n "${pids:-}" ]]; then
    echo "Stopping PIDs on port $port: $pids"
    kill $pids 2>/dev/null || true
    sleep 1
    kill -9 $pids 2>/dev/null || true
  fi
}

wait_ready() {
  local pid=$1 url=$2 deadline=$((SECONDS + startup_timeout))
  while ((SECONDS < deadline)); do
    kill -0 "$pid" 2>/dev/null || return 1
    if curl --noproxy '*' --max-time 1 --fail --silent "$url" >/dev/null; then
      return 0
    fi
    sleep 1
  done
  return 1
}

run_tts() {
  cd "$APP_DIR"
  exec env \
    CUDA_VISIBLE_DEVICES="${TTS_GPU:-0}" \
    PYTHONPATH="$APP_DIR" \
    QWEN_TTS_MODEL="$QWEN_TTS_MODEL" \
    QWEN_TTS_DEVICE="${QWEN_TTS_DEVICE:-cuda:0}" \
    QWEN_TTS_CHUNK_SIZE="${QWEN_TTS_CHUNK_SIZE:-8}" \
    "$TTS_PY" -m uvicorn avatar.tts_worker:app --host 127.0.0.1 --port 8021 --workers 1
}

run_avatar() {
  cd "$FLASHHEAD_DIR"
  exec env \
    CUDA_VISIBLE_DEVICES="${FLASHHEAD_GPU:-0}" \
    PYTHONPATH="$APP_DIR:$FLASHHEAD_DIR" \
    FLASHHEAD_DIR="$FLASHHEAD_DIR" \
    FLASHHEAD_CKPT="$FLASHHEAD_CKPT" \
    FLASHHEAD_WAV2VEC="$FLASHHEAD_WAV2VEC" \
    AVATAR_MODE=flashhead \
    AVATAR_TTS_URL="${AVATAR_TTS_URL:-http://127.0.0.1:8021}" \
    AVATAR_RTC_PUBLIC_IP="${AVATAR_RTC_PUBLIC_IP:-117.50.185.158}" \
    AVATAR_RTC_STUN_URL="${AVATAR_RTC_STUN_URL:-}" \
    AVATAR_RTC_UDP_PORT_MIN="${AVATAR_RTC_UDP_PORT_MIN:-50000}" \
    AVATAR_RTC_UDP_PORT_MAX="${AVATAR_RTC_UDP_PORT_MAX:-51000}" \
    "$FLASH_PY" -m uvicorn avatar.app:app --host "$web_host" \
      --port "$web_port" --workers 1 --ws websockets --ws-max-size 6291456
}

command -v curl >/dev/null || { echo 'curl is required to check model readiness' >&2; exit 1; }
case "${1:-}" in
  --tts)
    echo "$$" >"$LOG_DIR/tts.pid"
    run_tts
    ;;
  --avatar)
    deadline=$((SECONDS + startup_timeout))
    until curl --noproxy '*' --max-time 1 --fail --silent http://127.0.0.1:8021/health >/dev/null; do
      if ((SECONDS >= deadline)); then
        echo 'TTS service is not ready' >&2
        exit 1
      fi
      sleep 1
    done
    echo "$$" >"$LOG_DIR/avatar.pid"
    run_avatar
    ;;
  '') ;;
  *)
    echo 'Usage: start-gpu-services.sh [--tts | --avatar]' >&2
    exit 2
    ;;
esac

stop_port 8021
stop_port "$web_port"
if curl --noproxy '*' --max-time 1 --silent 'http://127.0.0.1:8021/' >/dev/null ||
   curl --noproxy '*' --max-time 1 --silent "http://$check_host:$web_port/" >/dev/null; then
  echo 'An HTTP service is still listening on a configured port' >&2
  exit 1
fi

nohup "$APP_DIR/scripts/start-gpu-services.sh" --tts \
  >"$LOG_DIR/tts.log" 2>&1 </dev/null &
tts_pid=$!
echo "$tts_pid" >"$LOG_DIR/tts.pid"
if ! wait_ready "$tts_pid" 'http://127.0.0.1:8021/health'; then
  kill "$tts_pid" 2>/dev/null || true
  echo "TTS startup failed. See $LOG_DIR/tts.log" >&2
  exit 1
fi

nohup "$APP_DIR/scripts/start-gpu-services.sh" --avatar \
  >"$LOG_DIR/avatar.log" 2>&1 </dev/null &
web_pid=$!
echo "$web_pid" >"$LOG_DIR/avatar.pid"

if ! wait_ready "$web_pid" "http://$check_host:$web_port/api/config"; then
  kill "$web_pid" "$tts_pid" 2>/dev/null || true
  echo "Avatar startup failed. See $LOG_DIR/avatar.log" >&2
  exit 1
fi
echo "TTS ready (pid=$tts_pid), avatar ready (pid=$web_pid)"
echo "logs: $LOG_DIR/tts.log  $LOG_DIR/avatar.log"
