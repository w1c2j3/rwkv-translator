# RWKV-7 1.5B 极速并行网页、生肉漫画 & 同人本子翻译器（`中 ↔ 英` & `日 → 中`）

**[English](README.md)** | **简体中文**

[![最新版本](https://img.shields.io/badge/Release-v1.2.0-ff4d94)](https://github.com/w1c2j3/rwkv-translator/releases)
[![HuggingFace 权重](https://img.shields.io/badge/%F0%9F%A4%97%20Weights-RWKV--OpenWorks%2FRWKV7--1.5B--Translator-indigo)](https://huggingface.co/RWKV-OpenWorks/RWKV7-1.5B-Translator)
[![开源协议](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)
[![W8A16 显存占用](https://img.shields.io/badge/W8A16-1.60%20GiB%20%7C%202.38%20GiB%20%E6%98%BE%E5%AD%98-success)](#5-bf16-与-w8a16-量化体积与性能对比)
[![生态兼容](https://img.shields.io/badge/API-%E7%BD%91%E9%A1%B5%E5%B9%B6%E5%8F%91%20%7C%20%E6%BC%AB%E7%94%BB%E5%B5%8C%E5%AD%97%20%7C%20DeepL%20%7C%20OpenAI-purple)](#4-全生态工具无缝接入zotero--pot--bob--calibre--漫画嵌字)

完全本地私有、**零云端审查与阉割**、**零 KV-Cache 显存膨胀**，同时支持 **学术论文/外文网页双语排版翻译** 与 **浏览器内生肉漫画 / 同人志（本子）原位擦字镶字** 的 **RWKV-7 `1.5B`（`BlinkDL/rwkv7-g1`）** 翻译系统：
1. **三语均衡 `RWKV-7 1.5B` 翻译模型（`W8A16` 仅 `1.60 GiB`，常驻显存 `2.38 GiB`）**：覆盖学术论文、开发者文档、国际新闻、日文轻小说、生肉漫画、同人本子与 Galgame 二次元对白（本地推理零道德说教与拒答），在 **8 大权威测试集（`6,231` 句）** 平均 `COMET-22`（`84.68`）上全面超越 `Qwen2.5-1.5B-Instruct`、`NLLB-200-1.3B` 以及 **`2 倍`参数量的 `Qwen2.5-3B-Instruct`（`83.76`）**，单卡批处理吞吐高出 **`5x–8x`**。
2. **网页 + 生肉漫画 / 同人本子双栖 PC & Android 浏览器插件（`v1.2.0`）**：
   - **`Alt + A` 网页与划词秒翻**：未选中文字一键开关整页翻译（在漫画/本子阅读页按 `Alt + A` 自动直接开启整话图片镶字）；选中文字悬浮秒翻；100% 保护 KaTeX/MathJax 公式与代码块，自动剥离日文 `<ruby>` 振假名。
   - **`Alt + M` 浏览器原生生肉漫画 & 同人本子（日版生肉 + 英翻优先本子/韩漫/美漫）像素级擦字 + 原位镶字整图替换**：内置纯 ONNX 漫画气泡检测 + **逐气泡日英混合识别**（动态批处理日文 `Manga-OCR` + 英文全大写/跨行连字符拼合/黑底反相增强 `RapidOCR`，**`0 MiB` 额外显存占用**；即使英译本子画面残留未译日文拟声词也能同页混排识别），通过 **`float32` 无偏渐变背景场像素擦字 + 气泡纵横几何自适应镶字**直接完整替换网页内的 `<img>` 与 `<canvas>`（原生兼容 **禁漫天堂 `JMComic/18comic` `<canvas>` 切片混淆自动还原**、**绅士漫画 `wnacg`**、**E-Hentai / ExHentai**、**Pixiv 防盗链**、**MangaDex** 与 **Twitter/X**），默认双向 **WebP 极速省流压缩**。
   - **异地服务器部署 & Android 手机浏览器触屏悬浮球 *（`v1.2.0` 全新升级）***：支持将模型部署在任意远程 Linux/Docker GPU 服务器或共享家庭 Windows 显卡（内置 `--api-key` 鉴权、PNA 局域网跨域头与一键 Cloudflare HTTPS 隧道）；Android 手机浏览器（**狐猴浏览器 Lemur / Kiwi / Edge Android / Firefox for Android**）自动开启屏幕右侧可拖拽 **`译 / 漫` 触屏悬浮球**，无键盘也可一键开启整页双语、整话漫译与原图对比。
3. **全能本地网关（`server/gateway.py`）**：内置 **SQLite WAL + 内存 LRU 持久化缓存**（文本段落与整张漫画图片 SHA-256 秒级命中），并在同一端口（`:18080`）原生兼容 **DeepL / DeepLX（`/v2/translate`、`/translate`）** 与 **OpenAI（`/v1/chat/completions`）** 协议，可直接驱动 **Zotero PDF 翻译**、**Pot / Bob**、**Calibre 电子书** 与 **BallonsTranslator**。

---

## 实机效果演示（Demo Showcase）

### 1. 生肉日漫、同人本子 & 彩漫浏览器内原位擦字 + 竖排/横排镶字（`Alt + A` / `Alt + M` / 右上角 `漫译` / 手机悬浮球）
<p align="center">
  <img src="assets/demo_manga_bw.jpg" alt="RWKV-7 黑白日漫原位擦字竖排镶字对比" width="96%" />
</p>
<p align="center">
  <img src="assets/demo_manga_color.jpg" alt="RWKV-7 全彩多气泡上下文串联翻译与无痕镶字对比" width="96%" />
</p>

### 2. 学术论文与英文网页零破坏双语秒翻（`Alt + A`，100% 保留公式与超链接标签）
<p align="center">
  <img src="assets/demo_arxiv_bilingual.jpg" alt="RWKV-7 arXiv 学术网页双语对照演示" width="96%" />
</p>

---

## 1. 一键安装与长期后台运行（支持纯原生 Windows 与 Linux）

### 方式 A：纯原生 Windows（完全不依赖 WSL，无黑框后台常驻）
环境要求：NVIDIA 显卡（CUDA 12.x 驱动）+ Windows Python 3.10+。
```powershell
git clone https://github.com/w1c2j3/rwkv-translator.git D:\RWKV-Translator
cd D:\RWKV-Translator
powershell -ExecutionPolicy Bypass -File .\scripts\setup_windows.ps1
```
*(自动安装预编译 `rwkv_lighting_cuda.exe`、`1.60 GiB` 的 `W8A16` 翻译权重以及 `175.7 MiB` 的 `manga_vision` 漫画气泡检测与日英 OCR 模型；国内网络自动回退 `https://hf-mirror.com` 满速下载。)*
- **开启无窗口后台守护 + 开机自动常驻**：
  ```powershell
  powershell -NoProfile -ExecutionPolicy Bypass -File D:\RWKV-Translator\service_win.ps1 enable-autostart
  powershell -NoProfile -ExecutionPolicy Bypass -File D:\RWKV-Translator\service_win.ps1 start
  ```
- **查看状态 / 一键停止并释放显存**：将结尾参数换为 `status` 或 `stop`（或双击 `关闭RWKV本地翻译后端.cmd`）。

### 方式 B：Linux / WSL2 本地运行
```bash
git clone https://github.com/w1c2j3/rwkv-translator.git
cd rwkv-translator
./scripts/setup_and_download.sh
./scripts/start_local_stack.sh
```

### 方式 C：远程 GPU 服务器一键部署（供其他电脑 & Android 手机异地调用，`v1.2.0`）
- **Linux 远程服务器守护启动（自动生成持久化 `API Key`，可选 `--tunnel` 免公网 IP 自动开通 HTTPS 隧道）**：
  ```bash
  ./scripts/deploy_remote_server.sh start            # 监听 0.0.0.0:18080 并打印服务器 URL 与 API Key
  ./scripts/deploy_remote_server.sh start --tunnel   # 无公网 IP 时自动拉起 Cloudflare HTTPS 穿透地址
  ```
- **Docker Compose 一键容器化部署**：
  ```bash
  RWKV_API_KEY=your-secret-key docker compose up -d
  ```
- **Windows 本地显卡一键共享给手机（局域网 Wi-Fi / Tailscale 异地组网）**：
  ```powershell
  powershell -NoProfile -ExecutionPolicy Bypass -File D:\RWKV-Translator\service_win.ps1 enable-remote
  ```
  *(终端将直接打印局域网 / Tailscale 地址与生成的 `API Key`；执行 `disable-remote` 即可随时切回仅本机 `127.0.0.1`。)*

---

## 2. 安装 PC 与 Android 手机浏览器插件（`v1.2.0`）

- **桌面端 Edge / Chrome**：打开 `edge://extensions`，开启 **开发人员模式** → **加载解压缩的扩展** → 选择 `extension` 文件夹。
- **Android 手机端（无需电脑快捷键，触屏侧边悬浮球操控）**：
  1. 在 **狐猴浏览器（Lemur Browser）** / **Kiwi Browser** / **Edge Android** 中加载 Release 提供的 `rwkv7-browser-extension-chromium-edge-android-v1.2.0.zip`（或在 **Firefox for Android** 中加载 `rwkv7-browser-extension-firefox-android-v1.2.0.zip`）。
  2. 打开插件设置 → 展开 **「网关连接：本地 / 远程服务器」**，填入上面生成的远程网关地址与 `API Key`，点击 **测速** 显示绿点 **`远程网关在线 · 鉴权通过`**。
  3. 浏览任意外文网页、学术论文或生肉漫画站点时，点击手机屏幕右侧的 **`译` 悬浮球**，即可一键切换 **`网页双语`**、**`整话漫译`** 与 **`对比原图`**！

---

## 3. 浏览器内生肉漫画 / 同人本子 / 英翻漫画原位擦字镶字（`v1.2.0`）

无需截图或导出外部软件，直接在浏览器网页内沉浸阅读 **日语生肉漫画、同人志（本子）、英译优先本子/韩漫条漫及美漫**（100% 本地私有推理，无云端审核拒翻）：
- **整话滚动预加载嵌字（`Alt + A` / `Alt + M`）**：在漫画或本子阅读页直接按 **`Alt + A`** 或 **`Alt + M`**（或点击插件弹窗内的紫红色按钮 / Android 手机右侧 **`译` 悬浮球**），滚动阅读时自动提前 `1500 px` 预检测气泡、识别日英台词（含整页上下文串联与跨气泡断句联合翻译）并原位擦字镶字替换。
- **单张按需漫译（右上角 `漫译` 胶囊 / 右键菜单）**：鼠标移到任意漫画大图或 `<canvas>` 上，点击右上角浮现的 **`漫译`** 按钮（或直接在图片 / `<canvas>` 上 **右键 → `RWKV 漫译`**）即可单独嵌字该页。
- **一键切换生肉原图 / 熟肉镶字图**：整张 `<img>` 或 `<canvas>` 会被完整替换为像素擦字+竖排镶字后的熟肉图片（不挡翻页点击、缩放完全同步、右键另存为直接保存熟肉）；需要核对原画时点击右上角 **`看原图`**（或再按一次 **`Alt + M`**）即可瞬间切回无损原图。
- **反爬 `<canvas>` 与防盗链全兼容**：原生支持 **禁漫天堂（`JMComic` / `18comic`）MD5 横向切片混淆 `<canvas>` 自动拼图还原**、**Pixiv（`i.pximg.net`）动态 `Referer` 防盗链拉取**，以及韩漫/条漫超长竖图自动重叠分块检测。

---

## 4. 全生态工具无缝接入（Zotero / Pot / Bob / Calibre / 漫画嵌字）

本地 `:18080` 网关启动后，无需额外启动任何服务即可直接填入以下软件：

| 软件 / 插件 | 协议选择 | 接口地址填写 | 模型名 / 密钥 |
| :--- | :--- | :--- | :--- |
| **Zotero 7**（`zotero-pdf-translate` 论文 PDF 划词） | DeepLX（或 DeepL） | `http://127.0.0.1:18080/translate` | 密钥留空 |
| **Pot / Bob**（桌面全局划词 & 截图 OCR 翻译） | DeepLX | `http://127.0.0.1:18080/translate` | 密钥留空 |
| **Calibre 电子书翻译** / **BallonsTranslator 漫画翻译** | OpenAI 兼容接口 | Base URL: `http://127.0.0.1:18080/v1` | 模型填 `rwkv7-1.5b-translator` |

---

## 5. `BF16` 与 `W8A16` 量化体积与性能对比

| 指标 | `BF16` (`.pth`) | **`W8A16` 量化版 (`.w8a16.rwkvq`)** | 变化 |
| :--- | :---: | :---: | :---: |
| **磁盘体积** | `2,914.0 MiB` (`2.85 GiB`) | **`1,634.8 MiB` (`1.60 GiB`)** | **`-43.9%`** |
| **空闲常驻显存** | `3,780 MiB` (`3.69 GiB`) | **`2,434 MiB` (`2.38 GiB`)** | **立省 `1,346 MiB` (`-35.6%`)** |
| **`BS=32` 满载并发显存** | `4,496 MiB` (`4.39 GiB`) | **`3,134 MiB` (`3.06 GiB`)** | **立省 `1,362 MiB`** |
| **CUDA 解码吞吐 (`BS=1` / `BS=32`)** | `249.1` / `4,235.5 tok/s` | **`287.4` / `4,476.2 tok/s`** | **单路提速 `+15.4%`** |
| **8 大权威榜平均 `COMET-22`** | `84.64` | **`84.68`** | **`+0.04`（零精度损失）** |

---

## 6. 开源机器翻译权威榜单横向评测（`6,231` 句 × 8 子集）

官方 **`COMET-22`（`Unbabel/wmt22-comet-da`）/ `spBLEU`（`flores200`）** 实测结果：

| 评测集（句数） | **`RWKV-7 1.5B Translator (W8A16)`** | `Qwen2.5-1.5B-Instruct` | `NLLB-200-1.3B` | `Qwen2.5-3B-Instruct (3.1B)` | `RWKV-7 7.2B Base` |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **`FLORES-200 EN→ZH`** (`1,012`) | **`87.25` / `33.72`** | `86.69` / `28.56` | `76.86` / `20.70` | `87.20` / `30.43` | `53.90` / `14.15` |
| **`FLORES-200 JA→ZH`** (`1,012`) | **`86.16` / `22.82`** | `85.50` / `20.04` | `77.18` / `15.82` | `86.22` / `21.17` | `47.07` / `7.81` |
| **`WMT24 官方 EN→ZH`** (`997`) | **`82.72` / `33.09`** | `81.19` / `27.13` | `69.38` / `20.10` | `82.24` / `29.81` | `51.49` / `14.81` |
| **`WMT24 官方 JA→ZH`** (`721`) | **`81.57` / `23.68`** | `78.39` / `17.52` | `63.39` / `11.02` | `80.45` / `20.91` | `53.61` / `10.39` |
| **`FLORES-200 ZH→EN`** (`1,012`) | **`86.33` / `31.07`** (全场 `#1 spBLEU`) | `85.90` / `27.21` | `85.67` / `30.99` | **`86.44`** / `30.29` | `55.25` / `10.56` |
| **`WMT23 官方 ZH→EN`** (`1,000`) | **`79.15` / `25.63`** (全场 `#1 spBLEU`) | `78.72` / `19.79` | `76.01` / `21.56` | **`79.19`** / `22.62` | `51.93` / `8.52` |
| **`WebSTEM (<xN/>+公式)`** (`277`) | **`87.10` / `56.16`** (`97.7%` 标签守恒) | `85.00` / `38.80` (`18.6%` 标签) | `77.65` / `24.84` | `85.91` / `45.40` (`58.1%` 标签) | `63.78` / `35.89` |
| **`ACG / 轻小说 / Galgame`** (`200`) | **`87.16` / `51.07`** | `79.58` / `18.94` | `64.62` / `8.17` | `82.40` / `23.42` | `63.55` / `11.52` |
| **8 榜平均 `COMET-22`** (`6,231`) | **`84.68`** | `82.62` | `73.85` | `83.76` | `55.07` |

---

## 7. 开源协议

本项目基于 **[Apache-2.0 协议](LICENSE)** 开源，底层基座与视觉组件致敬 **[BlinkDL/RWKV-LM](https://github.com/BlinkDL/RWKV-LM)**（`rwkv7-g1n-1.5b`）、**[rwkv_lightning_cuda](https://github.com/Alic-Li/rwkv_lightning_cuda)**、**[comic-text-and-bubble-detector](https://huggingface.co/ogkalu/comic-text-and-bubble-detector)** 与 **[Manga-OCR](https://github.com/kha-white/manga-ocr)**。
