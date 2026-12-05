# 数字人实时口播

> 本仓库把「文本 → 本地 TTS → 贴头口型视频 → WebRTC 播放」串成一条可在 GPU 服务器上跑的实时口播链路；贴头指 FlashHead 只生成头部口型帧，再贴回角色身体画面，而不是全身生成。

## 概览

系统默认以 `AVATAR_MODE=flashhead` 运行（`scripts/run-avatar.sh:13`、`avatar/app.py:45-49`）：网页进程加载 SoulX-FlashHead Lite；非 demo 时网页侧经 `LocalQwen` 用本机 HTTP 调用 TTS worker 做 Qwen3-TTS 流式合成（`avatar/engine.py:128-148`）。浏览器或 Agent 扩展先经 `run_preview_session` 建立 WebRTC 预览（`avatar/app.py:389-524`），再按段发送文稿；口播合成在 `Studio.speak`（`avatar/app.py:88-198`），媒体由 `RtcMedia` 推流（`avatar/rtc.py:111-149`）。

没有角色 crop 时，口播只播 FlashHead 输出的头像画面；选定已框头形象后，才会走贴头合成（`avatar/app.py:363-383`、`avatar/app.py:127-131`）。

## 贴头如何工作

贴头把「口型」与「身体」拆开，是为了复用角色已有的 idle/work 视频，而不必对全身做扩散推理。

1. **形象资产**：每个角色保存未工作 idle 视频、工作时 work 视频，以及从 work 抽的静帧 `portrait`（`avatar/characters.py:62-78`、`avatar/characters.py:200-204`）。创建时需上传两段视频（`VIDEO_SUFFIXES` 含 `.mp4` / `.webm` / `.mov` / `.m4v`，最大 80 MB）（`avatar/characters.py:17`、`avatar/characters.py:224-228`、`avatar/protocol.py:6`）。注意：校验失败时的提示文案只写「MP4、WebM 或 MOV」，未提及 `.m4v`（`avatar/characters.py:227`）。
2. **框选头部**：在 portrait 上框选头区，写出 `head.jpg`（512×512）并记下 crop 坐标（`avatar/characters.py:116-131`、`avatar/composite.py:40-44`）。**已选角色**但尚未框头时，WebRTC 预览仍可建立，但 speak 会被拒绝；未选角色（`character_id` 为空）不要求 crop，直接用默认/上传肖像出头（`avatar/app.py:411-453`、`avatar/app.py:479-480`、`avatar/app.py:385-386`）。
3. **FlashHead 出头**：以 `head.jpg`（或默认肖像）为条件图，按音频窗口调用 Lite 管线生成头部帧（`avatar/engine.py:208-230`、`avatar/engine.py:187-188`）。
4. **贴回身体**：从 work 视频抽出与 portrait 同尺寸的循环帧（`body.npy` 缓存），用 `paste_heads` 把头部帧羽化贴进 crop 框（`avatar/characters.py:133-149`、`avatar/composite.py:77-92`、`avatar/app.py:127-131`）。idle 视频用于预览待机循环（`avatar/app.py:371`、`avatar/characters.py:151-152`）。

`deploy-server.sh start` 要求 FlashHead 权重目录（`FLASHHEAD_CKPT`）下已有 `Model_Lite` 与 `VAE_LTX`，并另有独立的 wav2vec2 目录（`FLASHHEAD_WAV2VEC`）（`deploy-server.sh:11-12`、`deploy-server.sh:126`）。`FlashHead.load` 本身只校验这两处路径是目录，并要求从 SoulX-FlashHead 仓库目录启动（上游从当前目录读配置）（`avatar/engine.py:168-178`、`scripts/run-avatar.sh:11-16`）。权重由 install 阶段分别下载 `Model_Lite/*`、`VAE_LTX/*` 与 wav2vec2（`deploy-server.sh:93-94`）。

## 支持的 TTS

实际接入的是本地 **faster-qwen3-tts** worker，加载权重默认 `Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice`（或 `QWEN_TTS_MODEL` 指向的本地目录），通过 `generate_custom_voice_streaming` 流式出 PCM（`avatar/tts_worker.py:23-40`、`avatar/tts_worker.py:48-53`）。网页侧经 `AVATAR_TTS_URL`（默认 `http://127.0.0.1:8021`）调用 `POST /synthesize`（`avatar/engine.py:129-135`）。

协议层允许的音色与语言（`avatar/protocol.py:9-12`）：

| 类别 | 取值 |
| --- | --- |
| `SPEAKERS` | `Vivian`, `Serena`, `Uncle_Fu`, `Dylan`, `Eric`, `Ryan`, `Aiden`, `Ono_Anna`, `Sohee` |
| `LANGUAGES` | `Auto`, `Chinese`, `English`, `Japanese`, `Korean`, `German`, `French`, `Russian`, `Portuguese`, `Spanish`, `Italian` |

长文先按 `split_script` 分段：仅当全文（剩余文本）长度 ≥ `first_limit + 12`（即 ≥ 60 字符）时，才尝试在约 48 字窗口内找句读作首段；其后默认约 96 字一段，以缩短首包音频等待（`avatar/protocol.py:62-100`、`avatar/protocol.py:79`）。健康检查为 TTS 的 `GET /health`（`avatar/tts_worker.py:99-104`）；网页进程没有 `/health`。

浏览器扩展管理页目前只列出 `Serena` / `Vivian` / `Uncle_Fu` 供选择（`browser-extension/voices.js:1-7`）；服务端仍接受完整 `SPEAKERS` 列表。

## 支持的贴头 / 数字人模型

视频推理侧固定为 **SoulX-FlashHead Lite**（`model_type='lite'`）+ **facebook/wav2vec2-base-960h**（`avatar/engine.py:187-188`、`deploy-server.sh:93-94`）。默认参考肖像为上游 `examples/girl.png`，可用 `FLASHHEAD_PORTRAIT` 覆盖（`avatar/engine.py:170`）。

角色目录默认在 `data/characters`（`AVATAR_CHARACTER_ROOT` 可改）（`avatar/characters.py:20-21`）。管理页：`/characters`（`avatar/app.py:251-253`）。

## 端到端口播流程

会话故意拆成「先建媒体、再说话」两步：WebRTC ICE 与 idle 预览可以和后续合成并行准备，避免把 offer 与整段文稿绑在同一次请求里。三条 WebSocket 路径（`/ws/session`、`/ws/agent-session`、`/ws/speak`）共用 `run_preview_session`，差别只在客户端连哪条 URL（`avatar/app.py:526-534`）。Studio / 预览组件默认连 `/ws/session`（`web/media/preview-session.js:52-59`）。若请求带了 `Origin` 且与 `Host` 不一致，会话会以代码 1008 关闭（`avatar/app.py:390-393`）。

1. **建连**：客户端发 `SessionOffer`（`type: offer` + SDP，可选 `character_id` / `desktop_token`）。服务端校验音视频 transceiver、回 `answer`，等 ICE 连上后由 `run_preview_session` 调用 `begin_preview`（`avatar/app.py:453`）；`begin_preview` 内发送 `meta` 与 `status.stage === preview` 并开始 idle 循环（`avatar/app.py:80-86`、`avatar/protocol.py:38-44`）。可选的 `desktop_token` 会把视频帧旁路给桌面叠加（见下），不改变口播主路径（`avatar/app.py:414-416`）。已选角色但未 crop 时，预览可以成功，口播阶段才会因缺少头部框被拒绝（`avatar/app.py:479-480`）。
2. **口播**：客户端再发 `SpeakCommand`（`type: speak` + `SpeechRequest`）。服务端用 `Studio.lock` 与单线程 `ThreadPoolExecutor` 串行推理，避免多路 FlashHead 抢同一 GPU 管线（`avatar/protocol.py:47-51`、`avatar/app.py:50-51`、`avatar/app.py:471-488`）。
3. **合成与贴头**：TTS 流式返回后重采样到 FlashHead 采样率，按 `chunk_samples` 切块；有 paste 时每块 `paste_heads`（`avatar/app.py:143-160`、`avatar/app.py:118-131`）。
4. **播出**：`RtcMedia` 在 live 路径上先攒够约 1 秒采样再开播（`avatar/rtc.py:283-287`）。音轨按 20 ms 分包（采样率须能被 50 整除），与视频帧共用同一媒体时钟（`avatar/rtc.py:141-148`）。欠载时重新进入缓冲并打日志（`avatar/rtc.py:358-360`）。

桌面叠加（次要）：Studio 可在 offer 里带 `desktop_token`；桌面端通过 `POST /api/desktop` 查询/关闭，经 `Authorization: Bearer <token>` 连 `/ws/desktop` 收 JPEG 帧。细节见 `avatar/desktop.py`（`avatar/desktop.py:80-88`、`avatar/desktop.py:105-116`）。

## 部署（GPU 服务器）

真实贴头与 TTS 需要 NVIDIA GPU、驱动可见：`deploy-server.sh install` 要求本机有 `git`、`curl`、`nvidia-smi`，且 `nvidia-smi -L` 能列出 GPU（`deploy-server.sh:36-39`）；`FlashHead` 也要求 CUDA 可用（`avatar/engine.py:182-183`）。脚本依赖 Conda（`deploy-server.sh:22-31`），面向 bash/Linux 环境；也可在 WSL2 上尝试。

常见运维建议（**非** `deploy-server.sh` 强制检查）：Ubuntu/Debian 上可预先安装 OpenCV/MediaPipe 等常见系统库，例如：

```bash
apt-get update
apt-get install -y unzip build-essential libgl1 libglib2.0-0 util-linux
```

### 一键脚本（推荐）

在项目根目录：

```bash
bash deploy-server.sh install
bash deploy-server.sh start
bash deploy-server.sh status
```

`install` 会创建 `.deploy/flash`（Python 3.10）与 `.deploy/tts`（Python 3.12）、安装依赖、编译/安装 FlashAttention（缺 `nvcc` 时经 Conda 装 CUDA 12.8 工具链）、下载 FlashHead Lite、wav2vec2 与 Qwen3-TTS 权重（`deploy-server.sh:48-97`）。已有 CUDA 可设 `CUDA_HOME`；已有 wheel 可设 `FLASH_ATTN_WHEEL`（`deploy-server.sh:66-85`）。

`start` 先起 TTS（`127.0.0.1:8021`）并轮询 TTS 的 `/health`，再经 `scripts/run-avatar.sh` 起网页（默认 `AVATAR_HOST=127.0.0.1`、`AVATAR_PORT=8000`）并轮询网页的 `/api/config`（网页进程无 `/health`）（`deploy-server.sh:145-166`）。每个就绪检查最多约 45 次、间隔 1 秒（约 45 秒上限）（`deploy-server.sh:111-120`）。日志：`.deploy/tts.log`、`.deploy/web.log`；停止：`bash deploy-server.sh stop`。

单卡默认 `FLASHHEAD_GPU=0`、`TTS_GPU=0`；双卡可在 install/start 前加前缀，例如 `FLASHHEAD_GPU=0 TTS_GPU=1`（`deploy-server.sh:60-62`、`deploy-server.sh:145-156`）。

本机浏览器打开 [http://127.0.0.1:8000](http://127.0.0.1:8000)。无 Conda 时可先装 [Miniforge](https://github.com/conda-forge/miniforge)。

### 手动安装与启动

#### 1. FlashHead + Web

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

若环境里是 `huggingface-cli`，把上面的 `hf` 换成它即可（`deploy-server.sh:91-92`）。

#### 2. Qwen3-TTS worker

```bash
conda create -y -n avatar-tts python=3.12
conda activate avatar-tts
python -m pip install torch==2.7.1 torchaudio==2.7.1 --index-url https://download.pytorch.org/whl/cu128
python -m pip install -r requirements-tts.txt
conda install -y -c conda-forge sox

CUDA_VISIBLE_DEVICES=0 python -m uvicorn avatar.tts_worker:app --host 127.0.0.1 --port 8021 --workers 1
```

等 TTS `/health` 就绪后再启网页。已有本地权重时设 `QWEN_TTS_MODEL`。

#### 3. 网页口播

```bash
conda activate avatar-flash
CUDA_VISIBLE_DEVICES=0 bash scripts/run-avatar.sh
```

注意：`scripts/run-avatar.sh` 会 `export AVATAR_MODE=flashhead`，覆盖环境里已有的 `demo` / `voice` 设置（`scripts/run-avatar.sh:13`）。要跑 demo 或 voice，请直接用下面的 uvicorn 命令，不要经该脚本。

### 环境变量

可参考 `.env.example`。路径类建议用绝对路径。

| 变量 | 默认 / 用途 |
| --- | --- |
| `FLASHHEAD_DIR` | `vendor/SoulX-FlashHead` |
| `FLASHHEAD_CKPT` | `models/SoulX-FlashHead-1_3B` |
| `FLASHHEAD_WAV2VEC` | `models/wav2vec2-base-960h` |
| `FLASHHEAD_PORTRAIT` | 上游 `examples/girl.png` |
| `FLASHHEAD_GPU` / `TTS_GPU` | 可见 GPU 序号，默认 `0` |
| `QWEN_TTS_MODEL` | HF id 或本地目录 |
| `QWEN_TTS_DEVICE` | 默认 `cuda:0`（相对 TTS 进程可见设备） |
| `QWEN_TTS_CHUNK_SIZE` | 流式 codec 步数，默认 `8`（`avatar/tts_worker.py:19-20`） |
| `AVATAR_TTS_URL` | 默认 `http://127.0.0.1:8021` |
| `AVATAR_HOST` / `AVATAR_PORT` | 默认 `127.0.0.1` / `8000`（`deploy-server.sh`）；`.env.example` 示例为对外 `0.0.0.0` |
| `TTS_PORT` | 默认 `8021`（`deploy-server.sh:15`） |
| `AVATAR_STARTUP_TIMEOUT` | `scripts/start-gpu-services.sh` 等待就绪秒数，默认 `300` |
| `AVATAR_RTC_PUBLIC_IP` | 写入 SDP 时替换私网候选的公网 IP（`avatar/rtc.py:77-95`） |
| `AVATAR_RTC_UDP_PORT_MIN` / `MAX` | ICE UDP 绑定范围，默认 `50000`–`51000`（`avatar/rtc.py:25-30`） |
| `AVATAR_CHARACTER_ROOT` | 角色存储根，默认 `data/characters` |
| `AVATAR_MODE` | `flashhead`（默认）/ `demo` / `voice`（`avatar/app.py:45-48`）。经 `scripts/run-avatar.sh` 启动时会被强制写成 `flashhead`（`scripts/run-avatar.sh:13`） |

云主机上也可使用 `scripts/start-gpu-services.sh`（读 `/opt/gpt-human/.env`）（`scripts/start-gpu-services.sh:4-12`）。该脚本在未设置时把 `AVATAR_RTC_PUBLIC_IP` 默认成 `117.50.185.158`（`scripts/start-gpu-services.sh:71`）；自建机务必改成自己的公网 IP。

### 网络与 WebRTC

- HTTP / WebSocket 信令走 TCP `AVATAR_PORT`（默认 8000）。对外服务时把 `AVATAR_HOST` 设为 `0.0.0.0`。
- 媒体在 UDP `AVATAR_RTC_UDP_PORT_MIN`–`MAX` 内随机绑端口（`avatar/rtc.py:34-54`）。安全组需放行该 **UDP** 范围；只转发网页端口不够。
- 浏览器不在本机时，设置 `AVATAR_RTC_PUBLIC_IP` 为服务器公网 IP，否则 SDP 可能仍带私网地址（`avatar/rtc.py:77-95`、`.env.example:22-23`）。
- 当前 `create_peer` 使用空的 `iceServers`（`avatar/rtc.py:98-99`）；依赖主机公网可达 + UDP 直连，而不是服务端内置 STUN/TURN 列表。

### CPU / demo / voice 验证

**demo**（不跑真实贴头、也不连 TTS worker）：用示意画面 + 测试音验证输入、上传、播放与停止；`Studio` 把 TTS 与视频都指到 `DemoEngine`（`avatar/app.py:45-49`、`avatar/engine.py:257-285`）：

```bash
python -m pip install -r requirements.txt
AVATAR_MODE=demo python -m uvicorn avatar.app:app --host 127.0.0.1 --port 8000 --ws websockets --ws-max-size 6291456
```

PowerShell：`$env:AVATAR_MODE = 'demo'` 后再执行 uvicorn。

**voice**（跳过 FlashHead，但仍要真实 TTS）：`Studio` 仍使用 `LocalQwen`，必须另起 TTS worker 且 `AVATAR_TTS_URL` 可达（`avatar/app.py:47-49`）。lifespan **不**调用 FlashHead 的 `load`/`warmup`，只设固定 `VideoSpec(16000, 25, 16)`（`avatar/app.py:206-208`）。口播画面优先用已框头形象的 `loop_ready` 身体循环；若没有 paste/`loop_ready`，则回退到 `media.idle_frames`（`avatar/app.py:119-122`）。不要经 `scripts/run-avatar.sh` 启动（它会强制 `flashhead`）。

## Agent 接入

### 浏览器扩展（推荐路径）

扩展在 ChatGPT / DeepSeek / FinClaw 等对话页注入悬浮数字人：`known` 列出站点选择器（`web/agent-avatar/conversations.js:7-44`），`detectConversation` 据此识别页面（`web/agent-avatar/conversations.js:55-64`），随后 `watchReplies` 监听助手新回复并排队口播（`browser-extension/widget.js:136`、`browser-extension/widget.js:229-248`）。内置 content script 匹配：

- `https://chatgpt.com/*`
- `https://chat.deepseek.com/*`
- `https://finclaw.chat/*`

（`browser-extension/manifest.json:35-46`）

安装页请打开明确路径 `/static/agent-avatar/index.html`（`web/agent-avatar/index.html`）；`StaticFiles` 未开启目录 index，访问 `/static/agent-avatar/` 不一定自动落到 `index.html`（`avatar/app.py:229`）。页内有安装说明、Edge 商店链接（若有）与内测 ZIP 下载入口。

`AgentAvatarExtension.zip` 被 `.gitignore` 忽略（`.gitignore:14`），不会随仓库或单纯 `deploy-server.sh` 出现。构建脚本把解压目录写到参数路径，把 ZIP 写到**该路径的父目录**（`scripts/build-agent-avatar-extension.py:43-44`、`scripts/build-agent-avatar-extension.py:59-63`）。安装页下载的是 `/static/agent-avatar/AgentAvatarExtension.zip`，对应仓库文件 `web/agent-avatar/AgentAvatarExtension.zip`。因此应把解压输出指到该目录的子目录，使 ZIP 落在安装页同级：

```bash
python scripts/build-agent-avatar-extension.py web/agent-avatar/build
# 解压产物 → web/agent-avatar/build/
# ZIP → web/agent-avatar/AgentAvatarExtension.zip（可供 /static/agent-avatar/AgentAvatarExtension.zip 下载）
```

若输出目录选成 `web/agent-avatar`，ZIP 会落到 `web/AgentAvatarExtension.zip`，安装页链不到；需要再挪到 `web/agent-avatar/`。

脚本会把 `conversations.js` 等拼进 `content.js`，用 `json.loads` / `json.dumps` 写出 `manifest.json`（可剥 `--store` 时的 `key`），并用 `shutil.copy2` 复制 `background.js` 等资源；**不会**改写服务端 URL（`scripts/build-agent-avatar-extension.py:10-17`、`scripts/build-agent-avatar-extension.py:46-57`）。改了对话抓取或 widget 逻辑后需重新构建再加载。内测 ZIP 内条目带 `AgentAvatarExtension/` 目录前缀；`--store` 则写出 `AgentAvatarExtension-store.zip` 且无该目录前缀（商店上传，非主路径）（`scripts/build-agent-avatar-extension.py:59-60`）：解压后加载其中的 `AgentAvatarExtension` 文件夹。形象管理见 `/characters`。

使用要点：

1. 在 `/characters` 创建形象、上传 idle/work、框选头部（扩展只使用已有 `crop` 的形象）（`browser-extension/background.js:135-138`）。未在扩展里手动选形象时，会回退到已 crop 列表的第一个（`browser-extension/widget.js:171`）。
2. 打开扩展管理页，选择音色与形象，对目标站点「加入并启用」。background 只会在站点已保存、且未 `paused` / 未 `hidden` 时建立媒体 WebSocket（`browser-extension/background.js:216-220`）。
3. 打开对应 Agent 网页；新回复经 `watchReplies` 入队后，按 `maxText` 切段并以所选音色 `speak`（`language: 'Auto'`）（`browser-extension/widget.js:136`、`browser-extension/widget.js:267-272`）。
4. 媒体：content script 经 `chrome.runtime.connect({ name: 'agent-avatar-media' })` 由 background 建 WebSocket，再复用 `PreviewSession` 做 offer / speak（`browser-extension/bootstrap.js:7`、`browser-extension/background.js:197-227`、`browser-extension/widget.js:210-216`）。

#### 自建服务时改扩展指向

仓库内扩展将数字人源与信令写死为 `https://117.50.185.158` 与 `wss://117.50.185.158/ws/agent-avatar`（`browser-extension/background.js:4-5`），且 `manifest.json` 的 `host_permissions` 也写死了 `https://117.50.185.158/*`（`browser-extension/manifest.json:14-16`）。指向自建机时需要**手工**修改并重新打包：

1. 改 `background.js` 中的 `avatarOrigin` / `signalURL`。
2. 改 `manifest.json` 的 `host_permissions`（以及如需访问其它源的可选权限策略）。
3. 运行 `python scripts/build-agent-avatar-extension.py web/agent-avatar/build`（或其它子目录输出），确认 `web/agent-avatar/AgentAvatarExtension.zip` 已更新后再加载。

对外信令路径若仍用 `/ws/agent-avatar`，需由反向代理转到后端的 `/ws/agent-session`（或 `/ws/session`）——见「已知未决」。

### 可编程 WebSocket 协议要点

与 Studio 相同，可直接连 `/ws/agent-session`（或 `/ws/session`、`/ws/speak`）：

1. 客户端创建 `RTCPeerConnection`，`recvonly` 音视频 transceiver，本地 offer 完成后发送：

```json
{ "type": "offer", "sdp": "<sdp>", "character_id": "<可选>", "desktop_token": "<可选 48 位十六进制>" }
```

（`avatar/protocol.py:35-44`、`web/media/preview-session.js:56-60`）

2. 服务端回 `{ "type": "answer", "sdp": "..." }`（`avatar/app.py:439`）；客户端对其 `setRemoteDescription`（`web/media/preview-session.js:76-78`）。随后服务端在 ICE 就绪后于 `run_preview_session` 调用 `begin_preview`（`avatar/app.py:453`），由其发送 `meta` 与 `status.stage === preview`（`avatar/app.py:80-86`）；客户端通常等 preview 后再发 speak（`web/media/preview-session.js:80-97`）。
3. 口播：

```json
{
  "type": "speak",
  "request": { "text": "...", "speaker": "Vivian", "language": "Auto" }
}
```

`text` 最长 3000 字符（`avatar/protocol.py:4`、`avatar/protocol.py:18`）。同一进程内若已有口播在跑或 `Studio.lock` 被占用，并发 `speak` 会被拒绝并返回错误（`avatar/app.py:482-483`）。

4. 其它客户端消息：`cancel` 停当前口播，`close` 结束会话（`avatar/app.py:463-467`）。服务端还会推送 `status` / `done` / `error` 等 JSON。

辅助 HTTP：`GET /api/config`（音色、语言、上限）（`avatar/app.py:344-349`）；`/api/characters*` 管理形象（`avatar/app.py:287-341`）。

## 已知未决 (Unresolved)

- `scripts/start-gpu-services.sh` 会把 `AVATAR_RTC_STUN_URL` 传入环境（可为空），但 `create_peer` 当前固定 `iceServers=[]`，未见读取该变量（`avatar/rtc.py:98-99`、`scripts/start-gpu-services.sh:72`）。NAT 穿透是否依赖外部未入库配置，代码内无法确证。
- 扩展信令路径为 `/ws/agent-avatar`，FastAPI 注册的是 `/ws/agent-session`；二者如何在部署机上对齐（反向代理 rewrite 等）不在本仓库配置中，需运维侧确认（`browser-extension/background.js:5`、`avatar/app.py:526-528`）。
- 扩展硬编码的生产主机 `117.50.185.158` 与通用自托管流程的关系（是否仅为某一发布产物）未在代码中说明（`browser-extension/background.js:4`、`browser-extension/manifest.json:14-16`）。

## 上游

[SoulX-FlashHead](https://github.com/Soul-AILab/SoulX-FlashHead) · [Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS)
