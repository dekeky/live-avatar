# 数字人口播台

输入短句或长文，也可以导入 UTF-8 编码的 TXT。选择音色、语言和参考头像后，服务将文本交给本地 Qwen3-TTS 合成，再用 SoulX-FlashHead Lite 生成口型和视频帧。浏览器通过 WebRTC 接收并播放音视频。

## 用 GPU 启动实际推理

使用 Linux 或 WSL2。先确认 `nvidia-smi -L` 能列出 GPU，并且已安装 Conda。Ubuntu 或 Debian 上可用以下命令安装缺少的系统依赖。

```bash
apt-get update
apt-get install -y git curl unzip build-essential libgl1 libglib2.0-0 util-linux
```

在项目目录执行以下命令。脚本会创建两个独立 Conda 环境，安装依赖并下载 FlashHead Lite、wav2vec2 和 Qwen3-TTS 权重。FlashAttention 需要编译且系统缺少 `nvcc` 时，脚本会通过 Conda 安装 CUDA 12.8 工具链。已有工具链可设置 `CUDA_HOME`，已有匹配的 FlashAttention wheel 可设置 `FLASH_ATTN_WHEEL`。

```bash
bash deploy-server.sh install
bash deploy-server.sh start
bash deploy-server.sh status
```

单卡默认两套模型共用 GPU 0。双卡分别运行时，安装和启动命令都可加前缀 `FLASHHEAD_GPU=0 TTS_GPU=1`。默认网页端口为 `8000`，TTS 端口为 `8021`，两者均监听 `127.0.0.1`。日志在 `.deploy/web.log` 和 `.deploy/tts.log`，停止命令为 `bash deploy-server.sh stop`。`start` 依次等待语音、视频模型加载和预热完成，才报告服务就绪。

在同一台机器的浏览器打开 [http://127.0.0.1:8000](http://127.0.0.1:8000)，输入一段短文并点击「开始口播」。远程部署的网络配置见下文。

没有 Conda 时可以先安装 [Miniforge](https://github.com/conda-forge/miniforge)。

## 手动安装与启动

以下命令在项目目录下执行。FlashHead 和 Qwen3-TTS 使用独立环境，默认通过本机回环地址通信。

### 1. 安装 FlashHead 和 Web 服务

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

`requirements-flash.txt` 安装单卡推理所需的依赖，MediaPipe 0.10.9 搭配 NumPy 1.x 和 OpenCV 4.11。`hf` 由 `huggingface_hub` 提供。若当前版本提供的是 `huggingface-cli`，将上述两条命令的 `hf` 换成 `huggingface-cli`。

### 2. 启动 Qwen3-TTS

在第一个终端执行。启动时默认从 Hugging Face 获取 `Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice`，将权重加载到 GPU 并合成一句短语预热。已下载权重时，设置 `QWEN_TTS_MODEL` 指向本地目录。等 `/health` 返回就绪后再启动网页服务。

```bash
conda create -y -n avatar-tts python=3.12
conda activate avatar-tts
python -m pip install torch==2.7.1 torchaudio==2.7.1 --index-url https://download.pytorch.org/whl/cu128
python -m pip install -r requirements-tts.txt
conda install -y -c conda-forge sox

CUDA_VISIBLE_DEVICES=0 python -m uvicorn avatar.tts_worker:app --host 127.0.0.1 --port 8021 --workers 1
```

### 3. 启动网页并口播

在第二个终端执行，然后在 Chrome 或 Edge 打开 [http://127.0.0.1:8000](http://127.0.0.1:8000)。远程 GPU 服务需要配置 WebRTC 的媒体连通性。

```bash
conda activate avatar-flash
CUDA_VISIBLE_DEVICES=0 bash scripts/run-avatar.sh
```

默认两套模型共用 GPU 0。双卡机器可以将上一步 TTS 的 `CUDA_VISIBLE_DEVICES` 改为 `1`，FlashHead 保持 `0`。FlashHead 在网页服务启动时加载权重，并使用默认头像渲染一批预热帧。默认头像为上游样例 `examples/girl.png`，也可以通过 `FLASHHEAD_PORTRAIT` 指定。上传的头像会在对应口播任务开始时编码。

| 环境变量 | 默认值或用途 |
| --- | --- |
| `FLASHHEAD_DIR` | 项目中的 `vendor/SoulX-FlashHead` |
| `FLASHHEAD_CKPT` | 项目中的 `models/SoulX-FlashHead-1_3B` |
| `FLASHHEAD_WAV2VEC` | 项目中的 `models/wav2vec2-base-960h` |
| `FLASHHEAD_PORTRAIT` | 上游仓库中的 `examples/girl.png` |
| `QWEN_TTS_MODEL` | `Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice` 或本地模型目录 |
| `QWEN_TTS_DEVICE` | `cuda:0`，相对于 TTS 进程可见的设备 |
| `QWEN_TTS_CHUNK_SIZE` | 流式 codec 步数，默认 `8`（约 0.67 秒一包） |
| `AVATAR_TTS_URL` | `http://127.0.0.1:8021` |
| `AVATAR_HOST`、`AVATAR_PORT` | `127.0.0.1`、`8000` |
| `AVATAR_STARTUP_TIMEOUT` | 启动脚本等待每个服务就绪的秒数，默认 `300` |
| `AVATAR_RTC_STUN_URL` | 可选。双方用于发现公网地址的 `stun:` 地址 |
| `AVATAR_RTC_UDP_PORT_MIN`、`AVATAR_RTC_UDP_PORT_MAX` | 服务端 ICE 绑定的 UDP 范围，默认 `50000`–`51000`，在范围内随机选空闲端口 |
| `AVATAR_RTC_TURN_URL` | 可选。服务端使用的 `turn:` 或 `turns:` 中继地址 |
| `AVATAR_RTC_TURN_USERNAME`、`AVATAR_RTC_TURN_CREDENTIAL` | 服务端连接 TURN 所需的用户名和凭据 |

自定义模型、权重和头像目录时请使用绝对路径。运行脚本会进入 FlashHead 仓库目录，因为上游推理模块从当前目录读取配置。

## 云服务器更新与网络配置

已部署的实例可以覆盖本包中的 `avatar/`、`web/` 和对应的启动脚本，然后重启 TTS 和网页服务。若服务器尚未安装 WebRTC 依赖，请在网页服务的 Python 环境安装以下依赖。

```bash
python -m pip install 'aiortc>=1.14,<2'
```

- 网页及 WebSocket 信令通过 TCP 8000 或原有反向代理访问。直接对外提供网页时，可将 `AVATAR_HOST` 设为 `0.0.0.0`。
- WebRTC 直连在 `AVATAR_RTC_UDP_PORT_MIN`–`AVATAR_RTC_UDP_PORT_MAX`（默认 UDP `50000`–`51000`）内随机绑定一个空闲端口。请在安全组和端口映射中放行该范围的 **UDP**。网页端口转发只覆盖网页和信令。
- 服务器或浏览器经过 NAT 时，可配置 `AVATAR_RTC_STUN_URL`。国内机器可用 `stun:stun.miwifi.com:3478`；`stun.l.google.com` 常不可达。如果直连 UDP 受限，配置可达的 TURN 中继，并将服务端 TURN 凭据通过环境变量传入。使用 `scripts/start-gpu-services.sh` 的实例可写入原有 `.env`。

## 在 CPU 上验证前端与推送

此模式使用测试音与示意画面，可验证输入、头像上传、播放、停止和重新开始。需要 Python 3.10 或以上版本。

```bash
python -m pip install -r requirements.txt
AVATAR_MODE=demo python -m uvicorn avatar.app:app --host 127.0.0.1 --port 8000 --ws websockets --ws-max-size 6291456
```

在 PowerShell 中先运行 `$env:AVATAR_MODE = 'demo'`，再单独执行上面的 `python -m uvicorn ...`。

## 流式播放方式

- Qwen3-TTS 通过 `generate_custom_voice` 返回一整段 WAV。长文首段优先在 48 字符内的句尾或分句标点处分段，加快第一段音频返回。当前语音段驱动视频生成时，提前合成下一段。视频端维护连续的历史音频窗口，跨文稿分段沿用同一人物状态。
- 服务将语音重采样到 FlashHead 配置的采样率，只保留与新增音频对应的画面。音轨按 20 毫秒出包，视频按模型帧率出帧，两条轨道共享同一媒体时间轴。
- 浏览器通过 `/ws/speak` 发送 WebRTC offer、文稿和可选头像，并接收 answer、状态和进度。媒体由 WebRTC 音轨和视频轨发送，由网页原生视频播放器播放。
- 服务先缓存至少 1 秒已生成的音视频，再同步播放。播放中耗尽缓冲时，服务保留末帧并发送静音，重新攒够 1 秒再续播。生成已经结束时，短于 1 秒的剩余音视频直接播放。浏览器可以随时停止，服务在当前模型调用返回后释放任务。
- TTS 日志记录每段的合成耗时、音频时长与实时系数（RTF）。RTF 大于 1 表示合成比播放慢。网页服务日志记录慢于实时的整批视频渲染，以及 WebRTC 缓冲耗尽的位置。

[SoulX-FlashHead](https://github.com/Soul-AILab/SoulX-FlashHead) · [Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS)
