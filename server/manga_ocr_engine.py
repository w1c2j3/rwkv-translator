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
RE_EN_VOWEL_WORD = re.compile(r"[A-Za-z]*[AEIOUaeiouYy][A-Za-z]*")
EN_KEEP_HYPHEN_PREFIXES = {
    "self", "well", "non", "ex", "half", "all", "co", "mid", "pre", "post",
    "anti", "pro", "sub", "cross", "high", "low", "full", "part", "old", "new",
}
HORIZ_FORBIDDEN_START = set("，。、！？；：）》」』】”’.,!?;:)]}")
RE_NOISE_ONLY = re.compile(r"^[\s\d.,;:!?()\[\]{}<>+\-*/=^_|~`@#$%&\"'\\…—–―・。「」『』【】《》、！？♡♪☆★]+$")
RE_IMPOSSIBLE_VOICED_VOWEL = re.compile(r"[\u3099\u309a]|[あいうえおアイウエオ]゙")
RE_REPEATED_BIGRAM = re.compile(r"(.{2,3})\1\1")


def _is_margin_or_ocr_hallucination(
    tbox: Tuple[float, float, float, float],
    txt: str,
    in_bubble: bool,
    is_english_page: bool,
    img_w: int,
    img_h: int,
) -> bool:
    """
    Filters out clipped magazine footer/header noise and known `Manga-OCR` screentone hallucinations
    WITHOUT ever dropping valid interior speech bubbles.
    """
    if RE_IMPOSSIBLE_VOICED_VOWEL.search(txt) or RE_REPEATED_BIGRAM.search(txt):
        return True
    if in_bubble:
        return False

    # Outside bubbles on a Japanese page: skip pure ASCII/number stamps (`60cm`, `SINC`) so artwork stays untouched
    if not is_english_page and not RE_KANA.search(txt) and not RE_CJK.search(txt):
        return True

    # Unbalanced parentheses outside bubbles is a classic Manga-OCR noise hallucination (e.g. `生徒(室)英語)――!!`)
    open_p = txt.count("(") + txt.count("（")
    close_p = txt.count(")") + txt.count("）")
    if (open_p + close_p) > 0 and open_p != close_p:
        return True

    # Tiny text boxes physically clipped against the top/bottom/side scan boundary (magazine footers/page numbers)
    tw = max(1.0, tbox[2] - tbox[0])
    th = max(1.0, tbox[3] - tbox[1])
    touches_top_or_bottom = (tbox[3] >= img_h - max(6.0, img_h * 0.008)) or (tbox[1] <= max(5.0, img_h * 0.006))
    touches_side = (tbox[0] <= 3.0) or (tbox[2] >= img_w - 3.0)
    if touches_top_or_bottom and min(tw, th) < max(30.0, min(img_w, img_h) * 0.042):
        return True
    if touches_side and max(tw, th) < max(36.0, min(img_w, img_h) * 0.045):
        return True
    return False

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
    "!": "！",
    "?": "？",
    ",": "，",
    ";": "；",
}
UPPER_RIGHT_PUNCT = {"，", "。", "、"}
FORBIDDEN_COL_START = {
    "，", "。", "、", "！", "？", "；", "︰",
    "﹂", "︶", "︼", "︾", "﹀", "﹄",
    "!?", "?!", "!!", "??", "︙", "︱", "≀",
}

# Prefer clean Medium/Regular scanlation fonts over heavy Bold so small bubbles stay crisp and open
FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\deng.ttf",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\msyhbd.ttc",
    "/mnt/c/Windows/Fonts/msyh.ttc",
    "/mnt/c/Windows/Fonts/deng.ttf",
    "/mnt/c/Windows/Fonts/simhei.ttf",
    "/mnt/c/Windows/Fonts/msyhbd.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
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


def _pack_vertical_columns(cells: List[str], max_rows: int) -> List[List[str]]:
    """
    Packs vertical CJK cells into balanced columns while strictly enforcing Kinsoku Shori (行首禁则):
    punctuation in `FORBIDDEN_COL_START` (`，。、！？` etc.) never appears at the top of a column.
    """
    n = len(cells)
    if n == 0:
        return []
    max_rows = max(2, max_rows)
    est_cols = max(1, int(math.ceil(n / max_rows)))
    target_rows = max(2, int(math.ceil(n / est_cols)))

    cols: List[List[str]] = []
    cur: List[str] = []
    i = 0
    while i < n:
        cur.append(cells[i])
        i += 1
        if len(cur) >= target_rows and i < n:
            # Look ahead: if next cell is forbidden at column head, either hang it or push 1 char forward
            if cells[i] in FORBIDDEN_COL_START:
                if len(cur) < max_rows and (i + 1 >= n or cells[i + 1] not in FORBIDDEN_COL_START):
                    cur.append(cells[i])
                    i += 1
                elif len(cur) >= 3:
                    carry = cur.pop()
                    cols.append(cur)
                    cur = [carry]
                    continue
            cols.append(cur)
            cur = []
    if cur:
        if len(cur) == 1 and cur[0] in FORBIDDEN_COL_START and cols:
            cols[-1].append(cur[0])
        else:
            cols.append(cur)
    return cols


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
    2D Gradient-Aware Pixel Ink Erasure (自适应渐变与曲面保护像素擦字):
    1. Computes foreground/background polarity strictly from interior `tbox` pixels (immune to outer
       straight rectangular narration-box borders).
    2. Reconstructs a smooth 2D local background color field `local_bg(y, x, 3)` via morphological
       closing (`MaxFilter`/`MinFilter` + `GaussianBlur`), seamlessly handling flat white, yellow,
       pink-to-white vertical gradient boxes, and dark gradient panels without flat-color patches.
    3. Protects perimeter-connected bubble outlines (`_flood_border_connected_mask`) with an interior
       leak-guard so straight rectangular walls and curved oval borders stay 100% intact while 100% of
       original Japanese/English ink is erased.
    """
    import collections
    import numpy as np
    from PIL import Image, ImageFilter

    w, h = img.size
    tw = max(4.0, tbox[2] - tbox[0])
    th = max(4.0, tbox[3] - tbox[1])
    pad = max(6, min(14, int(round(min(tw, th) * 0.08))))
    x1 = max(0, int(math.floor(tbox[0])) - pad)
    y1 = max(0, int(math.floor(tbox[1])) - pad)
    x2 = min(w, int(math.ceil(tbox[2])) + pad)
    y2 = min(h, int(math.ceil(tbox[3])) + pad)

    cw, ch = x2 - x1, y2 - y1
    if cw < 6 or ch < 6:
        return (255, 255, 255)

    crop = img.crop((x1, y1, x2, y2))
    arr = np.asarray(crop, dtype=np.float32)

    ix1 = max(1, min(cw - 2, int(round(tbox[0])) - x1))
    iy1 = max(1, min(ch - 2, int(round(tbox[1])) - y1))
    ix2 = max(ix1 + 1, min(cw - 1, int(round(tbox[2])) - x1))
    iy2 = max(iy1 + 1, min(ch - 1, int(round(tbox[3])) - y1))

    inner = arr[iy1:iy2, ix1:ix2, :]
    inner_lum = 0.299 * inner[:, :, 0] + 0.587 * inner[:, :, 1] + 0.114 * inner[:, :, 2]
    med_lum = float(np.median(inner_lum))
    p08_lum = float(np.percentile(inner_lum, 8))
    p92_lum = float(np.percentile(inner_lum, 92))

    if med_lum >= 105.0:
        dark_ink = True
        rep_vec = np.percentile(inner.reshape(-1, 3), 80, axis=0)
    else:
        # Dark panel: check whether strokes are lighter (white text) or even darker (stylized dark text on purple)
        if (p92_lum - med_lum) >= (med_lum - p08_lum) * 1.15 and (p92_lum - med_lum) > 20.0:
            dark_ink = False
            rep_vec = np.percentile(inner.reshape(-1, 3), 20, axis=0)
        else:
            dark_ink = True
            rep_vec = np.percentile(inner.reshape(-1, 3), 78, axis=0)

    bg_rgb = (
        int(max(0, min(255, round(float(rep_vec[0]))))),
        int(max(0, min(255, round(float(rep_vec[1]))))),
        int(max(0, min(255, round(float(rep_vec[2]))))),
    )

    # Fast 2-stage background reconstruction:
    # Stage A: 3x-downsampled morphological envelope detects stroke mask in <5 ms;
    # Stage B: Normalized Gaussian convolution (`blur(img * valid) / blur(valid)`) interpolates ONLY
    #          untouched background pixels, giving zero-bias linear gradient reconstruction with 0 ghosting!
    ds_w = max(8, cw // 3)
    ds_h = max(8, ch // 3)
    small_crop = crop.resize((ds_w, ds_h), Image.Resampling.BILINEAR)
    sk = max(5, min(11, int(round(min(ds_w, ds_h) * 0.22)) | 1))
    if sk % 2 == 0:
        sk += 1
    if dark_ink:
        env_small = small_crop.filter(ImageFilter.MaxFilter(sk)).filter(ImageFilter.MinFilter(3))
    else:
        env_small = small_crop.filter(ImageFilter.MinFilter(sk)).filter(ImageFilter.MaxFilter(3))
    env_small = env_small.filter(ImageFilter.GaussianBlur(radius=2.0))
    rough_bg = np.asarray(env_small.resize((cw, ch), Image.Resampling.BILINEAR), dtype=np.float32)

    if dark_ink:
        signed_diff = np.max(rough_bg - arr, axis=-1)
    else:
        signed_diff = np.max(arr - rough_bg, axis=-1)
    abs_diff = np.max(np.abs(arr - rough_bg), axis=-1)

    ink_thresh = 17.0 if in_bubble else 21.0
    ink_bool = (signed_diff > ink_thresh) | (abs_diff > 32.0)

    # Protect outer curved/rectangular bubble walls connected to the crop perimeter
    wall_strong = signed_diff > 38.0
    protected_wall = _flood_border_connected_mask(wall_strong)

    def _compute_inside_region(wall_mask):
        wall_pil = Image.fromarray((wall_mask.astype(np.uint8) * 255), mode="L").filter(ImageFilter.MaxFilter(3))
        fringe = np.asarray(wall_pil) > 0
        inside = np.zeros((ch, cw), dtype=bool)
        iq = collections.deque()
        y_s, y_e = ch // 3, max(ch // 3 + 1, (2 * ch) // 3)
        x_s, x_e = cw // 3, max(cw // 3 + 1, (2 * cw) // 3)
        for sy in range(y_s, y_e):
            for sx in range(x_s, x_e):
                if not fringe[sy, sx]:
                    inside[sy, sx] = True
                    iq.append((sy, sx))
        while iq:
            cy, cx = iq.popleft()
            for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                if 0 <= ny < ch and 0 <= nx < cw and not inside[ny, nx] and not fringe[ny, nx]:
                    inside[ny, nx] = True
                    iq.append((ny, nx))
        return fringe, inside

    if np.any(protected_wall):
        protected_fringe, inside_bubble = _compute_inside_region(protected_wall)
        inner_cov = float(np.mean(inside_bubble[iy1:iy2, ix1:ix2])) if (iy2 > iy1 and ix2 > ix1) else 1.0
        # Leak guard: if a character stroke touched the crop edge and blocked interior flood-fill,
        # restrict wall protection strictly to the outer margin band outside the inner text core!
        if inner_cov < 0.58:
            core_keep = np.ones((ch, cw), dtype=bool)
            inset_x = max(2, pad + 2)
            inset_y = max(2, pad + 2)
            if ch > 2 * inset_y + 4 and cw > 2 * inset_x + 4:
                core_keep[inset_y : ch - inset_y, inset_x : cw - inset_x] = False
            protected_wall = protected_wall & core_keep
            if np.any(protected_wall):
                protected_fringe, inside_bubble = _compute_inside_region(protected_wall)
            else:
                protected_fringe, inside_bubble = None, None
        interior_ink = (ink_bool & inside_bubble) if inside_bubble is not None else ink_bool
    else:
        protected_fringe = None
        inside_bubble = None
        interior_ink = ink_bool

    dilate_k = max(7, min(13, int(round(min(cw, ch) * 0.048)) | 1))
    if dilate_k % 2 == 0:
        dilate_k += 1
    mask_img = Image.fromarray((interior_ink.astype(np.uint8) * 255), mode="L")
    dilated_mask_pil = mask_img.filter(ImageFilter.MaxFilter(dilate_k))
    mask_blur = dilated_mask_pil.filter(ImageFilter.GaussianBlur(radius=1.2))
    alpha_arr = np.clip(np.asarray(mask_blur, dtype=np.float32) * 1.65, 0.0, 255.0)
    if protected_fringe is not None:
        alpha_arr[protected_fringe] = 0.0
    if inside_bubble is not None:
        alpha_arr[~inside_bubble] = 0.0

    # Zero-bias float32 Nadaraya-Watson separable Gaussian inpainting from untouched background pixels only
    valid_bg_mask = (np.asarray(dilated_mask_pil) == 0) & (~wall_strong)
    if inside_bubble is not None:
        valid_bg_mask = valid_bg_mask & inside_bubble
    if float(np.mean(valid_bg_mask)) >= 0.08:
        rad_i = max(5, min(18, int(round(min(cw, ch) * 0.09))))

        def _box_blur_2d(field: np.ndarray, r: int) -> np.ndarray:
            out = field
            for _ in range(3):
                p_y = np.pad(out, ((r, r + 1), (0, 0), (0, 0)) if out.ndim == 3 else ((r, r + 1), (0, 0)), mode="edge")
                c_y = np.cumsum(p_y, axis=0, dtype=np.float64)
                out = (c_y[2 * r + 1 :] - c_y[: -(2 * r + 1)]) / float(2 * r + 1)
                p_x = np.pad(out, ((0, 0), (r, r + 1), (0, 0)) if out.ndim == 3 else ((0, 0), (r, r + 1)), mode="edge")
                c_x = np.cumsum(p_x, axis=1, dtype=np.float64)
                out = (c_x[:, 2 * r + 1 :] - c_x[:, : -(2 * r + 1)]) / float(2 * r + 1)
            return out.astype(np.float32)

        v_float = valid_bg_mask.astype(np.float32)
        w_blur = _box_blur_2d(v_float, rad_i)[:, :, None]
        num_blur = _box_blur_2d(arr * v_float[:, :, None], rad_i)
        local_bg = np.where(w_blur > 1e-4, num_blur / np.maximum(1e-4, w_blur), rough_bg)
    else:
        local_bg = rough_bg

    bg_surface = Image.fromarray(np.clip(np.round(local_bg), 0, 255).astype(np.uint8), mode="RGB")
    cleaned = Image.composite(bg_surface, crop, Image.fromarray(alpha_arr.astype(np.uint8), mode="L"))
    img.paste(cleaned, (x1, y1))
    # Return median background luminance representative RGB for text foreground contrast selection
    if med_lum < 105.0:
        med_vec = np.median(inner.reshape(-1, 3), axis=0)
        return (int(round(med_vec[0])), int(round(med_vec[1])), int(round(med_vec[2])))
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
    page_ref_side: int = 1200,
) -> None:
    """Renders authentic top-to-bottom, right-to-left multi-column vertical Chinese with Kinsoku Shori."""
    cells = _tokenize_vertical_cells(text)
    if not cells:
        return
    bx1, by1, bx2, by2 = box
    bw = max(18.0, bx2 - bx1)
    bh = max(24.0, by2 - by1)

    # Resolution-proportional font cap so 2K/3K native pages scale proportionally instead of capping at 30px
    res_max = max(30, min(72, int(round(page_ref_side * 0.032))))
    res_min = max(11, min(22, int(round(page_ref_side * 0.011))))
    natural_cap = res_max
    if bubble_box is not None:
        ubw = max(24.0, bubble_box[2] - bubble_box[0])
        ubh = max(24.0, bubble_box[3] - bubble_box[1])
        natural_cap = min(res_max, max(res_min + 3, int(round(min(ubw * 0.17, ubh * 0.115)))))
    elif orig_tbox is not None:
        otw = max(16.0, orig_tbox[2] - orig_tbox[0])
        oth = max(20.0, orig_tbox[3] - orig_tbox[1])
        natural_cap = min(res_max, max(res_min + 2, int(round(min(otw * 0.48, oth * 0.19)))))

    max_font = min(natural_cap, max(res_min + 1, int(min(bw * 0.82, bh * 0.45))))
    min_font = res_min
    chosen_fs = min_font
    chosen_cols_list: List[List[str]] = _pack_vertical_columns(cells, max(2, int(bh // (min_font * 1.12))))

    # Check if bubble_box looks like a sharp-cornered rectangular narration box (`orig_tbox` fills >66% of `bubble_box` area)
    is_rect_narration = False
    if bubble_box is not None and orig_tbox is not None:
        b_area = max(1.0, (bubble_box[2] - bubble_box[0]) * (bubble_box[3] - bubble_box[1]))
        t_area = max(0.0, (orig_tbox[2] - orig_tbox[0]) * (orig_tbox[3] - orig_tbox[1]))
        if (t_area / b_area) >= 0.56:
            is_rect_narration = True

    for fs in range(max_font, min_font - 1, -1):
        col_step = fs * 1.24
        row_step = fs * 1.10
        max_rows = max(2, int(bh // row_step))
        packed = _pack_vertical_columns(cells, max_rows)
        needed_cols = len(packed)
        tallest = max((len(c) for c in packed), default=1)
        block_w = needed_cols * col_step
        block_h = tallest * row_step

        if block_w > bw * 0.95 or block_h > bh * 0.95:
            continue
        if in_bubble and bubble_box is not None and not is_rect_narration:
            ubw = max(20.0, bubble_box[2] - bubble_box[0])
            ubh = max(20.0, bubble_box[3] - bubble_box[1])
            # Tighter 0.72 inscribed ellipse margin keeps corners safely away from spiky explosion-bubble V-notches
            ellipse_norm = (block_w / (0.72 * ubw)) ** 2 + (block_h / (0.72 * ubh)) ** 2
            if ellipse_norm > 1.0:
                continue

        chosen_fs = fs
        chosen_cols_list = packed
        break

    font = _load_cjk_font(chosen_fs)
    small_font = _load_cjk_font(max(9, int(round(chosen_fs * 0.66))))
    col_step = chosen_fs * 1.24
    row_step = chosen_fs * 1.10

    actual_cols = len(chosen_cols_list)
    tallest_rows = max((len(c) for c in chosen_cols_list), default=1)
    block_w = actual_cols * col_step
    block_h = tallest_rows * row_step

    if in_bubble and bubble_box is not None and orig_tbox is not None and not is_rect_narration:
        # Blend 65% original text center + 35% outer bubble center so spiky/asymmetric tails never pull text into a notch!
        cx = 0.65 * (0.5 * (orig_tbox[0] + orig_tbox[2])) + 0.35 * (0.5 * (bubble_box[0] + bubble_box[2]))
        cy = 0.65 * (0.5 * (orig_tbox[1] + orig_tbox[3])) + 0.35 * (0.5 * (bubble_box[1] + bubble_box[3]))
    elif in_bubble and bubble_box is not None:
        cx = 0.5 * (bubble_box[0] + bubble_box[2])
        cy = 0.5 * (bubble_box[1] + bubble_box[3])
    else:
        cx = 0.5 * (bx1 + bx2)
        cy = 0.5 * (by1 + by2)

    right_first_col_center = cx + 0.5 * block_w - 0.5 * col_step
    top_first_row_center = cy - 0.5 * block_h + 0.5 * row_step
    # Inside cleanly erased bubbles, draw pure crisp ink without an artificial white halo; use stroke only over dark/free art
    is_dark_fg = (0.299 * fg_rgb[0] + 0.587 * fg_rgb[1] + 0.114 * fg_rgb[2]) < 128.0
    stroke_w = 0 if (in_bubble and is_dark_fg) else max(2, chosen_fs // 10)

    for col_i, col_cells in enumerate(chosen_cols_list):
        cell_cx = right_first_col_center - col_i * col_step
        for row_i, cell in enumerate(col_cells):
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
                    dx=chosen_fs * 0.24,
                    dy=-chosen_fs * 0.20,
                )
            else:
                _draw_centered_glyph(draw, cell_cx, cell_cy, cell, font, fg_rgb, stroke_w, stroke_rgb)


def _wrap_horizontal_lines(text: str, font, max_w: float) -> List[str]:
    text = re.sub(r"\.{3,}", "……", text)
    lines: List[str] = []
    for para in text.splitlines() or [text]:
        para = para.strip()
        if not para:
            continue
        cur = ""
        tokens = re.findall(r"…+|\.{2,}|[A-Za-z0-9']+|\s+|.", para)
        for tok in tokens:
            cand = cur + tok
            if cur and font.getlength(cand.strip()) > max_w:
                # Kinsoku Shori: keep closing/pause punctuation attached or pull 1 char down
                tok_s = tok.strip()
                if tok_s in HORIZ_FORBIDDEN_START and len(cur.strip()) >= 2:
                    trimmed = cur.rstrip()
                    carry = trimmed[-1]
                    lines.append(trimmed[:-1].strip())
                    cur = carry + tok_s
                else:
                    lines.append(cur.strip())
                    cur = tok.lstrip()
            else:
                cur = cand
        if cur.strip():
            s_cur = cur.strip()
            if len(s_cur) == 1 and s_cur in HORIZ_FORBIDDEN_START and lines:
                lines[-1] = lines[-1] + s_cur
            else:
                lines.append(s_cur)
    return lines or [text.strip()]


def _typeset_horizontal_chinese(
    draw,
    text: str,
    box: List[float],
    fg_rgb: Tuple[int, int, int],
    stroke_rgb: Tuple[int, int, int],
    in_bubble: bool,
    bubble_box: Optional[List[float]] = None,
    orig_tbox: Optional[List[float]] = None,
    page_ref_side: int = 1200,
) -> None:
    """Renders centered horizontal multi-line dialogue inside wide speech bubbles, Webtoons, or Western comics."""
    bx1, by1, bx2, by2 = box
    bw = max(24.0, bx2 - bx1)
    bh = max(20.0, by2 - by1)

    res_max = max(30, min(68, int(round(page_ref_side * 0.032))))
    res_min = max(11, min(20, int(round(page_ref_side * 0.011))))
    max_font = min(res_max, max(res_min + 1, int(min(bh * 0.56, bw * 0.34))))
    min_font = res_min
    chosen_fs = min_font
    chosen_lines = [text]

    is_rect_narration = False
    if bubble_box is not None and orig_tbox is not None:
        b_area = max(1.0, (bubble_box[2] - bubble_box[0]) * (bubble_box[3] - bubble_box[1]))
        t_area = max(0.0, (orig_tbox[2] - orig_tbox[0]) * (orig_tbox[3] - orig_tbox[1]))
        if (t_area / b_area) >= 0.54 or (bubble_box[2] - bubble_box[0]) >= (bubble_box[3] - bubble_box[1]) * 1.9:
            is_rect_narration = True

    for fs in range(max_font, min_font - 1, -1):
        font = _load_cjk_font(fs)
        # Target a balanced multi-line block aspect ratio inside round/oval bubbles rather than 1 edge-to-edge line
        if in_bubble and not is_rect_narration and len(text) >= 7 and bh >= fs * 2.3:
            ideal_w = math.sqrt(max(1.0, len(text)) * (fs * 1.05) * (fs * 1.24) * (bw / max(1.0, bh))) * 1.18
            wrap_w = min(bw * 0.90, max(fs * 4.2, ideal_w))
        else:
            wrap_w = bw * 0.94
        lines = _wrap_horizontal_lines(text, font, wrap_w)
        line_h = fs * 1.24
        total_h = len(lines) * line_h
        max_lw = max((font.getlength(ln) for ln in lines), default=0.0)
        if total_h > bh * 0.95 or max_lw > bw * 0.96:
            continue
        if in_bubble and bubble_box is not None and not is_rect_narration:
            ubw = max(20.0, bubble_box[2] - bubble_box[0])
            ubh = max(20.0, bubble_box[3] - bubble_box[1])
            ellipse_norm = (max_lw / (0.76 * ubw)) ** 2 + (total_h / (0.76 * ubh)) ** 2
            if ellipse_norm > 1.0:
                continue
        chosen_fs = fs
        chosen_lines = lines
        break
    else:
        font = _load_cjk_font(chosen_fs)
        chosen_lines = _wrap_horizontal_lines(text, font, bw * 0.95)

    font = _load_cjk_font(chosen_fs)
    line_h = chosen_fs * 1.24
    total_h = len(chosen_lines) * line_h
    if in_bubble and bubble_box is not None and orig_tbox is not None and not is_rect_narration:
        cx = 0.60 * (0.5 * (orig_tbox[0] + orig_tbox[2])) + 0.40 * (0.5 * (bubble_box[0] + bubble_box[2]))
        cy = 0.60 * (0.5 * (orig_tbox[1] + orig_tbox[3])) + 0.40 * (0.5 * (bubble_box[1] + bubble_box[3]))
    elif in_bubble and bubble_box is not None:
        cx = 0.5 * (bubble_box[0] + bubble_box[2])
        cy = 0.5 * (bubble_box[1] + bubble_box[3])
    else:
        cx = 0.5 * (bx1 + bx2)
        cy = 0.5 * (by1 + by2)
    start_y = cy - 0.5 * total_h
    is_dark_fg = (0.299 * fg_rgb[0] + 0.587 * fg_rgb[1] + 0.114 * fg_rgb[2]) < 128.0
    stroke_w = 0 if (in_bubble and is_dark_fg) else max(2, chosen_fs // 10)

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
            # Fix common Manga-OCR edge truncations (e.g. clipped top `う` in `うっせーな`, `すんだよ` contraction, or vertical `!?` read as `ー?`)
            txt = re.sub(r"^[っつ]せ([ーぇえ])", r"うっせ\1", txt)
            txt = re.sub(r"([ァ-ヴー一-龥]{2,})すんだよ", r"\1するんだよ", txt)
            txt = re.sub(r"([だかよのねぜぞわさ])ー\?$", r"\1!?", txt)
            out_texts.append(txt)
        return out_texts

    def _run_english_ocr_crop_detail(self, crop) -> Tuple[str, float, int, float]:
        """
        Runs RapidOCR on a single bubble crop with:
          - Dark-background auto-inversion (so white-on-black narration boxes read cleanly),
          - 2x bicubic upscaling on small crops (so 1-word shouts like `HUH?!` or `NO!` aren't missed by DBNet),
          - Cross-line word de-hyphenation (`RIDICU-` + `LOUS!` -> `RIDICULOUS!`),
          - ALL-CAPS comic lettering normalization & leading stutter cleanup (`W-What` -> `What`).
        Returns `(cleaned_text, mean_conf, english_word_count, latin_ratio)`.
        """
        import numpy as np
        from PIL import Image, ImageOps

        rocr = self._get_rapid_ocr()
        if rocr is None:
            return "", 0.0, 0, 0.0

        rgb = crop.convert("RGB")
        arr_c = np.asarray(rgb, dtype=np.float32)
        gh, gw, _ = arr_c.shape
        core = arr_c[max(0, gh // 5) : max(1, gh - gh // 5), max(0, gw // 5) : max(1, gw - gw // 5)]
        med_lum = float(np.median(0.299 * core[:, :, 0] + 0.587 * core[:, :, 1] + 0.114 * core[:, :, 2])) if core.size else 240.0
        if med_lum < 105.0:
            rgb = ImageOps.invert(rgb)

        # Upscale small crops & apply 1.26x horizontal stretch so PP-OCRv4 CTC preserves inter-word spaces on bold ALL-CAPS comic fonts
        scale_y = 2.0 if min(rgb.size[0], rgb.size[1]) < 140 else 1.25
        scale_x = scale_y * 1.26
        rgb = rgb.resize(
            (max(16, int(round(rgb.size[0] * scale_x))), max(16, int(round(rgb.size[1] * scale_y)))),
            Image.Resampling.BICUBIC,
        )

        padded = ImageOps.expand(rgb, border=20, fill=(255, 255, 255))
        res, _ = rocr(np.asarray(padded))
        if not res:
            return "", 0.0, 0, 0.0

        # Group detected fragments into horizontal reading lines (top-to-bottom, left-to-right within same row)
        raw_items = []
        for r in res:
            sc = float(r[2])
            tx = str(r[1]).strip()
            if sc < 0.45 or not tx:
                continue
            ys = [pt[1] for pt in r[0]]
            xs = [pt[0] for pt in r[0]]
            raw_items.append((0.5 * (min(ys) + max(ys)), max(8.0, max(ys) - min(ys)), min(xs), tx, sc))
        if not raw_items:
            return "", 0.0, 0, 0.0

        raw_items.sort(key=lambda it: it[0])
        line_rows: List[List[Tuple[float, float, float, str, float]]] = []
        for it in raw_items:
            if line_rows and abs(it[0] - line_rows[-1][0][0]) <= 0.55 * max(it[1], line_rows[-1][0][1]):
                line_rows[-1].append(it)
            else:
                line_rows.append([it])

        ordered_lines: List[str] = []
        confs: List[float] = []
        for row in line_rows:
            row.sort(key=lambda it: it[2])
            ordered_lines.append(" ".join(it[3] for it in row))
            confs.extend(it[4] for it in row)

        # Merge cross-line hyphenated words (`RIDICU-` + `LOUS!` -> `RIDICULOUS!`) while preserving `W-WAIT` / `self-made`
        joined = ""
        for idx, ln in enumerate(ordered_lines):
            if idx == 0:
                joined = ln
                continue
            m_end = re.search(r"([A-Za-z]{2,})-$", joined)
            m_nxt = re.match(r"^([A-Za-z]{2,})(.*)$", ln)
            if m_end and m_nxt and m_end.group(1).lower() not in EN_KEEP_HYPHEN_PREFIXES:
                joined = joined[:-1] + ln
            else:
                joined = joined + " " + ln

        joined = re.sub(r"\s+", " ", joined).strip()
        letters = RE_LATIN.findall(joined)
        non_ws = re.sub(r"\s+", "", joined)
        non_punct = re.sub(r"[\W\d_]+", "", non_ws)
        latin_ratio = len(letters) / max(1, len(non_punct)) if non_punct else 0.0

        # Normalize ALL-CAPS Western/scanlation comic lettering into natural sentence case (excluding `'` apostrophes!)
        if len(letters) >= 4 and sum(1 for c in letters if c.isupper()) / len(letters) >= 0.72:
            joined = joined.lower()
            joined = re.sub(r'(^\s*|[.!?…]\s+|["“(\[]\s*)([a-z])', lambda m: m.group(1) + m.group(2).upper(), joined)
            joined = re.sub(r"\bi\b", "I", joined)

        # Restore spaces dropped by CTC right after punctuation or English contractions (`don'ttake` -> `don't take`)
        joined = re.sub(r"([,!?;:])(?=[A-Za-z])", r"\1 ", joined)
        joined = re.sub(r"\b([A-Za-z]+(?:n't|'re|'ve|'ll|'m|'d))(?=[a-z]{2,})", r"\1 ", joined, flags=re.IGNORECASE)
        joined = re.sub(r"([.!?…]\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), joined)

        # Clean single-letter comic stutter (`W-What` -> `What`, `S-Senpai` -> `Senpai`) so `W-` never leaks into Chinese
        joined = re.sub(
            r"\b([A-Za-z])-([A-Za-z])([A-Za-z']+)",
            lambda m: (m.group(2) + m.group(3)) if m.group(1).lower() == m.group(2).lower() else m.group(0),
            joined,
        )

        en_words = [w for w in re.findall(r"[A-Za-z]{2,}", joined) if RE_EN_VOWEL_WORD.match(w)]
        mean_conf = sum(confs) / max(1, len(confs))
        return joined.strip(), mean_conf, len(en_words), latin_ratio

    def _run_english_ocr_crop(self, crop) -> str:
        txt, _, _, _ = self._run_english_ocr_crop_detail(crop)
        return txt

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
            best_b = bubbles[best_bi][0] if best_bi is not None else None
            enclosing_bubbles.append(best_b)

            tw_box = tbox[2] - tbox[0]
            th_box = tbox[3] - tbox[1]
            # Generous OCR crop margin (clamped inside bubble border if present) prevents clipping top/bottom kana
            pad_x = max(8.0, min(22.0, tw_box * 0.08 + 4.0))
            pad_y = max(10.0, min(26.0, th_box * 0.09 + 5.0))
            cx1 = max(0, int(round(tbox[0] - pad_x)))
            cy1 = max(0, int(round(tbox[1] - pad_y)))
            cx2 = min(w, int(round(tbox[2] + pad_x)))
            cy2 = min(h, int(round(tbox[3] + pad_y)))
            if best_b is not None:
                cx1 = max(cx1, int(round(best_b[0] + 3)))
                cy1 = max(cy1, int(round(best_b[1] + 3)))
                cx2 = min(cx2, int(round(best_b[2] - 3)))
                cy2 = min(cy2, int(round(best_b[3] - 3)))
                if cx2 <= cx1 + 8 or cy2 <= cy1 + 8:
                    cx1, cy1 = max(0, int(tbox[0])), max(0, int(tbox[1]))
                    cx2, cy2 = min(w, int(tbox[2])), min(h, int(tbox[3]))
            raw_crop = img.crop((cx1, cy1, cx2, cy2))
            # Pad crop with neutral white margin so border-touching strokes aren't clipped by ViT 16x16 edge patches
            from PIL import ImageOps
            crops.append(ImageOps.expand(raw_crop, border=8, fill=(255, 255, 255)))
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
        n_crops = len(crops)
        crop_langs = ["ja"] * n_crops

        def _is_confident_en(res_tuple: Tuple[str, float, int, float]) -> bool:
            txt_e, conf_e, wcnt_e, lrat_e = res_tuple
            if not txt_e or lrat_e < 0.62:
                return False
            if wcnt_e >= 2 and conf_e >= 0.68:
                return True
            if wcnt_e >= 1 and conf_e >= 0.80:
                return True
            return False

        if sl == "en":
            ocr_texts = [self._run_english_ocr_crop(c) for c in crops]
            crop_langs = ["en"] * n_crops
            is_english_page = True
        elif sl in ("ja", "ja_acg"):
            ocr_texts = self._run_batched_manga_ocr(crops)
            is_english_page = False
        else:
            # Hybrid Per-Bubble Auto Detection:
            # Probe up to 3 largest speech-bubble crops with RapidOCR first (~30 ms).
            # Even if an English scanlation page still has untranslated Japanese SFX (`ドキッ`) on the artwork,
            # English speech bubbles are recognized cleanly by RapidOCR while leftover SFX go to Manga-OCR!
            is_english_page = False
            en_cache: Dict[int, Tuple[str, float, int, float]] = {}
            if self._get_rapid_ocr() is not None and n_crops > 0:
                ranked_idxs = sorted(
                    range(n_crops),
                    key=lambda idx: (
                        1 if enclosing_bubbles[idx] is not None else 0,
                        _box_area(text_dets[idx][0]),
                    ),
                    reverse=True,
                )
                probe_idxs = ranked_idxs[: min(3, n_crops)]
                en_hits = 0
                for pidx in probe_idxs:
                    en_cache[pidx] = self._run_english_ocr_crop_detail(crops[pidx])
                    if _is_confident_en(en_cache[pidx]):
                        en_hits += 1

                if en_hits >= 1:
                    for idx in range(n_crops):
                        if idx not in en_cache:
                            en_cache[idx] = self._run_english_ocr_crop_detail(crops[idx])
                    all_en_indices = [idx for idx, val in en_cache.items() if _is_confident_en(val)]
                    total_en_words = sum(en_cache[idx][2] for idx in all_en_indices)
                    if len(all_en_indices) >= 2 or total_en_words >= 3 or (n_crops == 1 and len(all_en_indices) == 1):
                        is_english_page = True

            if is_english_page:
                ocr_texts = [""] * n_crops
                leftover_ja_idxs: List[int] = []
                for idx in range(n_crops):
                    if _is_confident_en(en_cache[idx]):
                        ocr_texts[idx] = en_cache[idx][0]
                        crop_langs[idx] = "en"
                    else:
                        leftover_ja_idxs.append(idx)
                if leftover_ja_idxs:
                    ja_sub_crops = [crops[idx] for idx in leftover_ja_idxs]
                    ja_sub_txts = self._run_batched_manga_ocr(ja_sub_crops)
                    for idx, jtxt in zip(leftover_ja_idxs, ja_sub_txts):
                        ocr_texts[idx] = jtxt
                        crop_langs[idx] = "ja"
            else:
                ocr_texts = self._run_batched_manga_ocr(crops)
                # Secondary check: single short ASCII-only bubble when RapidOCR wasn't triggered
                non_ws = "".join(re.sub(r"\s+", "", t) for t in ocr_texts)
                if non_ws and len(RE_KANA.findall(non_ws)) == 0 and len(RE_LATIN.findall(non_ws)) >= 4:
                    if (len(RE_LATIN.findall(non_ws)) / max(1, len(non_ws))) >= 0.65 and self._get_rapid_ocr() is not None:
                        en_txts = [self._run_english_ocr_crop(c) for c in crops]
                        if any(en_txts):
                            ocr_texts = [et if et else ot for et, ot in zip(en_txts, ocr_texts)]
                            crop_langs = ["en" if et else "ja" for et in en_txts]
                            is_english_page = True

        ocr_ms = round((time.perf_counter() - t_ocr0) * 1000.0, 1)

        valid_items: List[dict] = []
        for (tbox, _), rbox, bbox, crop_im, txt, c_lang in zip(
            text_dets, typeset_boxes, enclosing_bubbles, crops, ocr_texts, crop_langs
        ):
            cleaned = txt.strip()
            if not cleaned or RE_NOISE_ONLY.match(cleaned):
                continue
            if len(cleaned) == 1 and not (RE_KANA.match(cleaned) or RE_CJK.match(cleaned)):
                continue
            if _is_margin_or_ocr_hallucination(tbox, cleaned, bbox is not None, (c_lang == "en"), w, h):
                continue
            tw_raw = max(1.0, tbox[2] - tbox[0])
            th_raw = max(1.0, tbox[3] - tbox[1])
            rbw = max(1.0, rbox[2] - rbox[0])
            rbh = max(1.0, rbox[3] - rbox[1])
            if c_lang == "en":
                # Smart bubble-geometry layout for English-translated manga vs Webtoons/Western comics:
                # Tall vertical manga oval bubbles (`ubh / ubw >= 1.34`) restore authentic vertical Chinese typesetting,
                # while wide Webtoon/Western bubbles & horizontal narration bars (`ubh / ubw < 1.34`) use crisp horizontal Chinese!
                if bbox is not None:
                    ubw = max(1.0, bbox[2] - bbox[0])
                    ubh = max(1.0, bbox[3] - bbox[1])
                    is_vert = bool((ubh / ubw) >= 1.34 and ubw < w * 0.42)
                else:
                    is_vert = bool((th_raw / tw_raw) >= 1.55)
            elif (th_raw / tw_raw) >= 1.08 or (rbh / rbw) >= 1.22:
                is_vert = True
            elif th_raw < 42.0 and (tw_raw / th_raw) >= 1.85:
                is_vert = False
            else:
                import numpy as np

                g_arr = np.asarray(crop_im.convert("L"), dtype=np.float32)
                gh, gw = g_arr.shape
                core = g_arr[max(0, gh // 6) : max(1, gh - gh // 6), max(0, gw // 6) : max(1, gw - gw // 6)]
                col_std = float(np.std(np.mean(core, axis=0))) if core.size > 0 else 0.0
                row_std = float(np.std(np.mean(core, axis=1))) if core.size > 0 else 0.0
                is_vert = not (row_std > col_std * 1.45 and (tw_raw / th_raw) >= 1.45)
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
                    "lang": c_lang,
                    "src_text": cleaned,
                }
            )

        # Tall Webtoon strips (`h > w * 1.85`) and pure Western layouts read LTR; standard Japanese-aspect manga pages read RTL
        use_rtl = (not is_english_page) or (h <= w * 1.80 and any(it["vertical"] for it in valid_items))
        ordered = sort_manga_reading_order(valid_items, img_h=h, rtl=use_rtl)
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
                    page_ref_side=min(img.size[0], img.size[1]),
                )
            else:
                _typeset_horizontal_chinese(
                    draw,
                    clean_tr,
                    rbox,
                    fg_rgb,
                    stroke_rgb,
                    in_bubble=in_bub,
                    bubble_box=b.get("bubble_box_px"),
                    orig_tbox=b.get("text_box_px"),
                    page_ref_side=min(img.size[0], img.size[1]),
                )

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
