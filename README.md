# RWKV-7 1.5B Parallel Webpage, Raw Manga & Doujinshi Translator (`EN ↔ ZH` & `JA → ZH`)

**English** | **[简体中文](README_zh.md)**

[![Release](https://img.shields.io/badge/Release-v1.2.0-ff4d94)](https://github.com/w1c2j3/rwkv-translator/releases)
[![HuggingFace Model](https://img.shields.io/badge/%F0%9F%A4%97%20Weights-RWKV--OpenWorks%2FRWKV7--1.5B--Translator-indigo)](https://huggingface.co/RWKV-OpenWorks/RWKV7-1.5B-Translator)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)
[![W8A16 Footprint](https://img.shields.io/badge/W8A16-1.60%20GiB%20%7C%202.38%20GiB%20VRAM-success)](#6-bf16-vs-w8a16-quantization-footprint)
[![APIs](https://img.shields.io/badge/API-Browser%20Batch%20%7C%20Manga%20OCR%20%7C%20DeepL%20%7C%20OpenAI-purple)](#5-universal-ecosystem-integration-zotero--pot--bob--calibre--manga)

A 100% private, uncensored local, zero-KV-cache **RWKV-7 `1.5B` (`BlinkDL/rwkv7-g1`)** webpage, raw manga & doujinshi (`同人志 / 本子`) translation stack combining:
1. **`RWKV-7 1.5B` Trilingual Model (`W8A16`, `1.60 GiB`)**: Supports smart bidirectional `EN ↔ ZH` and `JA → ZH` across academic papers, developer documentation, news, light novels, raw manga, doujinshi, and Galgame/ACG dialogue—outperforming `Qwen2.5-1.5B-Instruct`, `NLLB-200-1.3B`, and **`2x`-larger `Qwen2.5-3B-Instruct`** on 8-benchmark mean `COMET-22` (`84.68` vs `83.76`) at **`5x–8x` higher batch throughput** and **`2.38 GiB` resident VRAM**.
2. **PC & Android Browser Extension (`v1.2.0`)**:
   - **`Alt + A` Webpage & Selection Translation**: Full-page bilingual/immersive toggle when nothing is selected (and auto-activates comic typesetting on manga/doujinshi reader sites); instant floating tooltip when text is highlighted; 100% KaTeX/MathJax/inline-code/link `<xN/>` DOM preservation and Japanese `<ruby>` furigana stripping.
   - **`Alt + M` In-Browser Raw Manga, Doujinshi (`本子`, Japanese & English-First), Webtoon & Comic Pixel-Inpaint Typesetting**: Pure-ONNX speech-bubble detection + **hybrid per-bubble EN + JA OCR** (ALL-CAPS comic lettering, cross-line word de-hyphenation, dark-box auto-inversion `RapidOCR` + batched Japanese `Manga-OCR` on the same page at **`0 MiB` extra GPU VRAM**) + zero-bias `float32` gradient ink erasure (`擦字`) + geometry-adaptive vertical/horizontal Chinese typesetting (`镶字`) that **replaces the entire `<img>` or scrambled `<canvas>` in-place** (JMComic/`18comic`, `wnacg`, E-Hentai/ExHentai, Pixiv, MangaDex, Twitter/X), streamed in low-bandwidth **WebP**.
   - **Remote GPU Server & Android Touch Floating Ball *(New in `v1.2.0`)***: Deploy the model on any remote Linux/Docker GPU server or share a home Windows GPU over LAN / Tailscale / Cloudflare HTTPS Tunnel (`--api-key` auth + PNA headers), and use it directly on **Android mobile browsers** (Lemur Browser, Kiwi, Edge Android, Firefox for Android) via a draggable edge **Touch Floating Ball (`译 / 漫`)**.
3. **Universal Local Translation Gateway (`server/gateway.py`)**: Persistent SQLite WAL + RAM LRU cache (covering both text segments and whole-image SHA-256 manga pages), instant human-in-the-loop `"修译"` override, plus built-in **DeepL (`/v2/translate`, `/translate`)** and **OpenAI (`/v1/chat/completions`)** endpoints for **Zotero PDF Translate**, **Pot / Bob**, **BallonsTranslator**, and **Calibre**.

---

## Live Demo Showcase

### 1. In-Browser Raw Manga, Doujinshi & Webcomic Pixel Erasure + Scanlation Typesetting (`Alt + A` / `Alt + M` / Touch Floating Ball)
<p align="center">
  <img src="assets/demo_manga_bw.jpg" alt="RWKV-7 B&W Manga Raw vs In-Place Vertical Scanlation" width="96%" />
</p>
<p align="center">
  <img src="assets/demo_manga_color.jpg" alt="RWKV-7 Full-Color Multi-Bubble Context-Chained Scanlation" width="96%" />
</p>

### 2. Zero-DOM-Breakage Academic Webpage Bilingual Translation (`Alt + A`, 100% Formula & Link Tag Preservation)
<p align="center">
  <img src="assets/demo_arxiv_bilingual.jpg" alt="RWKV-7 arXiv Academic Webpage Bilingual Demo" width="96%" />
</p>

---

## 1. Why a `1.5B` Linear RNN for Browser & Manga Translation?

When scrolling an arXiv HTML paper, technical documentation site, or multi-bubble manga chapter, a browser dispatches **10–32 text blocks or speech bubbles simultaneously**.
- **Transformers (`Qwen2.5-1.5B / 3B`)**: Allocate per-sequence KV caches that grow linearly with sequence length and batch size, bottlenecking consumer GPU memory bandwidth and frequently corrupting inline `<x1/>..<x7/>` HTML/LaTeX placeholders (`41.9%–81.4%` tag drop rate).
- **RWKV-7 `1.5B` (`W8A16` + Native CUDA Graph)**: Constant-size recurrent state (`O(1)` memory per sequence regardless of length), **`2.38 GiB` idle VRAM** (`3.06 GiB` active at `BS=32`), **`4,476 tok/s`** batched decode throughput, and **`97.7%–100%` `<xN/>` placeholder conservation**.

```mermaid
flowchart LR
    Ext["Chrome / Edge Extension v1.1\n(Alt+A Webpage | Alt+M Manga)"] -->|"POST /v1/translate/batch\nPOST /v1/translate/manga_image"| GW["Universal Gateway (:18080)"]
    Zot["Zotero / Pot / Bob"] -->|"POST /v2/translate"| GW
    OAI["Calibre / BallonsTranslator / SDK"] -->|"POST /v1/chat/completions"| GW
    GW <-->|"0-ms Text & Image SHA-256 Hit"| SQL[("SQLite WAL + RAM LRU Cache")]
    GW -->|"Pure CPU ONNX (~330 ms, 0 VRAM)"| OCR["RT-DETR-v2 Bubble Detector\n+ Batched Manga-OCR / RapidOCR"]
    GW -->|"Fused Parallel Batch (Keep-Alive)"| CUDA["rwkv_lighting_cuda (:18060)\nW8A16 + Native CUDA Graph (2.38 GiB VRAM)"]
```

---

## 2. Quick Start (1-Click Native Windows or Linux)

### Option A: Pure Native Windows (No WSL Required)
Requires an NVIDIA GPU (CUDA 12.x driver) and Python 3.10+.
```powershell
git clone https://github.com/w1c2j3/rwkv-translator.git D:\RWKV-Translator
cd D:\RWKV-Translator
powershell -ExecutionPolicy Bypass -File .\scripts\setup_windows.ps1
```
*(Automatically installs `rwkv_lighting_cuda.exe`, `1.60 GiB` `W8A16` weight, and `175.7 MiB` `manga_vision` ONNX models—with automatic `https://hf-mirror.com` fallback in Mainland China.)*
- **24/7 Windowless Background Daemon (Recommended)**:
  ```powershell
  powershell -NoProfile -ExecutionPolicy Bypass -File D:\RWKV-Translator\service_win.ps1 enable-autostart
  powershell -NoProfile -ExecutionPolicy Bypass -File D:\RWKV-Translator\service_win.ps1 start
  ```
  *(Check status with `... service_win.ps1 status`; stop & release VRAM anytime with `... service_win.ps1 stop`.)*

### Option B: Linux / WSL2 Local Stack
```bash
git clone https://github.com/w1c2j3/rwkv-translator.git
cd rwkv-translator
./scripts/setup_and_download.sh
./scripts/start_local_stack.sh
```

### Option C: Remote GPU Server Deployment (For Remote PCs & Android Phones, `v1.2.0`)
- **1-Command Remote Linux GPU Daemon (auto-generates persistent `API Key`, optional `--tunnel` for instant Cloudflare HTTPS URL)**:
  ```bash
  ./scripts/deploy_remote_server.sh start            # Binds 0.0.0.0:18080 & prints URL + API Key
  ./scripts/deploy_remote_server.sh start --tunnel   # Also opens a free https://*.trycloudflare.com endpoint
  ```
- **Docker Compose Deployment**:
  ```bash
  RWKV_API_KEY=your-secret-key docker compose up -d
  ```
- **Share a Native Windows GPU Over LAN / Tailscale**:
  ```powershell
  powershell -NoProfile -ExecutionPolicy Bypass -File D:\RWKV-Translator\service_win.ps1 enable-remote
  ```
  *(Switch back to localhost-only anytime with `disable-remote`.)*

---

## 3. Load the Browser Extension (Desktop Edge/Chrome & Android Browsers)

- **Desktop (Microsoft Edge / Google Chrome)**: Open `edge://extensions` (or `chrome://extensions`), enable **Developer mode**, click **Load unpacked**, and select the `extension` folder.
- **Android Mobile Browsers (Lemur Browser / Kiwi / Edge Android / Firefox for Android)**:
  1. Install `rwkv7-browser-extension-chromium-edge-android-v1.2.0.zip` (or `rwkv7-browser-extension-firefox-android-v1.2.0.zip` on Firefox for Android) from Releases.
  2. Open the extension popup → **网关连接 (Remote Gateway)**, enter your remote server URL + `API Key`, and tap **测速 (Test)** to verify latency & authentication.
  3. On any webpage or raw manga site, tap the right-edge **`译` Touch Floating Ball** to toggle **Webpage Bilingual**, **Full-Chapter Manga Inpainting**, or **Raw Peek Comparison** with one thumb!

---

## 4. In-Browser Raw Manga, Doujinshi & `<canvas>` Speech-Bubble Translation (`v1.2.0`)

Translate raw Japanese manga, doujinshi (`同人志 / 本子`, both Japanese raw and English-first scanlations), long-strip webtoons, and Western comics directly inside the webpage with 100% private local inference:
- **Full-Chapter Scroll Preload (`Alt + M`)**: Press **`Alt + M`** (or click **`开启 / 关闭 生肉漫画图片嵌字`** in the popup) to automatically detect, OCR, translate, and typeset every comic image or `<canvas>` as you scroll (`1500 px` lookahead queue).
- **Single-Image On-Demand (`漫译` Hover Pill / Right-Click)**: Hover any comic image or `<canvas>` and click the top-right **`漫译`** pill (or right-click → **`RWKV 漫译`**) to erase the original Japanese/English strokes and bake vertical/horizontal Chinese typesetting directly into the image (`<img>` or `<canvas>` full replacement, preserving curved bubble walls and tails); click **`看原图`** anytime to toggle back to the untouched raw page.
- **Anti-Hotlink & Scrambled `<canvas>` Support**: Automatically handles cross-origin CDN images requiring strict `Referer` headers (e.g. Pixiv `i.pximg.net`), tall vertical webtoon tiling, and MD5 horizontal-slice scrambled `<canvas>` comic pages (e.g. JMComic / `18comic`).
- **Zero Extra GPU VRAM**: Runs `ogkalu/comic-text-and-bubble-detector` (`INT8` RT-DETR-v2) + batched `Manga-OCR` (`ViT + char-BERT`) on CPU ONNX Runtime (`~330 ms/page`), keeping total GPU VRAM locked at **`2.38 GiB`**.

---

## 5. Universal Ecosystem Integration (Zotero / Pot / Bob / Calibre / Manga)

Once `:18080` is running, external apps can share the exact same `2.38 GiB` local engine:

| Application | Protocol / Plugin | Endpoint URL | Model / Auth |
| :--- | :--- | :--- | :--- |
| **Zotero 7** (`zotero-pdf-translate`) | DeepLX / Custom DeepL | `http://127.0.0.1:18080/translate` (or `/v2/translate`) | Leave API key blank |
| **Pot / Bob** (Desktop Selection & OCR) | DeepLX / OpenAI | `http://127.0.0.1:18080/translate` | Leave API key blank |
| **Calibre E-book Translator** / **BallonsTranslator** | OpenAI Compatible | Base URL: `http://127.0.0.1:18080/v1` | Model: `rwkv7-1.5b-translator` |

---

## 6. `BF16` vs `W8A16` Quantization Footprint

| Metric | `BF16` (`.pth`) | `W8A16` (`.w8a16.rwkvq`) | Delta |
| :--- | :---: | :---: | :---: |
| **Disk Size** | `2,914.0 MiB` (`2.85 GiB`) | **`1,634.8 MiB` (`1.60 GiB`)** | **`-43.9%`** |
| **Idle Resident VRAM** | `3,780 MiB` (`3.69 GiB`) | **`2,434 MiB` (`2.38 GiB`)** | **`-1,346 MiB` (`-35.6%`)** |
| **Active `BS=32` VRAM** | `4,496 MiB` (`4.39 GiB`) | **`3,134 MiB` (`3.06 GiB`)** | **`-1,362 MiB`** |
| **Decode Throughput (`BS=1` / `BS=32`)** | `249.1` / `4,235.5 tok/s` | **`287.4` / `4,476.2 tok/s`** | **`+15.4%` (`BS=1`)** |
| **8-Split Mean `COMET-22` (`6,231` sents)** | `84.64` | **`84.68`** | **`+0.04` (Zero-loss parity)** |

---

## 7. Open-Source MT Leaderboard (`6,231` Sentences × 8 Benchmarks)

Official **`COMET-22` (`Unbabel/wmt22-comet-da`) / `spBLEU` (`flores200`)**:

| Benchmark (`N` sents) | **`RWKV-7 1.5B Translator (W8A16)`** | `Qwen2.5-1.5B-Instruct` | `NLLB-200-1.3B` | `Qwen2.5-3B-Instruct (3.1B)` | `RWKV-7 7.2B Base` |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **`FLORES-200 EN→ZH`** (`1,012`) | **`87.25` / `33.72`** | `86.69` / `28.56` | `76.86` / `20.70` | `87.20` / `30.43` | `53.90` / `14.15` |
| **`FLORES-200 JA→ZH`** (`1,012`) | **`86.16` / `22.82`** | `85.50` / `20.04` | `77.18` / `15.82` | `86.22` / `21.17` | `47.07` / `7.81` |
| **`WMT24 Official EN→ZH`** (`997`) | **`82.72` / `33.09`** | `81.19` / `27.13` | `69.38` / `20.10` | `82.24` / `29.81` | `51.49` / `14.81` |
| **`WMT24 Official JA→ZH`** (`721`) | **`81.57` / `23.68`** | `78.39` / `17.52` | `63.39` / `11.02` | `80.45` / `20.91` | `53.61` / `10.39` |
| **`FLORES-200 ZH→EN`** (`1,012`) | **`86.33` / `31.07`** (#1 `spBLEU`) | `85.90` / `27.21` | `85.67` / `30.99` | **`86.44`** / `30.29` | `55.25` / `10.56` |
| **`WMT23 Official ZH→EN`** (`1,000`) | **`79.15` / `25.63`** (#1 `spBLEU`) | `78.72` / `19.79` | `76.01` / `21.56` | **`79.19`** / `22.62` | `51.93` / `8.52` |
| **`WebSTEM (<xN/>+LaTeX)`** (`277`) | **`87.10` / `56.16`** (`97.7%` tag) | `85.00` / `38.80` (`18.6%` tag) | `77.65` / `24.84` | `85.91` / `45.40` (`58.1%` tag) | `63.78` / `35.89` |
| **`ACG / LN / Galgame JA→ZH`** (`200`) | **`87.16` / `51.07`** | `79.58` / `18.94` | `64.62` / `8.17` | `82.40` / `23.42` | `63.55` / `11.52` |
| **8-Split Mean `COMET-22`** (`6,231`) | **`84.68`** | `82.62` | `73.85` | `83.76` | `55.07` |

---

## 8. Repository Structure

```text
rwkv-translator/
├── Dockerfile                       # Containerized CUDA 12.9 remote server image
├── docker-compose.yml               # 1-command remote GPU deployment (`docker compose up -d`)
├── assets/
│   └── rwkv_vocab_v20230424.txt     # RWKV World tokenizer vocabulary
├── extension/                       # PC & Android MV3 extension (v1.2.0: Webpage + Manga + Touch Floating Ball)
├── server/
│   ├── gateway.py                   # Universal Gateway v1.2 (Auth + PNA + WebP Manga + Batch / DeepL / OpenAI)
│   ├── manga_ocr_engine.py          # Pure-ONNX comic bubble detector + batched Manga-OCR & WebP scanlation typesetter
│   ├── data_glossary.py             # Built-in bidirectional STEM, clinical, photonics & developer glossary
│   └── win_daemon.pyw               # Windowless 24/7 native Windows supervisor with hot-reload & remote config
└── scripts/
    ├── deploy_remote_server.sh      # 1-click remote Linux GPU server daemon (+ optional Cloudflare HTTPS tunnel)
    ├── package_extensions.py        # Builds Chromium (Edge/Android) & Firefox Android extension zip packages
    ├── setup_windows.ps1            # 1-click pure native Windows installer (CUDA engine + W8A16 + Manga ONNX)
    ├── setup_and_download.sh        # 1-click Linux / WSL2 installer
    ├── start_local_stack.sh         # Turnkey Linux / WSL2 launcher
    └── win/                         # Native Windows background service (`enable-remote` / `start` / `stop`)
```

---

## 9. License & Acknowledgements

Released under the **[Apache-2.0 License](LICENSE)**. Built upon **[BlinkDL/RWKV-LM](https://github.com/BlinkDL/RWKV-LM)** (`rwkv7-g1n-1.5b`), **[rwkv_lightning_cuda](https://github.com/Alic-Li/rwkv_lightning_cuda)**, **[comic-text-and-bubble-detector](https://huggingface.co/ogkalu/comic-text-and-bubble-detector)**, and **[Manga-OCR](https://github.com/kha-white/manga-ocr)**.
