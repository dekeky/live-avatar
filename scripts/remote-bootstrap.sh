#!/usr/bin/env bash
set -euo pipefail

export PATH="/usr/local/miniconda3/bin:$PATH"
export HOME="/root"
unset HF_ENDPOINT HF_HUB_OFFLINE PIP_INDEX_URL PIP_EXTRA_INDEX_URL
export PYTHONUNBUFFERED=1
export CUDA_HOME="${CUDA_HOME:-/usr/local/cuda-12.8}"
export PATH="$CUDA_HOME/bin:$PATH"

APP_DIR="/opt/gpt-human"
MODEL_DIR="/opt/gpt-human/models"
LOG_DIR="$APP_DIR/logs"
FLASH_ENV="/usr/local/miniconda3/envs/avatar-flash"
TTS_ENV="/usr/local/miniconda3/envs/py312"
TTS_MODEL="/model/ModelScope/Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice"

mkdir -p "$LOG_DIR" "$MODEL_DIR"
cd "$APP_DIR"

log() { echo "[$(date '+%F %T')] $*"; }

log "Installing system packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y --no-install-recommends \
  git-lfs sox ffmpeg libglib2.0-0 libsm6 libxext6 libxrender1 libgl1

if [[ ! -x "$FLASH_ENV/bin/python" ]]; then
  log "Creating conda env avatar-flash (Python 3.10)"
  conda create -y -n avatar-flash python=3.10 pip
fi
[[ -x "$TTS_ENV/bin/python" ]] || { log "Missing existing py312 env"; exit 1; }

if ! "$FLASH_ENV/bin/python" -c "import torch; assert torch.__version__.startswith('2.7.1') and torch.cuda.is_available()" >/dev/null 2>&1; then
  log "Installing PyTorch 2.7.1+cu128 into avatar-flash"
  "$FLASH_ENV/bin/python" -m pip install -U pip setuptools wheel
  "$FLASH_ENV/bin/python" -m pip install torch==2.7.1 torchvision==0.22.1 xformers==0.0.31 \
    --index-url https://download.pytorch.org/whl/cu128
else
  log "avatar-flash already has CUDA PyTorch"
fi

log "Verifying GPUs"
"$FLASH_ENV/bin/python" -c "import torch; print('flash', torch.__version__, torch.cuda.get_device_name(0), 'bf16', torch.cuda.is_bf16_supported())"
"$TTS_ENV/bin/python" -c "import torch; print('tts', torch.__version__, torch.cuda.get_device_name(0))"

log "Installing FlashHead Python packages"
"$FLASH_ENV/bin/python" -m pip install -r "$APP_DIR/requirements-flash.txt"

if "$FLASH_ENV/bin/python" -c "import flash_attn" >/dev/null 2>&1; then
  log "FlashAttention already installed"
else
  log "Skipping FlashAttention download from GitHub; using SDPA on RTX 4090"
fi

log "Installing TTS Python packages into existing py312"
"$TTS_ENV/bin/python" -m pip install -r "$APP_DIR/requirements-tts.txt"

[[ -f "$APP_DIR/vendor/SoulX-FlashHead/flash_head/configs/infer_params.yaml" ]] || {
  log "SoulX-FlashHead missing under vendor/"
  exit 1
}

"$FLASH_ENV/bin/python" "$APP_DIR/scripts/prepare-flashhead.py" "$APP_DIR/vendor/SoulX-FlashHead"

log "Downloading FlashHead weights"
"$FLASH_ENV/bin/python" -m pip install "huggingface_hub[cli]>=0.34,<1"
export HF_HUB_ENABLE_HF_TRANSFER=0
hf_bin="$FLASH_ENV/bin/hf"
[[ -x "$hf_bin" ]] || hf_bin="$FLASH_ENV/bin/huggingface-cli"
if [[ ! -f "$MODEL_DIR/SoulX-FlashHead-1_3B/Model_Lite/diffusion_pytorch_model.safetensors" || ! -f "$MODEL_DIR/SoulX-FlashHead-1_3B/VAE_LTX/diffusion_pytorch_model.safetensors" ]]; then
  "$hf_bin" download Soul-AILab/SoulX-FlashHead-1_3B \
    --include "Model_Lite/*" "VAE_LTX/*" \
    --local-dir "$MODEL_DIR/SoulX-FlashHead-1_3B"
fi
if [[ ! -f "$MODEL_DIR/wav2vec2-base-960h/config.json" ]]; then
  "$hf_bin" download facebook/wav2vec2-base-960h \
    --local-dir "$MODEL_DIR/wav2vec2-base-960h"
fi
[[ -f "$TTS_MODEL/model.safetensors" ]] || { log "Qwen3-TTS weights missing at $TTS_MODEL"; exit 1; }

cat > "$APP_DIR/.env" <<EOF
FLASHHEAD_DIR=$APP_DIR/vendor/SoulX-FlashHead
FLASHHEAD_CKPT=$MODEL_DIR/SoulX-FlashHead-1_3B
FLASHHEAD_WAV2VEC=$MODEL_DIR/wav2vec2-base-960h
QWEN_TTS_MODEL=$TTS_MODEL
QWEN_TTS_DEVICE=cuda:0
QWEN_TTS_ATTENTION=sdpa
AVATAR_TTS_URL=http://127.0.0.1:8021
AVATAR_HOST=0.0.0.0
AVATAR_PORT=8000
AVATAR_MODE=flashhead
HF_ENDPOINT=
FLASH_PY=$FLASH_ENV/bin/python
TTS_PY=$TTS_ENV/bin/python
EOF

log "Starting services"
bash "$APP_DIR/scripts/start-gpu-services.sh"
log "Bootstrap finished"
