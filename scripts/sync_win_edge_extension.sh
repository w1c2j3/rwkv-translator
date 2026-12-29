#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WIN_DEST="${WIN_EXT_DIR:-/mnt/d/RWKV-Translator/extension}"
mkdir -p "$WIN_DEST"
rsync -a --delete "${ROOT}/extension/" "${WIN_DEST}/"
echo "Synced extension to: ${WIN_DEST}"
