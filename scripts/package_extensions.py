#!/usr/bin/env python3
"""
Builds v1.2.0 Browser Extension distribution packages for:
  1. Chromium Desktop & Android (`Edge`, `Chrome`, `Lemur Browser 狐猴`, `Kiwi Browser`)
  2. Firefox Desktop & Firefox for Android (`gecko` + `gecko_android` MV3 manifest)
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXT_DIR = ROOT / "extension"
DIST_DIR = ROOT / "dist"


def collect_extension_files() -> list[Path]:
    files: list[Path] = []
    for p in sorted(EXT_DIR.rglob("*")):
        if p.is_file() and not p.name.startswith("."):
            files.append(p)
    return files


def build_packages() -> tuple[Path, Path]:
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    base_manifest = json.loads((EXT_DIR / "manifest.json").read_text(encoding="utf-8"))
    ver = base_manifest.get("version", "1.2.0")
    all_files = collect_extension_files()

    chromium_zip = DIST_DIR / f"rwkv7-browser-extension-chromium-edge-android-v{ver}.zip"
    with zipfile.ZipFile(chromium_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for f in all_files:
            zf.write(f, f.relative_to(EXT_DIR).as_posix())

    ff_manifest = dict(base_manifest)
    ff_manifest["background"] = {
        "scripts": ["background.js"],
        "service_worker": "background.js",
    }
    ff_manifest["browser_specific_settings"] = {
        "gecko": {
            "id": "rwkv7-translator@rwkv-openworks.org",
            "strict_min_version": "121.0",
        },
        "gecko_android": {
            "strict_min_version": "121.0",
        },
    }

    firefox_zip = DIST_DIR / f"rwkv7-browser-extension-firefox-android-v{ver}.zip"
    with zipfile.ZipFile(firefox_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for f in all_files:
            rel = f.relative_to(EXT_DIR).as_posix()
            if rel == "manifest.json":
                zf.writestr("manifest.json", json.dumps(ff_manifest, ensure_ascii=False, indent=2) + "\n")
            else:
                zf.write(f, rel)

    print(f"[OK] Built Chromium (PC + Android Edge/Lemur/Kiwi): {chromium_zip}")
    print(f"[OK] Built Firefox (PC + Firefox for Android)     : {firefox_zip}")
    return chromium_zip, firefox_zip


if __name__ == "__main__":
    build_packages()
