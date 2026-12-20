# 数字人实时口播

本地把「文稿 → 语音 → 贴头口型视频 → 浏览器播放」串成一条实时口播链路。贴头只生成头部口型，再贴回角色身体画面，不必全身推理。

优云智算（CompShare）镜像用法见 [README-优云智算镜像.md](./README-优云智算镜像.md)。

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

`scripts/start-gpu-services.sh` 读取 `.env`。使用 `deploy-server.sh` 时请在启动前导出需要的环境变量。路径建议写绝对路径。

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

## 7. 口播性能和故障定位

服务按“流式语音 → 有状态变速 → 口型推理 → 局部贴图 → WebRTC”并行处理。正常语速和变速共用一条流水线。变速会同时改变音高。缓存只保存音频和已融合的头部区域，发送时再合成完整画面。

| 可调参数 | 默认值 | 作用 |
| --- | --- | --- |
| `AVATAR_PREBUFFER_MS` | 1920 | 正式语音达到目标后起播，短文在生成完成时立即放行 |
| `AVATAR_QUEUE_MS` | 3840 | 已生成口播的目标时长上限，至少留出预缓冲加一批的空间 |
| `AVATAR_QUEUE_MIB` | 128 | 待播视频队列的内存预算，单个超大分块仍可通过。解码映射、在途任务和编码器另计 |
| `AVATAR_RTC_VIDEO_BITRATE` | 3000000 | 初始视频码率，单位为 bit/s |
| `AVATAR_RTC_VIDEO_BITRATE_MIN` / `AVATAR_RTC_VIDEO_BITRATE_MAX` | 500000 / 8000000 | 编码器可调整的码率范围 |
| `AVATAR_RTC_PACING_MS` | 24 | 单帧视频分包的目标时间上限，单位为毫秒。设为 0 可切回 aiortc 原生发送与码率反馈处理 |
| `AVATAR_GPU_PROFILE` | 0 | 设为 1 恢复 FlashHead 逐步同步计时 |

音视频共用 WebRTC BUNDLE 连接和采样时钟，各自使用 RTP 包。预览启动时为编码预留两帧时间（25 FPS 时为 80 毫秒），后续只预编码下一帧。视频首包开始发送时放行对应时段的音频，视频其余分包按大小分散到当前帧内，迟到时自动缩短窗口。Windows 仅在平滑发送期间请求 1 毫秒计时精度。

浏览器提供 REMB 带宽反馈时，下降的估计值立即交给编码器。目标变化超过 10% 后，两秒内暂缓上调，之后按新反馈恢复。已编码帧保持不变。没有 REMB 时沿用初始视频码率。预览关闭后，日志 `WebRTC pacing` 中的 `spread` 为实际分开发送的帧数，`late` 为没有剩余发包时间的帧数，`remb` 为收到的有效带宽反馈次数，`held` 为暂缓的升码率次数。升级 aiortc 后需复测回环和分包时序，因为平滑发送依赖其内部接口。

更新已有服务时，用运行网页服务的 Python 环境执行 `python -m pip install -r requirements.txt` 和 `python scripts/prepare-flashhead.py vendor/SoulX-FlashHead`，然后重启 TTS 和网页服务。若 FlashHead 位于其他路径，传入对应的源码目录。安装脚本会自动尝试应用计时补丁，遇到不匹配的上游版本时保留原实现。

角色缓存首次使用时会重新生成。FFmpeg 直接写入临时 NPY 文件，完成后再替换缓存。单个视频最多缓存 45 秒或 4 GiB，以先达到的条件为准。按 25 FPS 计算，1080 × 1440 的 30 秒视频约占 3.26 GiB 磁盘，更新时还要保留原缓存的空间。

- Studio 预览下方显示接收端帧率和最近一秒的丢包率。悬停可查看视频实际接收码率、音视频抖动、音频累计丢包、累计丢帧和冻结次数。接收码率随画面内容变化，可能低于编码目标。浏览器不提供逐帧展示回调时显示解码帧率。
- 每次口播结束后，服务日志的 `Playback` 行记录推理与贴图耗时的第 95 百分位、队列峰值、断流次数、取帧最大间隔和过期视频跳帧数。
- 若 `underruns` 增加，先比较每批生成耗时与媒体时长，再检查 TTS 日志。持续慢于实时播放时，增加缓存只能推迟停顿。若发送稳定但接收端丢包或冻结，优先检查网络带宽及客户端解码。

### 连续口播与浏览器插件

服务支持 `/ws/session`、`/ws/agent-session` 和 `/ws/agent-avatar`。新版客户端在收到 `meta.continuous=true` 后，可在同一次会话中依次发送以下消息。

```json
{"type":"speak","continuous":true,"request":{"text":"第一段。","speed":1.2}}
{"type":"append","text":"第二段。"}
{"type":"finish"}
```

一轮回复只触发一次 `done`。中途可发 `{"type":"cancel"}`，收到 `cancelled` 后可复用连接。普通单次 `speak` 仍按原协议自动结束。连续模式中，等待新文本约 45 秒后会自动收尾。若扩展安装 ID 与仓库清单中的密钥不一致，可用 `AVATAR_EXTENSION_ID` 指定允许的扩展 ID。

重新打包可执行 `python scripts/build-agent-avatar-extension.py web/agent-avatar/build`。自建服务请同时核对扩展中的服务器地址、主机权限和反向代理路径。公网 WebRTC 仍需要 UDP 直连。

### 本地验证

```bash
python -m unittest discover -s tests
node --test tests/streaming.test.mjs
python scripts/playback-smoke.py
```

回环测试在本机连接两个 WebRTC 端点，覆盖实际编码、UDP 收发、解码、取消重播与变速追加。它使用演示音频和画面，无需 GPU，不测公网链路或真实模型吞吐。
