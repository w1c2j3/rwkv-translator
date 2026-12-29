# RWKV-7 1.5B Parallel Translator (`EN ↔ ZH` & `JA → ZH`)

**English** | **[简体中文](README_zh.md)**

[![HuggingFace Model](https://img.shields.io/badge/%F0%9F%A4%97%20Weights-RWKV--OpenWorks%2FRWKV7--1.5B--Translator-indigo)](https://huggingface.co/RWKV-OpenWorks/RWKV7-1.5B-Translator)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)
[![W8A16 Footprint](https://img.shields.io/badge/W8A16-1.60%20GiB%20%7C%202.38%20GiB%20VRAM-success)](#5-bf16-vs-w8a16-quantization-footprint)
[![APIs](https://img.shields.io/badge/API-Browser%20Batch%20%7C%20DeepL%20%7C%20OpenAI-purple)](#4-universal-ecosystem-integration-zotero--pot--bob--calibre--manga)

A private, zero-KV-cache, ultra-high-concurrency **RWKV-7 `1.5B` (`BlinkDL/rwkv7-g1`)** translation stack combining:
1. **`RWKV-7 1.5B` Trilingual Model (`W8A16`, `1.60 GiB`)**: Supports smart bidirectional `EN ↔ ZH` and `JA → ZH` across academic papers, developer documentation, news, light novels, and ACG dialogue—outperforming `Qwen2.5-1.5B-Instruct`, `NLLB-200-1.3B`, and **`2x`-larger `Qwen2.5-3B-Instruct`** on 8-benchmark mean `COMET-22` (`84.68` vs `83.76`) at **`5x–8x` higher batch throughput** and **`2.38 GiB` resident VRAM**.
2. **Non-Destructive Chrome / Edge Manifest V3 Extension (`v1.0.0`)**: One unified **`Alt + A`** hotkey (full-page bilingual/immersive toggle when nothing is selected; floating instant tooltip when text is highlighted), 100% KaTeX/MathJax/inline-code/link `<xN/>` DOM preservation, Japanese `<ruby>` furigana stripping, per-domain auto-translate, and custom user glossaries.
3. **Universal Local Translation Gateway (`server/gateway.py`, Zero-Dependency Python Stdlib)**: Persistent SQLite WAL + RAM LRU translation cache, instant human-in-the-loop `"修译"` override, plus built-in **DeepL (`/v2/translate`, `/translate`)** and **OpenAI (`/v1/chat/completions`)** endpoints for **Zotero PDF Translate**, **Pot / Bob**, **BallonsTranslator**, and **Calibre**.

---

## 1. Why a `1.5B` Linear RNN for Browser & Document Translation?

When scrolling an arXiv HTML paper, technical documentation site, or Japanese web novel, a browser dispatches **15–32 paragraphs simultaneously**.
- **Transformers (`Qwen2.5-1.5B / 3B`)**: Allocate per-sequence KV caches that grow linearly with sequence length and batch size, bottlenecking consumer GPU memory bandwidth and frequently corrupting inline `<x1/>..<x7/>` HTML/LaTeX placeholders (`41.9%–81.4%` tag drop rate).
- **RWKV-7 `1.5B` (`W8A16` + Native CUDA Graph)**: Constant-size recurrent state (`O(1)` memory per sequence regardless of length), **`2.38 GiB` idle VRAM** (`3.06 GiB` active at `BS=32`), **`4,476 tok/s`** batched decode throughput, and **`97.7%–100%` `<xN/>` placeholder conservation**.

```mermaid
flowchart LR
    Ext["Chrome / Edge MV3 Extension (Alt+A)"] -->|"POST /v1/translate/batch"| GW["Universal Gateway (:18080)"]
    Zot["Zotero / Pot / Bob"] -->|"POST /v2/translate"| GW
    OAI["Calibre / BallonsTranslator / SDK"] -->|"POST /v1/chat/completions"| GW
    GW <-->|"0-ms Hit & Instant Override"| SQL[("SQLite WAL + RAM LRU Cache")]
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
*(In Mainland China, `setup_windows.ps1` automatically falls back to `https://hf-mirror.com` for full-speed weight download.)*
- **24/7 Windowless Background Daemon (Recommended)**:
  ```powershell
  powershell -NoProfile -ExecutionPolicy Bypass -File D:\RWKV-Translator\service_win.ps1 enable-autostart
  powershell -NoProfile -ExecutionPolicy Bypass -File D:\RWKV-Translator\service_win.ps1 start
  ```
  *(Check status with `... service_win.ps1 status`; stop & release VRAM anytime with `... service_win.ps1 stop`.)*

### Option B: Linux / WSL2
```bash
git clone https://github.com/w1c2j3/rwkv-translator.git
cd rwkv-translator
./scripts/setup_and_download.sh
./scripts/start_local_stack.sh
```

---

## 3. Load the Browser Extension (Microsoft Edge / Google Chrome)

1. Open `edge://extensions` (or `chrome://extensions`) and enable **Developer mode**.
2. Click **Load unpacked** and select the `extension` folder (e.g. `D:\RWKV-Translator\extension` or `./extension`).
3. Use **`Alt + A`** anywhere:
   - **No text selected + `Alt + A`** $\rightarrow$ Toggles full-page translation (**EN / JA pages $\rightarrow$ Simplified Chinese**; **Chinese pages $\rightarrow$ English** automatically!).
   - **Select any text + `Alt + A`** *(or click the floating **`译`** badge on mouse-up)* $\rightarrow$ Instant floating tooltip translation.
   - **Display modes**: Switch live between **Bilingual (`双语对照`)** and **Immersive Replace (`仅看译文`, hover to peek original)** in the popup without re-translating.
   - **Per-domain auto-translate & Custom glossary**: Check *"Auto-translate on this site"* or add `source=target` terms in the popup.
   - **Human-in-the-loop `"修译"`**: Hover any translated block and click **`修译`** to refine it—your edit immediately overrides the persistent SQLite cache and logs to `data/feedback.jsonl`.

---

## 4. Universal Ecosystem Integration (Zotero / Pot / Bob / Calibre / Manga)

Once `:18080` is running, external apps can share the exact same `2.38 GiB` local engine:

| Application | Protocol / Plugin | Endpoint URL | Model / Auth |
| :--- | :--- | :--- | :--- |
| **Zotero 7** (`zotero-pdf-translate`) | DeepLX / Custom DeepL | `http://127.0.0.1:18080/translate` (or `/v2/translate`) | Leave API key blank |
| **Pot / Bob** (Desktop Selection & OCR) | DeepLX / OpenAI | `http://127.0.0.1:18080/translate` | Leave API key blank |
| **Calibre E-book Translator** / **BallonsTranslator** | OpenAI Compatible | Base URL: `http://127.0.0.1:18080/v1` | Model: `rwkv7-1.5b-translator` |

---

## 5. `BF16` vs `W8A16` Quantization Footprint

| Metric | `BF16` (`.pth`) | `W8A16` (`.w8a16.rwkvq`) | Delta |
| :--- | :---: | :---: | :---: |
| **Disk Size** | `2,914.0 MiB` (`2.85 GiB`) | **`1,634.8 MiB` (`1.60 GiB`)** | **`-43.9%`** |
| **Idle Resident VRAM** | `3,780 MiB` (`3.69 GiB`) | **`2,434 MiB` (`2.38 GiB`)** | **`-1,346 MiB` (`-35.6%`)** |
| **Active `BS=32` VRAM** | `4,496 MiB` (`4.39 GiB`) | **`3,134 MiB` (`3.06 GiB`)** | **`-1,362 MiB`** |
| **Decode Throughput (`BS=1` / `BS=32`)** | `249.1` / `4,235.5 tok/s` | **`287.4` / `4,476.2 tok/s`** | **`+15.4%` (`BS=1`)** |
| **8-Split Mean `COMET-22` (`6,231` sents)** | `84.64` | **`84.68`** | **`+0.04` (Zero-loss parity)** |

---

## 6. Open-Source MT Leaderboard (`6,231` Sentences × 8 Benchmarks)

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

## 7. Repository Structure

```text
rwkv-translator/
├── assets/
│   └── rwkv_vocab_v20230424.txt     # RWKV World tokenizer vocabulary
├── extension/                       # Chrome / Edge Manifest V3 extension (v1.0.0)
├── server/
│   ├── gateway.py                   # Zero-dependency Universal Gateway (SQLite cache + Batch/DeepL/OpenAI APIs)
│   ├── data_glossary.py             # Built-in bidirectional STEM, clinical, photonics & developer glossary
│   └── win_daemon.pyw               # Windowless 24/7 native Windows background supervisor
└── scripts/
    ├── setup_windows.ps1            # 1-click pure native Windows installer (prebuilt CUDA engine + HF weight)
    ├── setup_and_download.sh        # 1-click Linux / WSL2 installer
    ├── start_local_stack.sh         # Turnkey Linux / WSL2 launcher
    └── win/                         # Native Windows background service & start/stop launchers
```

---

## 8. License & Acknowledgements

Released under the **[Apache-2.0 License](LICENSE)**. Built upon **[BlinkDL/RWKV-LM](https://github.com/BlinkDL/RWKV-LM)** (`rwkv7-g1n-1.5b`) and **[rwkv_lightning_cuda](https://github.com/Alic-Li/rwkv_lightning_cuda)**.
