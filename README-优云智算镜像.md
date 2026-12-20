# 数字人实时口播 · 优云智算镜像说明

给在 [优云智算（CompShare）](https://www.compshare.cn/) 上用本镜像的人看。仓库完整开发与本机部署说明见根目录 [README.md](./README.md)。

一句话：把文字变成能看见嘴型、听得到声音的数字人播报。环境、模型和网页都装在镜像里，开一台 GPU 实例就能用。

---

## 这是什么

本镜像跑的是一条**本地实时口播链路**：

文稿（或浏览器扩展抓到的 AI 回复）→ 本机合成语音 → 只生成头部口型、贴回角色身体 → 浏览器里边生成边播。

贴头只动头部，不算全身，显存更省、延迟更低。模型和推理都在实例里，不依赖外部数字人 SaaS。

---

## 能干什么

| 能力 | 说明 |
| --- | --- |
| 网页口播 | 打开口播台，输入文稿，选音色，实时出声出画 |
| 自定义形象 | 上传 idle / work 视频，框选头部，口播时把头贴回身体循环画面 |
| 多音色多语言 | 本地 Qwen3-TTS；中英日韩等；音色如 Vivian、Serena、Uncle_Fu 等 |
| 浏览器扩展（可选） | 在 ChatGPT / DeepSeek 等对话页挂悬浮数字人，助手新回复自动排队口播 |

用到的模型：

- 贴头口型：**SoulX-FlashHead Lite（1.3B）**
- 音频特征：**wav2vec2-base-960h**
- 语音合成：**Qwen3-TTS-12Hz-0.6B-CustomVoice**

---

## 选什么机器

- **推荐**：单卡 **RTX 4090（24GB）** 或同档 40 系
- 贴头和 TTS 默认同卡；卡太小第一次口播可能很慢或 OOM
- 系统盘按镜像体积留足空间

---

## 怎么用

### 1. 部署实例

1. 打开 [镜像社区](https://www.compshare.cn/image-community)，找到本镜像
2. 点「部署实例」→ 选 GPU（优先 RTX 40 系）→「立即部署」
3. 等状态变成「运行中」。开机后服务会自动拉起，一般再等 **1～3 分钟** 让 TTS / 网页就绪

### 2. 打开网页

- 优先点实例卡片上开放的应用入口（如「数字人口播」）
- 或浏览器访问：`http://<实例访问地址>:8000`

口播台在首页；形象管理在 `/characters`。

### 3. 第一次口播

1. 打开 **形象管理**（`/characters`）
2. 新建角色，上传 **idle**、**work** 视频（mp4 / webm / mov，单文件建议 ≤ 80 MB）
3. 在肖像上**框选头部**并保存（没框头：预览可以，正式口播会被拒绝）
4. 回 **口播台**：选角色 → 建预览 → 输入文稿 → 开始口播

没选角色也能用默认肖像出头。第一次点口播会加载 GPU 模型，可能要等一会儿，属正常。

### 4. 防火墙 / 端口

在实例「配置防火墙」里放行：

| 用途 | 协议 / 端口 |
| --- | --- |
| 网页 | **TCP 8000** |
| WebRTC 音视频 | **UDP 50000–51000** |

只开 8000 往往能打开页面，但预览/口播可能黑屏或没声——多半是 UDP 没放行，或对外地址没配对。

要从公网看画面时，把实例里 `/opt/gpt-human/.env` 的 **`AVATAR_RTC_PUBLIC_IP`** 改成浏览器真正能连到的 IP / 映射地址，再重启口播服务。优云智算部分可用区是映射端口、没有独立公网 IP，按实例详情页的访问方式填写；填错会出现「页面能开、媒体连不上」。

### 5. 服务怎么管（JupyterLab / SSH）

| 项 | 路径 |
| --- | --- |
| 项目目录 | `/opt/gpt-human` |
| 环境变量 | `/opt/gpt-human/.env` |
| 日志 | `/opt/gpt-human/logs/tts.log`、`avatar.log` |

```bash
# 看状态
supervisorctl status

# 手动拉起（一般开机已自动起）
bash /opt/gpt-human/scripts/start-gpu-services.sh

# 重启
supervisorctl restart live-avatar-web
supervisorctl restart live-avatar-tts
```

改 `.env` 后需重启对应进程才生效。

---

## 浏览器扩展（可选）

1. 打开实例上的 `/static/agent-avatar/index.html`，按页内说明安装
2. 先在 `/characters` 准备好**已框头**的形象
3. 扩展管理页选音色与形象，对目标站点启用
4. 打开对应对话页，助手新回复会排队口播

扩展默认可能指向示例主机；自建地址需改服务地址后重新打包（见仓库 `browser-extension/`）。

---

## 镜像里有什么

- 代码：`/opt/gpt-human`
- FlashHead、wav2vec2、Qwen3-TTS 权重（可用公共模型盘路径时会复用）
- Conda：贴头 `avatar-flash`，TTS 常用 `py312`
- 开机：`/start.d` 在 GPU 就绪后拉起 supervisor 托管的口播服务

一般不用再跑 `install`。环境弄坏了再对照仓库 `deploy-server.sh` / `scripts/remote-bootstrap.sh` 排查。

---

## 常见问题

**页面打不开**  
实例是否「运行中」？TCP 8000 是否放行？本机查：`curl -s http://127.0.0.1:8000/api/config`。

**能开页面，没画面或没声音**  
检查 UDP `50000–51000`，以及 `AVATAR_RTC_PUBLIC_IP` 是否写成浏览器真正能连到的地址。

**点口播很久没反应**  
第一次会加载模型；看 `logs/tts.log`、`logs/avatar.log`。显存不够会 OOM，换更大卡或关掉其它占 GPU 的进程。

**提示要框选头部**  
到形象管理给该角色画头框并保存；只建角色不框头不够。

**想先不跑贴头**  
`.env` 里把 `AVATAR_MODE` 设为 `voice`（真语音 + 循环画面）或 `demo`（空跑验页面），再重启服务。镜像默认是完整贴头 `flashhead`。
