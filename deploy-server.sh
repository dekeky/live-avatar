#!/usr/bin/env bash
set -euo pipefail

project_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
if [[ -f "$project_dir/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$project_dir/.env"
  set +a
fi
deploy_dir="$project_dir/.deploy"
flash_env="$deploy_dir/flash"
tts_env="$deploy_dir/tts"
flash_python="$flash_env/bin/python"
tts_python="$tts_env/bin/python"
flash_repo="${FLASHHEAD_DIR:-$project_dir/vendor/SoulX-FlashHead}"
flash_weights="${FLASHHEAD_CKPT:-$project_dir/models/SoulX-FlashHead-1_3B}"
wav2vec_weights="${FLASHHEAD_WAV2VEC:-$project_dir/models/wav2vec2-base-960h}"
qwen_id='Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice'
qwen_weights="${QWEN_TTS_MODEL:-$project_dir/models/${qwen_id##*/}}"
tts_port="${TTS_PORT:-8021}"
web_port="${AVATAR_PORT:-8000}"
web_host="${AVATAR_HOST:-127.0.0.1}"
startup_timeout="${AVATAR_STARTUP_TIMEOUT:-300}"
torch_index='https://download.pytorch.org/whl/cu128'

fail() { printf 'Error: %s\n' "$*" >&2; exit 1; }

find_conda() {
  local candidate
  for candidate in "${CONDA_EXE:-}" "$(type -P conda || true)" \
    "$HOME/miniforge3/bin/conda" "$HOME/miniconda3/bin/conda" /opt/conda/bin/conda; do
    if [[ -n "$candidate" && -x "$candidate" ]]; then
      printf '%s\n' "$candidate"
      return
    fi
  done
  fail 'Conda not found. Install Miniforge or set CONDA_EXE to the conda executable.'
}

install_dependencies() {
  local conda nvcc cuda_dir hf
  for command in git curl nvidia-smi; do
    command -v "$command" >/dev/null || fail "$command is required. See README.md."
  done
  nvidia-smi -L || fail 'No NVIDIA GPU is visible to the driver.'
  conda=$(find_conda)

  if [[ ! -d "$flash_repo" ]]; then
    mkdir -p "$(dirname -- "$flash_repo")"
    git clone --depth 1 https://github.com/Soul-AILab/SoulX-FlashHead.git "$flash_repo"
  fi
  [[ -f "$flash_repo/flash_head/configs/infer_params.yaml" ]] || fail "Invalid FlashHead directory: $flash_repo"

  if [[ ! -x "$flash_python" ]]; then
    "$conda" create -y --prefix "$flash_env" --override-channels -c conda-forge python=3.10 pip ffmpeg=7
  fi
  if [[ ! -x "$tts_python" ]]; then
    "$conda" create -y --prefix "$tts_env" --override-channels -c conda-forge python=3.12 pip sox
  fi

  "$flash_python" -m pip install --index-url "$torch_index" torch==2.7.1 torchvision==0.22.1 xformers==0.0.31
  "$flash_python" -m pip install -r "$project_dir/requirements-flash.txt" ninja packaging setuptools wheel
  "$tts_python" -m pip install --index-url "$torch_index" torch==2.7.1 torchaudio==2.7.1
  "$tts_python" -m pip install -r "$project_dir/requirements-tts.txt"

  CUDA_VISIBLE_DEVICES="${FLASHHEAD_GPU:-0}" "$flash_python" -c 'import torch; assert torch.cuda.is_available(), "FlashHead GPU unavailable"; print(torch.cuda.get_device_name(0))'
  if [[ "${QWEN_TTS_DEVICE:-cuda:0}" != cpu ]]; then
    CUDA_VISIBLE_DEVICES="${TTS_GPU:-0}" "$tts_python" -c 'import torch; assert torch.cuda.is_available(), "TTS GPU unavailable"'
  fi

  if ! "$flash_python" -c 'import torch, flash_attn' >/dev/null 2>&1; then
    if [[ -n "${FLASH_ATTN_WHEEL:-}" ]]; then
      "$flash_python" -m pip install "$FLASH_ATTN_WHEEL"
    else
      cuda_dir="${CUDA_HOME:-}"
      if [[ -z "$cuda_dir" ]]; then
        for nvcc in "$flash_env/bin/nvcc" /usr/local/cuda-12.8/bin/nvcc "$(type -P nvcc || true)"; do
          if [[ -x "$nvcc" ]]; then
            cuda_dir=$(dirname -- "$(dirname -- "$(readlink -f -- "$nvcc")")")
            break
          fi
        done
      fi
      if [[ -z "$cuda_dir" ]]; then
        "$conda" install -y --prefix "$flash_env" --override-channels \
          -c nvidia/label/cuda-12.8.1 -c conda-forge cuda-toolkit
        cuda_dir="$flash_env"
      fi
      [[ -x "$cuda_dir/bin/nvcc" ]] || fail "nvcc not found under CUDA_HOME: $cuda_dir"
      CUDA_HOME="$cuda_dir" PATH="$cuda_dir/bin:$flash_env/bin:$PATH" MAX_JOBS="${MAX_JOBS:-4}" \
        "$flash_python" -m pip install flash_attn==2.8.0.post2 --no-build-isolation
    fi
  fi
  "$flash_python" -c 'import torch, flash_attn, cv2, mediapipe'
  PATH="$tts_env/bin:$PATH" "$tts_python" -c 'from qwen_tts import Qwen3TTSModel'

  hf="$flash_env/bin/hf"
  [[ -x "$hf" ]] || hf="$flash_env/bin/huggingface-cli"
  "$hf" download Soul-AILab/SoulX-FlashHead-1_3B --include 'Model_Lite/*' 'VAE_LTX/*' --local-dir "$flash_weights"
  "$hf" download facebook/wav2vec2-base-960h --local-dir "$wav2vec_weights"
  if [[ -z "${QWEN_TTS_MODEL:-}" ]]; then
    "$hf" download "$qwen_id" --local-dir "$qwen_weights"
  fi
  printf '\nInstallation complete. Run: bash deploy-server.sh start\n'
}

service_pid() {
  local service=$1 python=$2 app=$3 pid
  [[ -r "$deploy_dir/$service.pid" ]] || return 1
  read -r pid < "$deploy_dir/$service.pid"
  [[ "$pid" =~ ^[1-9][0-9]*$ && -r "/proc/$pid/cmdline" ]] || return 1
  [[ "$(readlink -f -- "/proc/$pid/exe" 2>/dev/null)" == "$(readlink -f -- "$python")" ]] || return 1
  grep -zFxq -- "$app" "/proc/$pid/cmdline" || return 1
  printf '%s\n' "$pid"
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

health_host() {
  local host=$1
  [[ "$host" != 0.0.0.0 ]] || host=127.0.0.1
  [[ "$host" != :: ]] || host=::1
  [[ "$host" != *:* ]] || host="[$host]"
  printf '%s\n' "$host"
}

require_install() {
  [[ -x "$flash_python" && -x "$tts_python" ]] || fail '先执行: bash deploy-server.sh install'
  [[ -d "$flash_weights/Model_Lite" && -d "$flash_weights/VAE_LTX" && -d "$wav2vec_weights" ]] || fail '缺少 FlashHead 权重，请先 install。'
  if [[ -z "${QWEN_TTS_MODEL:-}" && ! -f "$qwen_weights/config.json" ]]; then
    fail '缺少 Qwen3-TTS 权重，请先 install。'
  fi
}

start_tts() {
  local tts_pid
  require_install
  if service_pid tts "$tts_python" avatar.tts_worker:app >/dev/null; then
    fail 'TTS 已在运行。先 stop-tts 或 status。'
  fi
  if curl --noproxy '*' --max-time 1 --silent "http://127.0.0.1:$tts_port/" >/dev/null; then
    fail "端口 $tts_port 已被占用。"
  fi
  nohup env PATH="$tts_env/bin:$PATH" CUDA_VISIBLE_DEVICES="${TTS_GPU:-0}" \
    QWEN_TTS_MODEL="$qwen_weights" QWEN_TTS_DEVICE="${QWEN_TTS_DEVICE:-cuda:0}" \
    QWEN_TTS_CHUNK_SIZE="${QWEN_TTS_CHUNK_SIZE:-8}" \
    "$tts_python" -m uvicorn avatar.tts_worker:app --host 127.0.0.1 --port "$tts_port" --workers 1 \
    > "$deploy_dir/tts.log" 2>&1 </dev/null 9>&- &
  tts_pid=$!
  printf '%s\n' "$tts_pid" > "$deploy_dir/tts.pid"
  if ! wait_ready "$tts_pid" "http://127.0.0.1:$tts_port/health" || ! service_pid tts "$tts_python" avatar.tts_worker:app >/dev/null; then
    kill "$tts_pid" 2>/dev/null || true
    fail "TTS 启动失败。见 $deploy_dir/tts.log"
  fi
  printf 'TTS ready  http://127.0.0.1:%s/health  log %s/tts.log\n' "$tts_port" "$deploy_dir"
}

start_avatar() {
  local web_pid check_host
  require_install
  if service_pid web "$flash_python" avatar.app:app >/dev/null; then
    fail '口播台已在运行。先 stop-avatar 或 status。'
  fi
  check_host=$(health_host "$web_host")
  if curl --noproxy '*' --max-time 1 --silent "http://$check_host:$web_port/" >/dev/null; then
    fail "端口 $web_port 已被占用。"
  fi
  if ! curl --noproxy '*' --max-time 2 --fail --silent "http://127.0.0.1:$tts_port/health" >/dev/null; then
    fail 'TTS 未就绪。先执行: bash deploy-server.sh start-tts'
  fi
  nohup env PATH="$flash_env/bin:$PATH" CUDA_VISIBLE_DEVICES="${FLASHHEAD_GPU:-0}" \
    FLASHHEAD_DIR="$flash_repo" FLASHHEAD_CKPT="$flash_weights" FLASHHEAD_WAV2VEC="$wav2vec_weights" \
    AVATAR_HOST="$web_host" AVATAR_PORT="$web_port" AVATAR_TTS_URL="http://127.0.0.1:$tts_port" \
    AVATAR_RTC_PUBLIC_IP="${AVATAR_RTC_PUBLIC_IP:-}" \
    AVATAR_RTC_UDP_PORT_MIN="${AVATAR_RTC_UDP_PORT_MIN:-50000}" \
    AVATAR_RTC_UDP_PORT_MAX="${AVATAR_RTC_UDP_PORT_MAX:-51000}" \
    no_proxy="127.0.0.1,localhost${no_proxy:+,$no_proxy}" \
    bash "$project_dir/scripts/run-avatar.sh" > "$deploy_dir/web.log" 2>&1 </dev/null 9>&- &
  web_pid=$!
  printf '%s\n' "$web_pid" > "$deploy_dir/web.pid"
  if ! wait_ready "$web_pid" "http://$check_host:$web_port/api/config" || ! service_pid web "$flash_python" avatar.app:app >/dev/null; then
    kill "$web_pid" 2>/dev/null || true
    fail "口播台启动失败。见 $deploy_dir/web.log"
  fi
  printf 'Avatar ready  http://%s:%s  log %s/web.log\n' "$check_host" "$web_port" "$deploy_dir"
}

start_services() {
  start_tts
  start_avatar
}

stop_named() {
  local service=$1 pid
  if pid=$(service_pid "$@"); then
    kill "$pid" 2>/dev/null || true
    printf '%s stopping (PID %s)\n' "$service" "$pid"
  else
    printf '%s stopped\n' "$service"
  fi
}

status_named() {
  local service=$1 pid
  if pid=$(service_pid "$@"); then
    printf '%s running (PID %s)\n' "$service" "$pid"
  else
    printf '%s stopped\n' "$service"
  fi
}

cd -- "$project_dir"
action="${1:-}"
case "$action" in
  install|start|start-tts|start-avatar|stop|stop-tts|stop-avatar|status)
    mkdir -p "$deploy_dir"
    exec 9>"$deploy_dir/command.lock"
    flock -n 9 || fail 'Another deployment command is running.'
    ;;
  *)
    printf 'Usage: bash deploy-server.sh {install|start|start-tts|start-avatar|stop|stop-tts|stop-avatar|status}\n' >&2
    exit 2
    ;;
esac

case "$action" in
  install)
    if service_pid tts "$tts_python" avatar.tts_worker:app >/dev/null || service_pid web "$flash_python" avatar.app:app >/dev/null; then
      fail 'Stop the services before installing dependencies.'
    fi
    install_dependencies
    ;;
  start) start_services ;;
  start-tts) start_tts ;;
  start-avatar) start_avatar ;;
  stop)
    stop_named web "$flash_python" avatar.app:app
    stop_named tts "$tts_python" avatar.tts_worker:app
    ;;
  stop-tts) stop_named tts "$tts_python" avatar.tts_worker:app ;;
  stop-avatar) stop_named web "$flash_python" avatar.app:app ;;
  status)
    status_named web "$flash_python" avatar.app:app
    status_named tts "$tts_python" avatar.tts_worker:app
    ;;
esac
