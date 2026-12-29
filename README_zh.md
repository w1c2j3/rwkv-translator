# RWKV-7 1.5B 极速并行双语翻译器（`中 ↔ 英` & `日 → 中`）

**[English](README.md)** | **简体中文**

[![HuggingFace 权重](https://img.shields.io/badge/%F0%9F%A4%97%20Weights-RWKV--OpenWorks%2FRWKV7--1.5B--Translator-indigo)](https://huggingface.co/RWKV-OpenWorks/RWKV7-1.5B-Translator)
[![开源协议](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)
[![W8A16 显存占用](https://img.shields.io/badge/W8A16-1.60%20GiB%20%7C%202.38%20GiB%20%E6%98%BE%E5%AD%98-success)](#4-bf16-与-w8a16-量化体积与性能对比)
[![生态兼容](https://img.shields.io/badge/API-%E6%B5%8F%E8%A7%88%E5%99%A8%E5%B9%B6%E5%8F%91%20%7C%20DeepL%20%7C%20OpenAI-purple)](#3-全生态工具无缝接入zotero--pot--bob--calibre--漫画嵌字)

完全本地私有、**零 KV-Cache 显存膨胀**、毫秒级整页扫屏的 **RWKV-7 `1.5B`（`BlinkDL/rwkv7-g1`）** 翻译系统：
1. **三语均衡 `RWKV-7 1.5B` 翻译模型（`W8A16` 仅 `1.60 GiB`，常驻显存 `2.38 GiB`）**：覆盖学术论文、开发者文档、国际新闻口语、日文轻小说与二次元对白，在 **8 大权威测试集（`6,231` 句）** 平均 `COMET-22`（`84.68`）上全面超越 `Qwen2.5-1.5B-Instruct`、`NLLB-200-1.3B` 以及 **`2 倍`参数量的 `Qwen2.5-3B-Instruct`（`83.76`）**，单卡批处理吞吐高出 **`5x–8x`**。
2. **零排版破坏的 Edge / Chrome Manifest V3 插件（`v1.0.0`）**：统一 **`Alt + A`** 智能快捷键（未选中文字=一键开关整页翻译；选中文字=悬浮气泡秒翻），原生支持 **鼠标划词快捷「译」浮标**、**双语对照 / 沉浸仅看译文** 实时切换、**站点自动翻译白名单**、**自定义术语表**，100% 保护 KaTeX/MathJax 数学公式与代码块，自动剥离日文网页 `<ruby>` 振假名。
3. **零第三方依赖的全能本地网关（`server/gateway.py`）**：内置 **SQLite WAL + 内存 LRU 跨标签页持久化缓存**（点「修译」修改后全局永久秒级生效），并在同一端口（`:18080`）原生兼容 **DeepL / DeepLX（`/v2/translate`、`/translate`）** 与 **OpenAI（`/v1/chat/completions`）** 协议，可直接驱动 **Zotero PDF 翻译**、**Pot / Bob 划词截图**、**Calibre 电子书** 与 **BallonsTranslator 漫画翻译**。

---

## 1. 一键安装与长期后台运行（支持纯原生 Windows 与 Linux）

### 方式 A：纯原生 Windows（完全不依赖 WSL，无黑框后台常驻）
环境要求：NVIDIA 显卡（CUDA 12.x 驱动）+ Windows Python 3.10+。
```powershell
git clone https://github.com/w1c2j3/rwkv-translator.git D:\RWKV-Translator
cd D:\RWKV-Translator
powershell -ExecutionPolicy Bypass -File .\scripts\setup_windows.ps1
```
*(国内网络会自动回退至 `https://hf-mirror.com` 满速拉取 `1.60 GiB` 的 `W8A16` 权重与预编译 `rwkv_lighting_cuda.exe`，无需本地安装 C++ 编译器。)*
- **开启无窗口后台守护 + 开机自动常驻**：
  ```powershell
  powershell -NoProfile -ExecutionPolicy Bypass -File D:\RWKV-Translator\service_win.ps1 enable-autostart
  powershell -NoProfile -ExecutionPolicy Bypass -File D:\RWKV-Translator\service_win.ps1 start
  ```
- **查看状态 / 一键停止并释放显存**：将结尾参数换为 `status` 或 `stop`（或双击 `关闭RWKV本地翻译后端.cmd`）。

### 方式 B：Linux / WSL2
```bash
git clone https://github.com/w1c2j3/rwkv-translator.git
cd rwkv-translator
./scripts/setup_and_download.sh
./scripts/start_local_stack.sh
```

---

## 2. 安装 Edge / Chrome 浏览器插件

1. 打开 `edge://extensions`（或 `chrome://extensions`），开启 **开发人员模式**。
2. 点击 **加载解压缩的扩展**，选择项目下的 `extension` 文件夹（如 `D:\RWKV-Translator\extension`）。
3. 核心操作体验：
   - **整页智能双向翻译**：不选中文字直接按 **`Alt + A`**（外文网页自动译为简体中文；中文网页自动译为地道英文；已打开的旧标签页首次按键会自动注入脚本，无需按 `F5`）。
   - **划词秒翻**：用鼠标框选任意中 / 英 / 日段落，点击光标旁弹出的 **`译`** 小图标，或直接按 **`Alt + A`**。
   - **双语对照 / 沉浸仅看译文**：在插件弹窗可随时切换排版模式（「仅看译文」模式下悬停译文即可查看原文句子）。
   - **站点自动开启 & 自定义术语表**：在弹窗勾选「在此网站自动开启网页翻译」，或在高级设置中填写 `原文=译文` 专属词条。
   - **人工修译即时生效**：悬停译文点击 **`修译`**，修改结果立即写入本地 SQLite 持久缓存（跨刷新永久生效）并追加至 `data/feedback.jsonl`。

---

## 3. 全生态工具无缝接入（Zotero / Pot / Bob / Calibre / 漫画嵌字）

本地 `:18080` 网关启动后，无需额外启动任何服务即可直接填入以下软件：

| 软件 / 插件 | 协议选择 | 接口地址填写 | 模型名 / 密钥 |
| :--- | :--- | :--- | :--- |
| **Zotero 7**（`zotero-pdf-translate` 论文 PDF 划词） | DeepLX（或 DeepL） | `http://127.0.0.1:18080/translate` | 密钥留空 |
| **Pot / Bob**（桌面全局划词 & 截图 OCR 翻译） | DeepLX | `http://127.0.0.1:18080/translate` | 密钥留空 |
| **Calibre 电子书翻译** / **BallonsTranslator 漫画翻译** | OpenAI 兼容接口 | Base URL: `http://127.0.0.1:18080/v1` | 模型填 `rwkv7-1.5b-translator` |

---

## 4. `BF16` 与 `W8A16` 量化体积与性能对比

| 指标 | `BF16` (`.pth`) | **`W8A16` 量化版 (`.w8a16.rwkvq`)** | 变化 |
| :--- | :---: | :---: | :---: |
| **磁盘体积** | `2,914.0 MiB` (`2.85 GiB`) | **`1,634.8 MiB` (`1.60 GiB`)** | **`-43.9%`** |
| **空闲常驻显存** | `3,780 MiB` (`3.69 GiB`) | **`2,434 MiB` (`2.38 GiB`)** | **立省 `1,346 MiB` (`-35.6%`)** |
| **`BS=32` 满载并发显存** | `4,496 MiB` (`4.39 GiB`) | **`3,134 MiB` (`3.06 GiB`)** | **立省 `1,362 MiB`** |
| **CUDA 解码吞吐 (`BS=1` / `BS=32`)** | `249.1` / `4,235.5 tok/s` | **`287.4` / `4,476.2 tok/s`** | **单路提速 `+15.4%`** |
| **8 大权威榜平均 `COMET-22`** | `84.64` | **`84.68`** | **`+0.04`（零精度损失）** |

---

## 5. 开源机器翻译权威榜单横向评测（`6,231` 句 × 8 子集）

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

## 6. 开源协议

本项目基于 **[Apache-2.0 协议](LICENSE)** 开源，底层基座致敬 **[BlinkDL/RWKV-LM](https://github.com/BlinkDL/RWKV-LM)**（`rwkv7-g1n-1.5b`）与高性能推理引擎 **[rwkv_lightning_cuda](https://github.com/Alic-Li/rwkv_lightning_cuda)**。
