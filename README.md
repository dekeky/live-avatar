# 数字人实时口播

本地把「文稿 → 语音 → 贴头口型视频 → 浏览器播放」串成一条实时口播链路。贴头只生成头部口型，再贴回角色身体画面，不必全身推理。

---

## 1. 系统定位

这是一条跑在 GPU 服务器上的**实时数字人口播**链路：给文稿或 Agent 回复，本地合成语音，再生成对口型画面，最后在浏览器里**口播出来**。重点不是聊天本身，而是把文字变成「看得见、听得见」的数字人播报。

**相对常见方案，当前优势：**

1. **贴头不全身**：只推理头部口型，再贴回角色身体视频，算力更省、延迟更低，形象还能复用已有 idle/work 素材
2. **端到端实时**：TTS 流式出声 + FlashHead 贴头 + WebRTC 边播，不用先渲完整段再看
3. **本地可控**：语音与口型模型都在本机，不依赖云端数字人 SaaS
4. **入口灵活**：网页 Studio 手动口播，或浏览器扩展把 ChatGPT / DeepSeek 等回复自动念出来

默认跑完整贴头（`AVATAR_MODE=flashhead`）。也可 `demo` 空跑验页面，或 `voice` 只播真语音、跳过贴头。

---

## 2. 有哪些功能

1. **网页口播**：建 WebRTC 预览 → 发文稿 → 流式 TTS + 贴头 → 音视频同步播出
2. **角色形象**：上传 idle / work 视频，框选头部，口播时把生成头贴回身体循环画面
3. **多音色多语言**：本地 Qwen3-TTS；音色如 Vivian、Serena、Uncle_Fu 等；语言含中英日韩等（`Auto` 可自动）
4. **浏览器扩展**：在对话页挂悬浮数字人，监听助手新回复并排队口播（ChatGPT / DeepSeek / FinClaw）
5. **Agent 协议**：WebSocket + WebRTC，可编程接入（`/ws/session`、`/ws/agent-session`）
6. **轻量模式**：`demo` 不需 GPU 模型；`voice` 只要 TTS，画面用角色循环帧

---

## 3. 用了什么模型

| 环节 | 模型 | 说明 |
| --- | --- | --- |
| 贴头口型 | **SoulX-FlashHead Lite**（1.3B） | 按音频生成头部帧 |
| 音频特征 | **facebook/wav2vec2-base-960h** | FlashHead 配套 |
| 语音合成 | **Qwen3-TTS-12Hz-0.6B-CustomVoice** | 本机 faster-qwen3-tts worker 流式出声 |

上游：[SoulX-FlashHead](https://github.com/Soul-AILab/SoulX-FlashHead) · [Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS)

---

## 4. 部署依赖什么机器

**正式贴头 + TTS 需要：**

1. **NVIDIA GPU**：单卡 **RTX 4090** 即可（贴头与 TTS 默认同卡）；驱动可用，`nvidia-smi` 能列出卡。双卡可拆开：`FLASHHEAD_GPU=0 TTS_GPU=1`
2. **Linux / bash**（也可用 WSL2 尝试）；需要 `git`、`curl`、**Conda**（如 [Miniforge](https://github.com/conda-forge/miniforge)）
3. 建议预装系统库（Ubuntu/Debian 示例）：

```bash
apt-get update
apt-get install -y unzip build-essential libgl1 libglib2.0-0 util-linux
```

4. **网络**：本机浏览器用 `127.0.0.1` 即可；外网浏览器要设公网 IP，并放行 **UDP 50000–51000**（WebRTC 媒体），不只开网页端口

**只想先看页面**：普通机器可跑 `AVATAR_MODE=demo`，不装 FlashHead / TTS 权重。

---

## 5. 快速入门

### 5.1 一键部署（推荐）

在项目根目录：

```bash
bash deploy-server.sh install   # 建环境、装依赖、下模型（首次较久）
bash deploy-server.sh start     # 起 TTS(:8021) + 网页(:8000)
bash deploy-server.sh status
```

浏览器打开 [http://127.0.0.1:8000](http://127.0.0.1:8000)。停服务：`bash deploy-server.sh stop`。日志在 `.deploy/tts.log`、`.deploy/web.log`。

### 5.2 第一次口播

1. 打开 [http://127.0.0.1:8000/characters](http://127.0.0.1:8000/characters)
2. 新建角色，上传 idle、work 视频（mp4 / webm / mov，单文件 ≤ 80 MB）
3. 在肖像上**框选头部**并保存
4. 回 Studio：选角色 → 建预览 → 输入文稿 → 口播

没选角色也能直接用默认肖像出头；选了角色但没框头，预览可以，口播会被拒绝。

### 5.3 浏览器扩展（可选）

1. 打开 `/static/agent-avatar/index.html`，按页内说明安装扩展
2. 在 `/characters` 准备好已框头的形象
3. 扩展管理页选音色与形象，对目标站点启用
4. 打开对应对话页，助手新回复会自动排队口播

自建服务时需改扩展里的服务地址并重新打包（见仓库 `browser-extension/`）。

### 5.4 本机 demo（无 GPU 模型）

```bash
python -m pip install -r requirements.txt
AVATAR_MODE=demo python -m uvicorn avatar.app:app --host 127.0.0.1 --port 8000 --ws websockets --ws-max-size 6291456
```

PowerShell：`$env:AVATAR_MODE = 'demo'` 后再跑 uvicorn。

---

## 6. 常用环境变量

复制 `.env.example` 为 `.env`，路径建议写绝对路径。

| 变量 | 用途 |
| --- | --- |
| `FLASHHEAD_CKPT` / `FLASHHEAD_WAV2VEC` | FlashHead 与 wav2vec2 权重目录 |
| `QWEN_TTS_MODEL` | TTS 权重（HF id 或本地目录） |
| `FLASHHEAD_GPU` / `TTS_GPU` | 各用哪张卡，默认都是 `0` |
| `AVATAR_HOST` / `AVATAR_PORT` | 网页监听，默认 `127.0.0.1:8000`；对外可改 `0.0.0.0` |
| `AVATAR_TTS_URL` | TTS 地址，默认 `http://127.0.0.1:8021` |
| `AVATAR_RTC_PUBLIC_IP` | 外网浏览器必填：服务器公网 IP |
| `AVATAR_RTC_UDP_PORT_MIN` / `MAX` | WebRTC UDP 端口范围，默认 `50000`–`51000` |
| `AVATAR_MODE` | `flashhead`（默认）/ `demo` / `voice`；经 `scripts/run-avatar.sh` 启动会强制为 `flashhead` |

---

## 7. 已知注意点

1. 扩展信令写的是 `/ws/agent-avatar`，后端实际是 `/ws/agent-session`，对外部署通常要靠反向代理对齐
2. 仓库内扩展默认指向示例主机，自建需改地址后重新 `python scripts/build-agent-avatar-extension.py web/agent-avatar/build`
3. 当前 WebRTC 未内置 STUN/TURN，依赖公网可达 + UDP 直连
