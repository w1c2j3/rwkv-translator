#!/usr/bin/env python3
"""
Lightweight Pure-ONNX Manga / Comic Speech-Bubble Detector, Dual-Language OCR,
and Pixel-Level Inpainting + Vertical/Horizontal Chinese Scanlation Typesetter.

Models (auto-downloaded on first use if not already in `models/manga_vision/`):
  1. `ogkalu/comic-text-and-bubble-detector` (`detector_int8.onnx`, 41.8 MiB, Apache-2.0):
     RT-DETR-v2 detector trained on 11k Manga, Webtoon, Manhua & Western Comic pages.
     Classes: 0 = bubble, 1 = text_bubble, 2 = text_free.
  2. `l0wgear/manga-ocr-2025-onnx` (`encoder_model.onnx` 21.3 MiB + `decoder_model.onnx` 112.6 MiB + `vocab.txt`):
     Batched ViT + 2-layer character BERT recognizer specialized for vertical & horizontal Japanese manga,
     furigana immunity, expressive hand-lettered fonts, and ACG punctuation (`♡`, `…`, `！？`).
  3. Optional `rapidocr_onnxruntime` (~15 MiB bundled wheel):
     Automatically activated when English / Latin comic pages are detected.
"""

from __future__ import annotations

import base64
import functools
import io
import math
import re
import threading
import time
import unicodedata
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple

RE_KANA = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")
RE_CJK = re.compile(r"[\u4e00-\u9fff]")
RE_LATIN = re.compile(r"[A-Za-z]")
RE_NOISE_ONLY = re.compile(r"^[\s\d.,;:!?()\[\]{}<>+\-*/=^_|~`@#$%&\"'\\…—–―・。「」『』【】《》、！？♡♪☆★]+$")

VISION_FILES = [
    ("ogkalu/comic-text-and-bubble-detector", "detector_int8.onnx", "detector_int8.onnx"),
    ("l0wgear/manga-ocr-2025-onnx", "encoder_model.onnx", "encoder_model.onnx"),
    ("l0wgear/manga-ocr-2025-onnx", "decoder_model.onnx", "decoder_model.onnx"),
    ("l0wgear/manga-ocr-2025-onnx", "vocab.txt", "vocab.txt"),
]

# Vertical CJK Presentation Forms for authentic right-to-left manga scanlation typesetting
VERT_CHAR_MAP: Dict[str, str] = {
    "“": "﹁",
    "”": "﹂",
    "‘": "﹃",
    "’": "﹄",
    "「": "﹁",
    "」": "﹂",
    "『": "﹃",
    "』": "﹄",
    "（": "︵",
    "）": "︶",
    "(": "︵",
    ")": "︶",
    "【": "︻",
    "】": "︼",
    "[": "︻",
    "]": "︼",
    "《": "︽",
    "》": "︾",
    "〈": "︿",
    "〉": "﹀",
    "—": "︱",
    "―": "︱",
    "–": "︱",
    "ー": "︱",
    "-": "︱",
    "…": "︙",
    "～": "≀",
    "~": "≀",
    "：": "︰",
    ":": "︰",
}
UPPER_RIGHT_PUNCT = {"，", "。", "、", ",", "."}

FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\dengb.ttf",
    "/mnt/c/Windows/Fonts/msyhbd.ttc",
    "/mnt/c/Windows/Fonts/simhei.ttf",
    "/mnt/c/Windows/Fonts/msyh.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
]


@functools.lru_cache(maxsize=64)
def _load_cjk_font(size: int):
    from PIL import ImageFont

    px = max(10, int(size))
    for fp in FONT_CANDIDATES:
        if Path(fp).exists():
            try:
                return ImageFont.truetype(fp, px)
            except Exception:
                continue
    return ImageFont.load_default()


def _strip_outer_speech_quotes(text: str, in_bubble: bool) -> str:
    """In real manga typesetting, the speech bubble itself is the quote container."""
    s = text.strip()
    if not in_bubble or len(s) < 3:
        return s
    pairs = [("“", "”"), ("「", "」"), ('"', '"')]
    for op, cl in pairs:
        if s.startswith(op) and s.endswith(cl):
            inner = s[1:-1].strip()
            # Only strip if there isn't an unclosed mid-sentence quote break
            if op == cl:
                if op not in inner:
                    return inner
            elif cl not in inner:
                return inner
    return s


def _tokenize_vertical_cells(text: str) -> List[str]:
    """Converts horizontal Chinese translation into vertical manga character cells."""
    s = re.sub(r"\.{3,}", "……", text.strip())
    s = re.sub(r"\s+", " ", s)
    cells: List[str] = []
    i = 0
    n = len(s)
    while i < n:
        two = s[i : i + 2]
        if two in ("!?", "！？", "!？", "！?"):
            cells.append("!?")
            i += 2
            continue
        if two in ("?!", "？！", "?！", "？!"):
            cells.append("?!")
            i += 2
            continue
        if two in ("!!", "！！"):
            cells.append("!!")
            i += 2
            continue
        if two in ("??", "？？"):
            cells.append("??")
            i += 2
            continue
        ch = s[i]
        if ch == " ":
            i += 1
            continue
        cells.append(VERT_CHAR_MAP.get(ch, ch))
        i += 1
    return cells


def _box_area(b: Tuple[float, float, float, float]) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _box_iou(a: Tuple[float, float, float, float], b: Tuple[float, float, float, float]) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0.0:
        return 0.0
    union = _box_area(a) + _box_area(b) - inter
    return inter / max(1e-6, union)


def _containment_ratio(inner: Tuple[float, float, float, float], outer: Tuple[float, float, float, float]) -> float:
    ix1, iy1 = max(inner[0], outer[0]), max(inner[1], outer[1])
    ix2, iy2 = min(inner[2], outer[2]), min(inner[3], outer[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    return inter / max(1e-6, _box_area(inner))


def _nms_boxes(
    dets: List[Tuple[Tuple[float, float, float, float], float]],
    iou_thresh: float = 0.45,
    contain_thresh: float = 0.82,
) -> List[Tuple[Tuple[float, float, float, float], float]]:
    ranked = sorted(dets, key=lambda x: x[1], reverse=True)
    kept: List[Tuple[Tuple[float, float, float, float], float]] = []
    for box, sc in ranked:
        if _box_area(box) < 144.0:
            continue
        drop = False
        for kbox, _ in kept:
            if _box_iou(box, kbox) >= iou_thresh or _containment_ratio(box, kbox) >= contain_thresh:
                drop = True
                break
        if not drop:
            kept.append((box, sc))
    return kept


def sort_manga_reading_order(items: List[dict], img_h: int, rtl: bool = True) -> List[dict]:
    """
    Groups speech bubbles into horizontal panel rows (by vertical overlap) and orders:
      - Top-to-bottom across panel rows;
      - Right-to-left (`rtl=True`, Japanese manga) or left-to-right (`rtl=False`, Western comic) within each row.
    """
    if len(items) <= 1:
        return items

    by_y = sorted(items, key=lambda it: (it["_box"][1] + it["_box"][3]) * 0.5)
    rows: List[List[dict]] = []
    min_band_tol = max(24.0, img_h * 0.06)

    for it in by_y:
        y1, y2 = it["_box"][1], it["_box"][3]
        cy = 0.5 * (y1 + y2)
        h = max(1.0, y2 - y1)
        placed = False
        for row in rows:
            ry1 = min(r["_box"][1] for r in row)
            ry2 = max(r["_box"][3] for r in row)
            rcy = sum(0.5 * (r["_box"][1] + r["_box"][3]) for r in row) / len(row)
            ov = min(y2, ry2) - max(y1, ry1)
            min_h = min(h, max(1.0, ry2 - ry1))
            if (ov / min_h) >= 0.28 or abs(cy - rcy) <= min_band_tol:
                row.append(it)
                placed = True
                break
        if not placed:
            rows.append([it])

    ordered: List[dict] = []
    for row in rows:
        row.sort(
            key=lambda r: (
                -(0.5 * (r["_box"][0] + r["_box"][2])) if rtl else (0.5 * (r["_box"][0] + r["_box"][2])),
                r["_box"][1],
            )
        )
        ordered.extend(row)
    return ordered


def _flood_border_connected_mask(binary_mask):
    """
    Finds all 8-connected True pixels in `binary_mask` (H, W) that touch the 1-pixel outer perimeter.
    Any dark stroke entering from outside the expanded `text_box` crop is a speech-bubble border,
    tail, or panel line — NOT an interior character! Protecting these preserves curved oval borders 100%.
    """
    import collections
    import numpy as np

    h, w = binary_mask.shape
    border_cc = np.zeros((h, w), dtype=bool)
    q = collections.deque()

    for x in range(w):
        if binary_mask[0, x]:
            border_cc[0, x] = True
            q.append((0, x))
        if binary_mask[h - 1, x] and not border_cc[h - 1, x]:
            border_cc[h - 1, x] = True
            q.append((h - 1, x))
    for y in range(1, h - 1):
        if binary_mask[y, 0]:
            border_cc[y, 0] = True
            q.append((y, 0))
        if binary_mask[y, w - 1] and not border_cc[y, w - 1]:
            border_cc[y, w - 1] = True
            q.append((y, w - 1))

    while q:
        cy, cx = q.popleft()
        y0 = max(0, cy - 1)
        y1 = min(h - 1, cy + 1)
        x0 = max(0, cx - 1)
        x1 = min(w - 1, cx + 1)
        for ny in range(y0, y1 + 1):
            for nx in range(x0, x1 + 1):
                if binary_mask[ny, nx] and not border_cc[ny, nx]:
                    border_cc[ny, nx] = True
                    q.append((ny, nx))
    return border_cc


def _erase_text_region_inplace(img, tbox: List[float], bubble_box: Optional[List[float]], in_bubble: bool) -> Tuple[int, int, int]:
    """
    Pixel-level ink erasure (擦字):
    1. Expands `tbox` by an 8-px moat so interior characters sit cleanly inside the crop perimeter,
       while any curved elliptical bubble outline passing through a corner touches the crop perimeter.
    2. Flood-fills perimeter-connected dark strokes (`_flood_border_connected_mask`) to protect
       curved bubble walls, speech tails, and panel borders with 100% geometric certainty.
    3. Dilates and fills ONLY interior text strokes with the local bubble background color.
    """
    import numpy as np
    from PIL import Image, ImageFilter

    w, h = img.size
    pad = 8
    x1 = max(0, int(math.floor(tbox[0])) - pad)
    y1 = max(0, int(math.floor(tbox[1])) - pad)
    x2 = min(w, int(math.ceil(tbox[2])) + pad)
    y2 = min(h, int(math.ceil(tbox[3])) + pad)

    if x2 - x1 < 6 or y2 - y1 < 6:
        return (255, 255, 255)

    crop = img.crop((x1, y1, x2, y2))
    arr = np.asarray(crop, dtype=np.float32)

    # Sample interior moat pixels (excluding potential border line) for accurate bubble fill color
    top_ring = arr[:3, :, :].reshape(-1, 3)
    bot_ring = arr[-3:, :, :].reshape(-1, 3)
    left_ring = arr[:, :3, :].reshape(-1, 3)
    right_ring = arr[:, -3:, :].reshape(-1, 3)
    perim = np.concatenate([top_ring, bot_ring, left_ring, right_ring], axis=0)

    perim_lum = 0.299 * perim[:, 0] + 0.587 * perim[:, 1] + 0.114 * perim[:, 2]
    is_light_bg = float(np.median(perim_lum)) >= 105.0
    if is_light_bg:
        bg_vec = np.percentile(perim, 84, axis=0)
        if in_bubble and float(np.mean(bg_vec)) >= 235.0:
            bg_vec = np.array([255.0, 255.0, 255.0], dtype=np.float32)
    else:
        bg_vec = np.percentile(perim, 16, axis=0)

    bg_rgb = (
        int(max(0, min(255, round(float(bg_vec[0]))))),
        int(max(0, min(255, round(float(bg_vec[1]))))),
        int(max(0, min(255, round(float(bg_vec[2]))))),
    )

    diff = np.max(np.abs(arr - bg_vec[None, None, :]), axis=-1)
    thresh = 32.0 if in_bubble else 36.0
    ink_bool = diff > thresh

    # Identify and protect any bubble wall / panel line connected to the crop boundary!
    wall_strong = diff > 36.0
    protected_wall = _flood_border_connected_mask(wall_strong)
    if np.any(protected_wall):
        import collections

        wall_pil = Image.fromarray((protected_wall.astype(np.uint8) * 255), mode="L").filter(ImageFilter.MaxFilter(3))
        protected_fringe = np.asarray(wall_pil) > 0
        # 4-connected flood-fill from inner core blocked by `protected_fringe` so pixels OUTSIDE the bubble wall stay 100% untouched!
        ch_h, ch_w = protected_fringe.shape
        inside_bubble = np.zeros((ch_h, ch_w), dtype=bool)
        iq = collections.deque()
        y_s, y_e = ch_h // 3, max(ch_h // 3 + 1, (2 * ch_h) // 3)
        x_s, x_e = ch_w // 3, max(ch_w // 3 + 1, (2 * ch_w) // 3)
        for sy in range(y_s, y_e):
            for sx in range(x_s, x_e):
                if not protected_fringe[sy, sx]:
                    inside_bubble[sy, sx] = True
                    iq.append((sy, sx))
        while iq:
            cy, cx = iq.popleft()
            for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                if 0 <= ny < ch_h and 0 <= nx < ch_w and not inside_bubble[ny, nx] and not protected_fringe[ny, nx]:
                    inside_bubble[ny, nx] = True
                    iq.append((ny, nx))
        interior_ink = ink_bool & inside_bubble
    else:
        protected_fringe = None
        inside_bubble = None
        interior_ink = ink_bool

    mask_img = Image.fromarray((interior_ink.astype(np.uint8) * 255), mode="L")
    mask_img = mask_img.filter(ImageFilter.MaxFilter(9))
    mask_img = mask_img.filter(ImageFilter.GaussianBlur(radius=1.0))
    alpha_arr = np.clip(np.asarray(mask_img, dtype=np.float32) * 1.5, 0.0, 255.0)
    if protected_fringe is not None:
        alpha_arr[protected_fringe] = 0.0
    if inside_bubble is not None:
        alpha_arr[~inside_bubble] = 0.0

    solid_bg = Image.new("RGB", crop.size, bg_rgb)
    cleaned = Image.composite(solid_bg, crop, Image.fromarray(alpha_arr.astype(np.uint8), mode="L"))
    img.paste(cleaned, (x1, y1))
    return bg_rgb


def _draw_centered_glyph(draw, cell_cx: float, cell_cy: float, glyph: str, font, fg_rgb, stroke_w: int, stroke_rgb, dx: float = 0.0, dy: float = 0.0) -> None:
    """Centers any glyph using its exact rendered ink bounding box (`font.getbbox`) across all CJK fonts."""
    l, t, r, b = font.getbbox(glyph)
    gx = cell_cx - 0.5 * (l + r) + dx
    gy = cell_cy - 0.5 * (t + b) + dy
    draw.text((gx, gy), glyph, font=font, fill=fg_rgb, stroke_width=stroke_w, stroke_fill=stroke_rgb)


def _typeset_vertical_chinese(
    draw,
    text: str,
    box: List[float],
    bubble_box: Optional[List[float]],
    orig_tbox: Optional[List[float]],
    fg_rgb: Tuple[int, int, int],
    stroke_rgb: Tuple[int, int, int],
    in_bubble: bool,
) -> None:
    """Renders authentic top-to-bottom, right-to-left multi-column vertical Chinese inside oval bubbles."""
    cells = _tokenize_vertical_cells(text)
    if not cells:
        return
    bx1, by1, bx2, by2 = box
    bw = max(18.0, bx2 - bx1)
    bh = max(24.0, by2 - by1)
    n = len(cells)

    # Cap max font size to natural manga dialogue proportions (~26-30px on 800-1200px page)
    natural_cap = 28
    if bubble_box is not None:
        ubw = max(24.0, bubble_box[2] - bubble_box[0])
        ubh = max(24.0, bubble_box[3] - bubble_box[1])
        natural_cap = min(32, max(15, int(round(min(ubw * 0.16, ubh * 0.105)))))
    elif orig_tbox is not None:
        otw = max(16.0, orig_tbox[2] - orig_tbox[0])
        oth = max(20.0, orig_tbox[3] - orig_tbox[1])
        natural_cap = min(30, max(14, int(round(min(otw * 0.45, oth * 0.18)))))

    max_font = min(natural_cap, max(13, int(min(bw * 0.80, bh * 0.42))))
    min_font = 11
    chosen_fs = min_font
    chosen_rows = n

    for fs in range(max_font, min_font - 1, -1):
        col_step = fs * 1.22
        row_step = fs * 1.10
        max_rows = max(1, int(bh // row_step))
        needed_cols = int(math.ceil(n / max_rows))
        balanced_rows = int(math.ceil(n / needed_cols))
        block_w = needed_cols * col_step
        block_h = min(n, balanced_rows) * row_step

        if block_w > bw * 0.94 or block_h > bh * 0.94:
            continue
        # True Ellipse Inscribed-Rectangle Constraint: ensures all 4 corners sit well inside curved oval wall!
        if in_bubble and bubble_box is not None:
            ubw = max(20.0, bubble_box[2] - bubble_box[0])
            ubh = max(20.0, bubble_box[3] - bubble_box[1])
            ellipse_norm = (block_w / (0.76 * ubw)) ** 2 + (block_h / (0.76 * ubh)) ** 2
            if ellipse_norm > 1.0:
                continue

        chosen_fs = fs
        chosen_rows = balanced_rows
        break
    else:
        col_step = chosen_fs * 1.18
        chosen_cols = max(1, min(n, int(max(1.0, bw // col_step))))
        chosen_rows = int(math.ceil(n / chosen_cols))

    font = _load_cjk_font(chosen_fs)
    small_font = _load_cjk_font(max(9, int(round(chosen_fs * 0.66))))
    col_step = chosen_fs * 1.22
    row_step = chosen_fs * 1.10

    actual_cols = int(math.ceil(n / max(1, chosen_rows)))
    tallest_rows = min(n, chosen_rows)
    block_w = actual_cols * col_step
    block_h = tallest_rows * row_step

    if in_bubble and bubble_box is not None:
        cx = 0.5 * (bubble_box[0] + bubble_box[2])
        cy = 0.5 * (bubble_box[1] + bubble_box[3])
    else:
        cx = 0.5 * (bx1 + bx2)
        cy = 0.5 * (by1 + by2)

    right_first_col_center = cx + 0.5 * block_w - 0.5 * col_step
    top_first_row_center = cy - 0.5 * block_h + 0.5 * row_step
    stroke_w = max(1, chosen_fs // 16) if in_bubble else max(2, chosen_fs // 10)

    for idx, cell in enumerate(cells):
        col_i = idx // chosen_rows
        row_i = idx % chosen_rows
        cell_cx = right_first_col_center - col_i * col_step
        cell_cy = top_first_row_center + row_i * row_step

        if len(cell) == 2 and cell in ("!?", "?!", "!!", "??"):
            _draw_centered_glyph(draw, cell_cx, cell_cy, cell, small_font, fg_rgb, stroke_w, stroke_rgb)
        elif cell in UPPER_RIGHT_PUNCT:
            _draw_centered_glyph(
                draw,
                cell_cx,
                cell_cy,
                cell,
                font,
                fg_rgb,
                stroke_w,
                stroke_rgb,
                dx=chosen_fs * 0.22,
                dy=-chosen_fs * 0.20,
            )
        else:
            _draw_centered_glyph(draw, cell_cx, cell_cy, cell, font, fg_rgb, stroke_w, stroke_rgb)


def _wrap_horizontal_lines(text: str, font, max_w: float) -> List[str]:
    lines: List[str] = []
    for para in text.splitlines() or [text]:
        para = para.strip()
        if not para:
            continue
        cur = ""
        # Tokenize into English words or single CJK characters so both wrap naturally
        tokens = re.findall(r"[A-Za-z0-9']+|\s+|.", para)
        for tok in tokens:
            cand = cur + tok
            if cur and font.getlength(cand.strip()) > max_w:
                lines.append(cur.strip())
                cur = tok.lstrip()
            else:
                cur = cand
        if cur.strip():
            lines.append(cur.strip())
    return lines or [text.strip()]


def _typeset_horizontal_chinese(draw, text: str, box: List[float], fg_rgb: Tuple[int, int, int], stroke_rgb: Tuple[int, int, int], in_bubble: bool) -> None:
    """Renders centered horizontal multi-line dialogue inside wide speech bubbles or Western comics."""
    bx1, by1, bx2, by2 = box
    bw = max(24.0, bx2 - bx1)
    bh = max(20.0, by2 - by1)

    max_font = min(38, max(12, int(min(bh * 0.58, bw * 0.35))))
    min_font = 11
    chosen_fs = min_font
    chosen_lines = [text]

    for fs in range(max_font, min_font - 1, -1):
        font = _load_cjk_font(fs)
        lines = _wrap_horizontal_lines(text, font, bw * 0.94)
        line_h = fs * 1.22
        max_lw = max((font.getlength(ln) for ln in lines), default=0.0)
        if len(lines) * line_h <= bh * 0.96 and max_lw <= bw * 0.98:
            chosen_fs = fs
            chosen_lines = lines
            break
    else:
        font = _load_cjk_font(chosen_fs)
        chosen_lines = _wrap_horizontal_lines(text, font, bw * 0.96)

    font = _load_cjk_font(chosen_fs)
    line_h = chosen_fs * 1.22
    total_h = len(chosen_lines) * line_h
    cx = 0.5 * (bx1 + bx2)
    start_y = 0.5 * (by1 + by2) - 0.5 * total_h
    stroke_w = max(1, chosen_fs // 15) if in_bubble else max(2, chosen_fs // 10)

    for i, ln in enumerate(chosen_lines):
        lw = font.getlength(ln)
        lx = cx - 0.5 * lw
        ly = start_y + i * line_h
        draw.text((lx, ly), ln, font=font, fill=fg_rgb, stroke_width=stroke_w, stroke_fill=stroke_rgb)


class MangaVisionEngine:
    """Thread-safe lazy-loaded ONNX comic bubble detector, batched OCR & pixel-level scanlation typesetter."""

    def __init__(self, model_dir: Path):
        self.model_dir = model_dir
        self._init_lock = threading.Lock()
        self._ready = False
        self._det_sess = None
        self._enc_sess = None
        self._dec_sess = None
        self._vocab: List[str] = []
        self._rapid_ocr = None
        self._rapid_tried = False

    def _ensure_files(self) -> None:
        self.model_dir.mkdir(parents=True, exist_ok=True)
        for repo, remote_fn, local_fn in VISION_FILES:
            dest = self.model_dir / local_fn
            if dest.exists() and dest.stat().st_size > 1024:
                continue
            tmp = dest.with_suffix(".tmp")
            downloaded = False
            for base_url in ("https://huggingface.co", "https://hf-mirror.com"):
                url = f"{base_url}/{repo}/resolve/main/{remote_fn}"
                try:
                    print(f"[MangaVision] Downloading {local_fn} from {url} ...", flush=True)
                    req = urllib.request.Request(url, headers={"User-Agent": "RWKV-Translator/1.1"})
                    with urllib.request.urlopen(req, timeout=180) as resp, open(tmp, "wb") as out_f:
                        while True:
                            chunk = resp.read(1024 * 256)
                            if not chunk:
                                break
                            out_f.write(chunk)
                    tmp.replace(dest)
                    downloaded = True
                    break
                except Exception as e:
                    print(f"[MangaVision] Mirror {base_url} failed for {local_fn}: {e}", flush=True)
            if not downloaded:
                raise RuntimeError(f"Failed to download {local_fn} into {self.model_dir}")

    def ensure_loaded(self) -> None:
        if self._ready:
            return
        with self._init_lock:
            if self._ready:
                return
            import onnxruntime as ort

            self._ensure_files()
            sess_opts = ort.SessionOptions()
            sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            sess_opts.intra_op_num_threads = min(8, max(2, (threading.active_count() or 4)))

            # Keep ONNX OCR on CPUExecutionProvider by default so GPU VRAM stays at 2.38 GiB for RWKV-7!
            providers = ["CPUExecutionProvider"]
            self._det_sess = ort.InferenceSession(str(self.model_dir / "detector_int8.onnx"), sess_options=sess_opts, providers=providers)
            self._enc_sess = ort.InferenceSession(str(self.model_dir / "encoder_model.onnx"), sess_options=sess_opts, providers=providers)
            self._dec_sess = ort.InferenceSession(str(self.model_dir / "decoder_model.onnx"), sess_options=sess_opts, providers=providers)
            self._vocab = (self.model_dir / "vocab.txt").read_text(encoding="utf-8").splitlines()
            self._ready = True

    def _get_rapid_ocr(self):
        if not self._rapid_tried:
            self._rapid_tried = True
            try:
                from rapidocr_onnxruntime import RapidOCR

                self._rapid_ocr = RapidOCR()
            except Exception:
                self._rapid_ocr = None
        return self._rapid_ocr

    def _detect_tiles(self, img) -> Tuple[List[Tuple[Tuple[float, float, float, float], float]], List[Tuple[Tuple[float, float, float, float], float]]]:
        """Returns (bubble_boxes, text_boxes) across single page or vertically tiled long webtoons."""
        import numpy as np
        from PIL import Image

        w, h = img.size
        tiles: List[Tuple[int, Image.Image]] = []
        if h > w * 1.85 and h > 1400:
            win_h = int(round(w * 1.4))
            stride = max(256, int(round(win_h * 0.80)))
            y0 = 0
            while y0 < h:
                y1 = min(h, y0 + win_h)
                if y1 - y0 < int(w * 0.4) and y0 > 0:
                    y0 = max(0, h - win_h)
                    y1 = h
                tiles.append((y0, img.crop((0, y0, w, y1))))
                if y1 >= h:
                    break
                y0 += stride
        else:
            tiles.append((0, img))

        raw_bubbles: List[Tuple[Tuple[float, float, float, float], float]] = []
        raw_texts: List[Tuple[Tuple[float, float, float, float], float]] = []

        for y_off, tile_img in tiles:
            tw, th = tile_img.size
            resized = tile_img.resize((640, 640), Image.BILINEAR)
            arr = np.asarray(resized, dtype=np.float32).transpose(2, 0, 1)[None, ...] / 255.0
            target_sz = np.array([[tw, th]], dtype=np.int64)
            labels, boxes, scores = self._det_sess.run(None, {"images": arr, "orig_target_sizes": target_sz})
            for lb, bx, sc in zip(labels[0], boxes[0], scores[0]):
                sc_f = float(sc)
                if sc_f < 0.36:
                    continue
                x1 = max(0.0, min(float(w), float(bx[0])))
                y1 = max(0.0, min(float(h), float(bx[1]) + y_off))
                x2 = max(0.0, min(float(w), float(bx[2])))
                y2 = max(0.0, min(float(h), float(bx[3]) + y_off))
                if (x2 - x1) < 12 or (y2 - y1) < 12:
                    continue
                if int(lb) == 0 and sc_f >= 0.45:
                    raw_bubbles.append(((x1, y1, x2, y2), sc_f))
                elif int(lb) in (1, 2):
                    raw_texts.append(((x1, y1, x2, y2), sc_f))

        bubbles = _nms_boxes(raw_bubbles, iou_thresh=0.50, contain_thresh=0.88)
        texts = _nms_boxes(raw_texts, iou_thresh=0.42, contain_thresh=0.82)

        # Fallback: if a high-confidence speech bubble had no inner text_bubble detected, probe its inner 76% core
        for bbox, bsc in bubbles:
            if bsc < 0.65:
                continue
            has_inner = any(_containment_ratio(tbox, bbox) >= 0.45 or _box_iou(tbox, bbox) >= 0.25 for tbox, _ in texts)
            if not has_inner:
                bw, bh = bbox[2] - bbox[0], bbox[3] - bbox[1]
                core = (bbox[0] + bw * 0.12, bbox[1] + bh * 0.10, bbox[2] - bw * 0.12, bbox[3] - bh * 0.10)
                if _box_area(core) >= 225.0:
                    texts.append((core, bsc * 0.8))

        return bubbles, texts[:36]

    def _run_batched_manga_ocr(self, crops: List) -> List[str]:
        import numpy as np
        from PIL import Image

        if not crops:
            return []
        px_list = []
        for c in crops:
            g = c.convert("L").convert("RGB").resize((224, 224), Image.BILINEAR)
            arr = (np.asarray(g, dtype=np.float32).transpose(2, 0, 1) / 255.0 - 0.5) / 0.5
            px_list.append(arr)
        batch_px = np.stack(px_list, axis=0)
        enc_hidden = self._enc_sess.run(None, {"pixel_values": batch_px})[0]

        bs = len(crops)
        ids = np.full((bs, 1), 2, dtype=np.int64)
        done = np.zeros(bs, dtype=bool)
        for _ in range(110):
            logits = self._dec_sess.run(None, {"input_ids": ids, "encoder_hidden_states": enc_hidden})[0]
            nxt = np.argmax(logits[:, -1, :], axis=-1)
            nxt = np.where(done, 0, nxt)
            ids = np.concatenate([ids, nxt[:, None]], axis=1)
            done |= (nxt == 3) | (nxt == 0)
            if bool(np.all(done)):
                break

        out_texts: List[str] = []
        vlen = len(self._vocab)
        for i in range(bs):
            chars: List[str] = []
            for tid in ids[i, 1:]:
                t_int = int(tid)
                if t_int in (0, 3):
                    break
                if 0 <= t_int < vlen:
                    tok = self._vocab[t_int]
                    if tok in ("[CLS]", "[SEP]", "[PAD]", "[UNK]"):
                        continue
                    if tok.startswith("##"):
                        tok = tok[2:]
                    chars.append(tok)
            txt = unicodedata.normalize("NFKC", "".join(chars))
            txt = re.sub(r"\.{3,}", "…", txt).strip()
            out_texts.append(txt)
        return out_texts

    def _run_english_ocr_crop(self, crop) -> str:
        import numpy as np
        from PIL import ImageOps

        rocr = self._get_rapid_ocr()
        if rocr is None:
            return ""
        padded = ImageOps.expand(crop.convert("RGB"), border=16, fill=(255, 255, 255))
        res, _ = rocr(np.asarray(padded))
        if not res:
            return ""
        lines = sorted(res, key=lambda r: (min(pt[1] for pt in r[0]), min(pt[0] for pt in r[0])))
        joined = " ".join(str(r[1]).strip() for r in lines if float(r[2]) >= 0.45 and str(r[1]).strip())
        letters = RE_LATIN.findall(joined)
        if len(letters) >= 5 and sum(1 for c in letters if c.isupper()) / len(letters) >= 0.75:
            joined = joined.capitalize()
            joined = re.sub(r"([.!?]\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), joined)
            joined = re.sub(r"\bi\b", "I", joined)
        return joined.strip()

    def extract_bubbles(self, image_bytes: bytes, source_lang: str = "auto") -> Tuple[List[dict], dict]:
        """
        Detects and OCRs all speech bubbles in `image_bytes`.
        Returns (ordered_bubble_dicts, timing_meta).
        """
        from PIL import Image

        t0 = time.perf_counter()
        self.ensure_loaded()
        img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        w, h = img.size

        t_det0 = time.perf_counter()
        bubbles, text_dets = self._detect_tiles(img)
        det_ms = round((time.perf_counter() - t_det0) * 1000.0, 1)
        if not text_dets:
            return [], {"width": w, "height": h, "det_ms": det_ms, "ocr_ms": 0.0, "bubbles": 0}

        # Count how many text boxes fall inside each bubble so single-text bubbles can use comfortable inner width
        bubble_member_counts: Dict[int, int] = {}
        matched_bubble_idx: List[Optional[int]] = []
        for tbox, _ in text_dets:
            best_bi: Optional[int] = None
            best_cont = 0.0
            for bi, (bbox, _) in enumerate(bubbles):
                c_ratio = _containment_ratio(tbox, bbox)
                if c_ratio > best_cont and c_ratio >= 0.55:
                    best_cont = c_ratio
                    best_bi = bi
            matched_bubble_idx.append(best_bi)
            if best_bi is not None:
                bubble_member_counts[best_bi] = bubble_member_counts.get(best_bi, 0) + 1

        crops = []
        typeset_boxes: List[Tuple[float, float, float, float]] = []
        enclosing_bubbles: List[Optional[Tuple[float, float, float, float]]] = []

        for (tbox, _), best_bi in zip(text_dets, matched_bubble_idx):
            pad_x = min(10.0, (tbox[2] - tbox[0]) * 0.06 + 3.0)
            pad_y = min(10.0, (tbox[3] - tbox[1]) * 0.06 + 3.0)
            cx1 = max(0, int(round(tbox[0] - pad_x)))
            cy1 = max(0, int(round(tbox[1] - pad_y)))
            cx2 = min(w, int(round(tbox[2] + pad_x)))
            cy2 = min(h, int(round(tbox[3] + pad_y)))
            crops.append(img.crop((cx1, cy1, cx2, cy2)))

            best_b = bubbles[best_bi][0] if best_bi is not None else None
            enclosing_bubbles.append(best_b)

            tw_box = tbox[2] - tbox[0]
            th_box = tbox[3] - tbox[1]
            rx1 = max(0.0, tbox[0] - tw_box * 0.08)
            ry1 = max(0.0, tbox[1] - th_box * 0.04)
            rx2 = min(float(w), tbox[2] + tw_box * 0.08)
            ry2 = min(float(h), tbox[3] + th_box * 0.04)

            if best_b is not None:
                bw = best_b[2] - best_b[0]
                bh = best_b[3] - best_b[1]
                # Safe inner core of an elliptical/rounded speech bubble (inscribed safe rectangle ~68% W x 74% H)
                sx1 = best_b[0] + bw * 0.16
                sy1 = best_b[1] + bh * 0.13
                sx2 = best_b[2] - bw * 0.16
                sy2 = best_b[3] - bh * 0.13
                if bubble_member_counts.get(best_bi, 1) == 1 and sx2 > sx1 + 16 and sy2 > sy1 + 16:
                    # Expand narrow 1-column Japanese text box horizontally up to safe bubble core for multi-col Chinese
                    rx1 = min(rx1, sx1)
                    rx2 = max(rx2, sx2)
                    ry1 = max(best_b[1] + bh * 0.08, min(ry1, sy1))
                    ry2 = min(best_b[3] - bh * 0.08, max(ry2, sy2))
                else:
                    # Multi-part double bubble: stay near tbox while staying strictly inside bubble border
                    rx1 = max(best_b[0] + bw * 0.08, rx1)
                    ry1 = max(best_b[1] + bh * 0.08, ry1)
                    rx2 = min(best_b[2] - bw * 0.08, rx2)
                    ry2 = min(best_b[3] - bh * 0.08, ry2)
                    if rx2 <= rx1 + 10:
                        rx1, rx2 = tbox[0], tbox[2]
                    if ry2 <= ry1 + 10:
                        ry1, ry2 = tbox[1], tbox[3]

            typeset_boxes.append((rx1, ry1, rx2, ry2))

        t_ocr0 = time.perf_counter()
        sl = (source_lang or "auto").lower().strip()
        if sl == "en":
            ocr_texts = [self._run_english_ocr_crop(c) for c in crops]
            is_english_page = True
        else:
            ocr_texts = self._run_batched_manga_ocr(crops)
            is_english_page = False
            if sl == "auto" and ocr_texts:
                non_ws = "".join(re.sub(r"\s+", "", t) for t in ocr_texts)
                kana_n = len(RE_KANA.findall(non_ws))
                latin_n = len(RE_LATIN.findall(non_ws))
                if kana_n == 0 and latin_n >= 4 and (latin_n / max(1, len(non_ws))) >= 0.55 and self._get_rapid_ocr() is not None:
                    en_texts = [self._run_english_ocr_crop(c) for c in crops]
                    if any(en_texts):
                        ocr_texts = [et if et else ot for et, ot in zip(en_texts, ocr_texts)]
                        is_english_page = True

        ocr_ms = round((time.perf_counter() - t_ocr0) * 1000.0, 1)

        valid_items: List[dict] = []
        for (tbox, _), rbox, bbox, txt in zip(text_dets, typeset_boxes, enclosing_bubbles, ocr_texts):
            cleaned = txt.strip()
            if not cleaned or RE_NOISE_ONLY.match(cleaned):
                continue
            if len(cleaned) == 1 and not (RE_KANA.match(cleaned) or RE_CJK.match(cleaned)):
                continue
            tw_raw = max(1.0, tbox[2] - tbox[0])
            th_raw = max(1.0, tbox[3] - tbox[1])
            rbw = max(1.0, rbox[2] - rbox[0])
            rbh = max(1.0, rbox[3] - rbox[1])
            is_vert = bool(not is_english_page and ((th_raw / tw_raw) >= 1.25 or (rbh / rbw) >= 1.30))
            valid_items.append(
                {
                    "_box": tbox,
                    "text_box_px": [round(tbox[0], 1), round(tbox[1], 1), round(tbox[2], 1), round(tbox[3], 1)],
                    "typeset_box_px": [round(rbox[0], 1), round(rbox[1], 1), round(rbox[2], 1), round(rbox[3], 1)],
                    "bubble_box_px": [round(bbox[0], 1), round(bbox[1], 1), round(bbox[2], 1), round(bbox[3], 1)] if bbox else None,
                    "in_bubble": bool(bbox is not None),
                    "box_pct": [
                        round(rbox[0] * 100.0 / w, 2),
                        round(rbox[1] * 100.0 / h, 2),
                        round(rbox[2] * 100.0 / w, 2),
                        round(rbox[3] * 100.0 / h, 2),
                    ],
                    "vertical": is_vert,
                    "src_text": cleaned,
                }
            )

        ordered = sort_manga_reading_order(valid_items, img_h=h, rtl=(not is_english_page))
        for i, it in enumerate(ordered):
            it.pop("_box", None)
            it["id"] = str(i)

        total_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return ordered, {
            "width": w,
            "height": h,
            "det_ms": det_ms,
            "ocr_ms": ocr_ms,
            "vision_ms": total_ms,
            "lang": "en" if is_english_page else "ja",
            "bubbles": len(ordered),
        }

    def inpaint_and_typeset_manga(
        self,
        image_bytes: bytes,
        bubbles: List[dict],
        quality: int = 86,
        output_format: str = "webp",
    ) -> Tuple[str, float]:
        """
        True Scanlation Replacement (擦字 + 镶字整图替换):
          1. Pass 1: Erases original Japanese/English ink pixels inside every `text_box_px` using local
             background color + dilated stroke alpha compositing (preserving curved bubble walls & artwork).
          2. Pass 2: Typesets vertical (right-to-left columns) or horizontal Chinese directly onto the page.
          3. Encodes to crisp low-bandwidth WebP by default (~200 KB/page for fast remote & Android 5G streaming),
             falling back automatically to JPEG if libwebp is unavailable.
        Returns `(data_url, render_ms)`.
        """
        from PIL import Image, ImageDraw

        t0 = time.perf_counter()
        img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        bg_colors: List[Tuple[int, int, int]] = []

        # Pass 1: Erase all original text strokes first
        for b in bubbles:
            tbox = b.get("text_box_px")
            if not tbox:
                w, h = img.size
                bp = b["box_pct"]
                tbox = [bp[0] * w / 100.0, bp[1] * h / 100.0, bp[2] * w / 100.0, bp[3] * h / 100.0]
            bg_rgb = _erase_text_region_inplace(
                img,
                tbox=tbox,
                bubble_box=b.get("bubble_box_px"),
                in_bubble=bool(b.get("in_bubble", True)),
            )
            bg_colors.append(bg_rgb)

        # Pass 2: Typeset translated dialogue directly onto the cleaned bubbles
        draw = ImageDraw.Draw(img)
        for b, bg_rgb in zip(bubbles, bg_colors):
            raw_tr = str(b.get("translation") or "").strip()
            if not raw_tr:
                continue
            in_bub = bool(b.get("in_bubble", True))
            clean_tr = _strip_outer_speech_quotes(raw_tr, in_bubble=in_bub)
            if not clean_tr:
                continue

            rbox = b.get("typeset_box_px") or b.get("text_box_px")
            if not rbox:
                w, h = img.size
                bp = b["box_pct"]
                rbox = [bp[0] * w / 100.0, bp[1] * h / 100.0, bp[2] * w / 100.0, bp[3] * h / 100.0]

            bg_lum = 0.299 * bg_rgb[0] + 0.587 * bg_rgb[1] + 0.114 * bg_rgb[2]
            if bg_lum >= 112.0:
                fg_rgb = (20, 20, 24)
                stroke_rgb = (255, 255, 255)
            else:
                fg_rgb = (246, 246, 250)
                stroke_rgb = (16, 16, 20)

            if bool(b.get("vertical", False)):
                _typeset_vertical_chinese(
                    draw,
                    clean_tr,
                    rbox,
                    bubble_box=b.get("bubble_box_px"),
                    orig_tbox=b.get("text_box_px"),
                    fg_rgb=fg_rgb,
                    stroke_rgb=stroke_rgb,
                    in_bubble=in_bub,
                )
            else:
                _typeset_horizontal_chinese(draw, clean_tr, rbox, fg_rgb, stroke_rgb, in_bubble=in_bub)

        fmt = (output_format or "webp").lower().strip()
        out_buf = io.BytesIO()
        mime = "image/jpeg"
        if fmt == "png":
            img.save(out_buf, format="PNG", optimize=True)
            mime = "image/png"
        elif fmt == "webp":
            try:
                img.save(out_buf, format="WEBP", quality=quality, method=4)
                mime = "image/webp"
            except Exception:
                out_buf = io.BytesIO()
                img.save(out_buf, format="JPEG", quality=quality, optimize=True)
                mime = "image/jpeg"
        else:
            img.save(out_buf, format="JPEG", quality=quality, optimize=True)
            mime = "image/jpeg"

        b64_str = base64.b64encode(out_buf.getvalue()).decode("ascii")
        render_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return f"data:{mime};base64,{b64_str}", render_ms


def decode_data_url_or_base64(raw_str: str) -> bytes:
    s = raw_str.strip()
    if s.startswith("data:"):
        comma = s.find(",")
        if comma != -1:
            s = s[comma + 1 :]
    return base64.b64decode(s)
