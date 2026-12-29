#!/usr/bin/env bash
# One-click Linux / WSL2 setup (v1.1.0):
#   1. Downloads RWKV-7 1.5B Translator W8A16 weight (1.60 GiB) from HuggingFace (RWKV-OpenWorks/RWKV7-1.5B-Translator)
#   2. Downloads prebuilt Linux x64 CUDA 12.9 rwkv_lighting_cuda binary (or builds from source as fallback)
#   3. Installs lightweight CPU ONNX Runtime dependencies & pre-downloads Manga Vision ONNX weights (175.7 MiB)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
mkdir -p "${ROOT}/models/manga_vision" "${ROOT}/bin"

W8_FILE="${ROOT}/models/rwkv7-g1n-1.5b-translator.w8a16.rwkvq"
EXPECTED_SHA256="ed20aba9116420ed8ce4bc8b085e0a759aaa4527a9bfd5e0094f2269291d659e"
HF_REPO="${HF_REPO:-RWKV-OpenWorks/RWKV7-1.5B-Translator}"
HF_ENDPOINT="${HF_ENDPOINT:-https://huggingface.co}"

AUTH_ARGS=()
if [[ -n "${HF_TOKEN:-}" ]]; then
  AUTH_ARGS=(-H "Authorization: Bearer ${HF_TOKEN}")
fi

download_hf_file() {
  local repo_path="$1"
  local dest="$2"
  if [[ -s "$dest" ]]; then
    echo "  -> Already present: $dest"
    return 0
  fi
  local url="${HF_ENDPOINT%/}/${repo_path}"
  echo "  -> Downloading ${url} ..."
  if ! curl -fL --retry 3 "${AUTH_ARGS[@]}" "$url" -o "${dest}.tmp"; then
    local mirror_url="https://hf-mirror.com/${repo_path}"
    echo "  -> Retrying via mirror ${mirror_url} ..."
    curl -fL --retry 3 "${AUTH_ARGS[@]}" "$mirror_url" -o "${dest}.tmp"
  fi
  mv -f "${dest}.tmp" "$dest"
}

echo "=== [1/3] Checking W8A16 Model Weight (1.60 GiB) ==="
if [[ -s "$W8_FILE" ]]; then
  echo "  -> Already present: $W8_FILE"
else
  download_hf_file "${HF_REPO}/resolve/main/rwkv7-g1n-1.5b-translator.w8a16.rwkvq" "${W8_FILE}.verified"
  ACTUAL_SHA="$(sha256sum "${W8_FILE}.verified" | awk '{print $1}')"
  if [[ "$ACTUAL_SHA" != "$EXPECTED_SHA256" ]]; then
    echo "ERROR: SHA-256 mismatch! Expected ${EXPECTED_SHA256}, got ${ACTUAL_SHA}"
    rm -f "${W8_FILE}.verified"
    exit 1
  fi
  mv -f "${W8_FILE}.verified" "$W8_FILE"
  echo "  -> Verified SHA-256 OK: ${W8_FILE}"
fi

echo "=== [2/3] Checking Native CUDA Server (rwkv_lighting_cuda) ==="
if [[ -x "${ROOT}/bin/rwkv_lighting_cuda" ]] || command -v rwkv_lighting_cuda >/dev/null 2>&1; then
  echo "  -> rwkv_lighting_cuda binary already available."
else
  echo "  -> Downloading prebuilt Linux x64 CUDA 12.9 release (v1.8.25)..."
  TAR_URL="https://github.com/w1c2j3/rwkv_lightning_cuda/releases/download/v1.8.25/rwkv-lightning-v1.8.25-linux-x64-cuda12.9.tar.gz"
  if curl -fL --retry 2 "$TAR_URL" -o /tmp/rwkv-lightning-linux.tar.gz; then
    tar -xzf /tmp/rwkv-lightning-linux.tar.gz -C "${ROOT}/bin"
    rm -f /tmp/rwkv-lightning-linux.tar.gz
    BIN_FOUND="$(find "${ROOT}/bin" -type f -name 'rwkv_lighting_cuda' | head -n 1 || true)"
    if [[ -n "$BIN_FOUND" && "$BIN_FOUND" != "${ROOT}/bin/rwkv_lighting_cuda" ]]; then
      ln -sf "$BIN_FOUND" "${ROOT}/bin/rwkv_lighting_cuda"
    fi
    chmod +x "${ROOT}/bin/rwkv_lighting_cuda"
    echo "  -> Installed prebuilt ${ROOT}/bin/rwkv_lighting_cuda"
  else
    echo "  -> Prebuilt download failed; building from source..."
    mkdir -p "${ROOT}/third_party"
    git clone --depth 1 https://github.com/w1c2j3/rwkv_lightning_cuda.git "${ROOT}/third_party/rwkv_lightning_cuda"
    cmake -S "${ROOT}/third_party/rwkv_lightning_cuda" -B "${ROOT}/third_party/rwkv_lightning_cuda/build-server" -DCMAKE_BUILD_TYPE=Release
    cmake --build "${ROOT}/third_party/rwkv_lightning_cuda/build-server" --target rwkv_lighting_cuda -j"$(nproc)"
    cp -f "${ROOT}/third_party/rwkv_lightning_cuda/build-server/rwkv_lighting_cuda" "${ROOT}/bin/rwkv_lighting_cuda"
  fi
fi

if [[ "${SKIP_MANGA_VISION:-0}" != "1" ]]; then
  echo "=== [3/3] Setting up v1.1 Manga Bubble Detector & ONNX OCR (175.7 MiB, 0 MiB Extra VRAM) ==="
  if command -v python3 >/dev/null 2>&1; then
    python3 -m pip install --quiet onnxruntime pillow numpy rapidocr_onnxruntime 2>/dev/null || \
      python3 -m pip install --quiet --break-system-packages onnxruntime pillow numpy rapidocr_onnxruntime 2>/dev/null || \
      echo "  -> Note: auto pip install skipped; ensure onnxruntime, pillow, numpy are available in your Python env."
  fi
  download_hf_file "ogkalu/comic-text-and-bubble-detector/resolve/main/detector_int8.onnx" "${ROOT}/models/manga_vision/detector_int8.onnx"
  download_hf_file "l0wgear/manga-ocr-2025-onnx/resolve/main/encoder_model.onnx" "${ROOT}/models/manga_vision/encoder_model.onnx"
  download_hf_file "l0wgear/manga-ocr-2025-onnx/resolve/main/decoder_model.onnx" "${ROOT}/models/manga_vision/decoder_model.onnx"
  download_hf_file "l0wgear/manga-ocr-2025-onnx/resolve/main/vocab.txt" "${ROOT}/models/manga_vision/vocab.txt"
fi

echo ""
echo "Setup complete! Start the local translation stack anytime with:"
echo "  ./scripts/start_local_stack.sh"
