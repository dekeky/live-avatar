# 实时数字人口播台

本地 GPU 上的实时数字人口播：Qwen3-TTS 合成语音，SoulX-FlashHead Lite 生成口型，浏览器用 WebRTC 收实时音视频。形象在「形象管理」里上传静态/动态视频并框选头部；先点击预览建立实时连接，再开始口播。

两个进程，不要合成一个：

| 进程 | 入口 | 端口 | 作用 |
| --- | --- | --- | --- |
| TTS | `avatar.tts_worker:app` | `127.0.0.1:8021` | 语音合成 |
| 口播台 | `avatar.app:app` | 默认 `8000` | 网页、形象库、WebRTC 推流 |

## 环境

Linux 或 WSL2，能跑 `nvidia-smi -L`，已装 Conda（可用 [Miniforge](https://github.com/conda-forge/miniforge)）。

```bash
sudo apt-get update
sudo apt-get install -y git curl build-essential libgl1 libglib2.0-0 util-linux
```

## 安装依赖和权重

在项目根目录：

```bash
bash deploy-server.sh install
```

会创建两个独立 Conda 前缀（`.deploy/flash`、`.deploy/tts`），安装 PyTorch CUDA 12.8 依赖，并下载 FlashHead Lite、wav2vec2、Qwen3-TTS。缺 `nvcc` 时会尝试用 Conda 装 CUDA 12.8 工具链以编译 FlashAttention。已有工具链设 `CUDA_HOME`；已有匹配 wheel 设 `FLASH_ATTN_WHEEL`。

手动分环境安装见文末。

## 启动 / 停止（按进程）

```bash
cp .env.example .env   # 按需改 GPU、公网 IP
bash deploy-server.sh start-tts      # 只起语音
bash deploy-server.sh start-avatar   # 只起口播台（TTS 必须已健康）
bash deploy-server.sh start          # 两个都起：先 TTS，健康后再起口播台
bash deploy-server.sh status
bash deploy-server.sh stop-avatar    # 只停口播台
bash deploy-server.sh stop-tts
bash deploy-server.sh stop           # 两个都停
```

`start` 只是编排，不会把两套依赖装进同一个 Python。TTS 用 `.deploy/tts`（Python 3.12），口播台用 `.deploy/flash`（Python 3.10），各起一个后台进程；口播台通过 `http://127.0.0.1:8021` 调 TTS。

日志在 `.deploy/tts.log`、`.deploy/web.log`。本机浏览 [http://127.0.0.1:8000](http://127.0.0.1:8000)：点实时预览建立连接，再点开始口播。

单卡默认两进程共用 GPU 0。双卡：`FLASHHEAD_GPU=0 TTS_GPU=1 bash deploy-server.sh start`。

## 云服务器 / WebRTC

网页和信令走 TCP（`AVATAR_HOST=0.0.0.0`、`AVATAR_PORT=8000`）。媒体走 **UDP `50000`–`51000`**，安全组要放行该范围，不能只开 8000。

浏览器不在本机时，在 `.env` 写服务器公网 IP：

```bash
AVATAR_RTC_PUBLIC_IP=你的公网IP
```

## CPU 演示（不装模型）

验证网页、文稿、预览连接，不跑真实口型。

```bash
python -m pip install -r requirements.txt
AVATAR_MODE=demo python -m uvicorn avatar.app:app --host 127.0.0.1 --port 8000 --ws websockets --ws-max-size 6291456
```

PowerShell：`$env:AVATAR_MODE = 'demo'`，再执行上面的 `python -m uvicorn ...`。

## 环境变量

见 `.env.example`。常用项：`AVATAR_HOST` / `AVATAR_PORT`、`AVATAR_TTS_URL`、`QWEN_TTS_MODEL`、`FLASHHEAD_*`、`AVATAR_RTC_PUBLIC_IP`、`AVATAR_RTC_UDP_PORT_MIN` / `MAX`。

不要提交 `.env`、权重 `models/`、上游仓库 `vendor/`。

## 手动安装（可选）

### 1. FlashHead + 网页

```bash
git clone https://github.com/Soul-AILab/SoulX-FlashHead.git vendor/SoulX-FlashHead
conda create -y -n avatar-flash python=3.10
conda activate avatar-flash
python -m pip install torch==2.7.1 torchvision==0.22.1 xformers==0.0.31 --index-url https://download.pytorch.org/whl/cu128
python -m pip install -r requirements-flash.txt
python -m pip install ninja packaging
MAX_JOBS=4 python -m pip install flash_attn==2.8.0.post2 --no-build-isolation
conda install -y -c conda-forge 'ffmpeg=7'
hf download Soul-AILab/SoulX-FlashHead-1_3B --include 'Model_Lite/*' 'VAE_LTX/*' --local-dir models/SoulX-FlashHead-1_3B
hf download facebook/wav2vec2-base-960h --local-dir models/wav2vec2-base-960h
```

没有 `hf` 时用 `huggingface-cli`。

### 2. TTS

```bash
conda create -y -n avatar-tts python=3.12
conda activate avatar-tts
python -m pip install torch==2.7.1 torchaudio==2.7.1 --index-url https://download.pytorch.org/whl/cu128
python -m pip install -r requirements-tts.txt
conda install -y -c conda-forge sox
CUDA_VISIBLE_DEVICES=0 python -m uvicorn avatar.tts_worker:app --host 127.0.0.1 --port 8021 --workers 1
```

### 3. 口播台

另开终端，等 TTS `/health` 就绪后：

```bash
conda activate avatar-flash
CUDA_VISIBLE_DEVICES=0 bash scripts/run-avatar.sh
```

[SoulX-FlashHead](https://github.com/Soul-AILab/SoulX-FlashHead) · [Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS)
