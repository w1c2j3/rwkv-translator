#!/usr/bin/env python3
"""
RWKV-7 1.5B (W8A16) High-Concurrency Universal Webpage & Manga Translation Gateway v1.2 (Local + Remote + Mobile).

Capabilities:
  1. Smart Bidirectional Route Detection (`EN <-> ZH` & `JA -> ZH`):
     - Auto-detects target direction (`target_lang="auto"`): EN/JA -> Chinese, Chinese -> English;
     - Prevents single-kana parentheticals (`Tokyo (とうきょう) serves as...`) from hijacking English prose to JA;
     - Routes pure-Kanji/punctuation Japanese manga/Galgame lines (`「馬鹿……！」`, `「先輩……♡」`) to JA.
  2. Zero-DOM-Breakage `<xN/>` & Raw LaTeX/Code Fidelity:
     - Preserves BibTeX (`@inproceedings{...}`), raw JSON, URLs, and pure punctuation without hallucination;
     - Automatically wraps raw inline LaTeX (`$$...$$`, `$...$`, `\\cite{...}`) & backtick code into `<xN/>` tags;
     - Splits >300-char multi-sentence paragraphs into 1-2 sentence sub-chunks inside a single parallel GPU batch.
  3. Bidirectional Word-Boundary Glossary & Multi-Turn Japanese Context:
     - Longest-first span-disjoint matching for EN->ZH, ZH->EN, and custom user glossaries.
  4. Persistent SQLite + RAM LRU Translation Cache & Instant Human-in-the-Loop Override:
     - Cross-tab / cross-restart SQLite WAL cache (`data/translation_cache.db`);
     - `POST /v1/feedback` ("修译") immediately updates the live cache AND appends to `data/feedback.jsonl`.
  5. Universal Ecosystem API Compatibility on One Port (`:18080`):
     - `POST /v1/translate/batch`  (Native Browser Extension high-concurrency DOM batch API)
     - `POST /v2/translate` & `/translate` (DeepL / DeepLX compatible: Zotero PDF Translate, Pot, Bob, Immersive)
     - `POST /v1/chat/completions` & `GET /v1/models` (OpenAI SDK compatible: Calibre, BallonsTranslator, CLI)
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import hmac
import http.client
import json
import os
import re
import sqlite3
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from data_glossary import DEFAULT_ACADEMIC_GLOSSARY, DEFAULT_JA_MANGA_GLOSSARY, EXACT_JA_INTERJECTIONS
from manga_ocr_engine import MangaVisionEngine, decode_data_url_or_base64

GATEWAY_VERSION = "1.2.0"

RE_KANA = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")
RE_KATAKANA_ONLY = re.compile(r"^[\u30a0-\u30ff・ー]+$")
RE_ASCII_TERM = re.compile(r"^[\x20-\x7e]+$")
RE_CJK = re.compile(r"[\u4e00-\u9fff]")
RE_LATIN_WORD = re.compile(r"[A-Za-z]{2,}")
RE_PLACEHOLDER = re.compile(r"<x(\d+)/>")
RE_PLACEHOLDER_ANY = re.compile(r"<x\d+/>")

RE_BIBTEX = re.compile(
    r"^\s*@(?:article|inproceedings|book|misc|phdthesis|mastersthesis|techreport|incollection|proceedings|unpublished|manual)\s*\{[\s\S]*,\s*[a-zA-Z_][\w-]*\s*=",
    re.IGNORECASE,
)
RE_RAW_JSON = re.compile(r'^\s*\{\s*"[^"]+"\s*:[\s\S]*\}\s*$')
RE_ONLY_URL = re.compile(r"^\s*https?://\S+\s*$", re.IGNORECASE)
RE_NON_PROSE_ONLY = re.compile(r"^[\s\d.,;:!?()\[\]{}<>+\-*/=^_|~`@#$%&\"'\\…—–―・。「」『』【】《》、！？♡♪☆★]+$")

# Raw inline spans to auto-wrap as temporary <xN/> tags if not already DOM-protected
RE_RAW_PROTECT = re.compile(
    r"(\$\$[\s\S]+?\$\$"
    r"|(?<!\\)\$[^\$\n]+?(?<!\\)\$"
    r"|\\\([\s\S]+?\\\)"
    r"|\\\[[\s\S]+?\\\]"
    r"|\\(?:cite|citep|citet|ref|eqref|label)\{[^{}]*\}"
    r"|`[^`\n]+`)"
)

ABBREV_SET = {
    "e.g.", "i.e.", "et al.", "fig.", "figs.", "eq.", "eqs.", "sec.", "secs.",
    "ref.", "refs.", "vs.", "dr.", "prof.", "mr.", "mrs.", "ms.", "no.", "nos.",
    "al.", "cf.", "approx.", "resp.", "inc.", "ltd.", "co.", "st.", "jr.", "sr.",
    "vol.", "pp.", "ch.", "dept.", "univ.",
}
RE_SENT_BOUNDARY_EN = re.compile(r'([.!?])(\s+)(?=[A-Z<"\'(\[])')
RE_SENT_BOUNDARY_ZH = re.compile(r"([。！？；])(\s*)")


def normalize_target_lang(raw_tl: str) -> str:
    tl = (raw_tl or "auto").lower().strip()
    if tl in {"en", "en-us", "en-gb", "english"}:
        return "en"
    if tl in {"zh", "zh-cn", "zh-hans", "zh-tw", "zh-hant", "chinese"}:
        return "zh"
    return "auto"


def detect_route(
    text: str,
    requested_route: str = "auto",
    target_lang: str = "zh",
    page_lang: str = "",
    domain_hint: str = "",
) -> Tuple[str, str, str]:
    """Returns (route_key, src_lang_label, tgt_lang_label)."""
    tl = normalize_target_lang(target_lang)
    if tl == "en":
        return "en", "Chinese", "English"

    clean = RE_PLACEHOLDER_ANY.sub(" ", text)
    clean = re.sub(r"https?://\S+", " ", clean)
    kana_cnt = len(RE_KANA.findall(clean))
    latin_words_list = RE_LATIN_WORD.findall(clean)
    latin_words = len(latin_words_list)
    cjk_cnt = len(RE_CJK.findall(clean))
    non_ws_len = max(1, len(re.sub(r"\s+", "", clean)))

    pl = (page_lang or "").lower().strip()
    dh = (domain_hint or "").lower().strip()
    is_ja_page = pl.startswith("ja") or dh.endswith(".jp") or any(
        d in dh for d in ("syosetu.com", "kakuyomu.jp", "pixiv.net", "dlsite.com", "dmm.co.jp", "booth.pm")
    )

    # Smart bidirectional auto-target: route predominantly Chinese prose (with zero Kana) to ZH -> EN
    if tl == "auto" and not is_ja_page and kana_cnt == 0 and not any(ch in clean for ch in ("♡", "♪", "々", "〆")):
        latin_chars = sum(len(w) for w in latin_words_list)
        if cjk_cnt >= 2 and (cjk_cnt / max(1, cjk_cnt + latin_chars)) >= 0.50:
            if pl.startswith("zh") or "「" not in clean:
                return "en", "Chinese", "English"

    if requested_route in {"ja", "ja_acg"}:
        return "ja", "Japanese", "Chinese"
    if requested_route in {"en", "en_academic_web"}:
        return "en", "English", "Chinese"

    # Guard against single-kana parentheticals in English prose (e.g. "Tokyo (とうきょう) serves as...")
    if latin_words >= 4 and (kana_cnt / non_ws_len) < 0.22:
        return "en", "English", "Chinese"
    if kana_cnt >= 1:
        return "ja", "Japanese", "Chinese"

    # Zero-kana short lines: check Japanese page/domain context or Japanese punctuation cues (`「馬鹿……！」`)
    if latin_words == 0 and (
        is_ja_page or any(ch in clean for ch in ("「", "」", "『", "』", "♡", "♪", "々", "〆"))
    ):
        return "ja", "Japanese", "Chinese"

    return "en", "English", "Chinese"


def check_passthrough(
    text: str,
    target_lang: str,
    page_lang: str = "",
    domain_hint: str = "",
    effective_tgt_label: str = "",
) -> Optional[str]:
    """Returns text verbatim if segment should not be sent to neural translation (BibTeX, JSON, pure symbols, etc.)."""
    s = text.strip()
    if not s:
        return ""
    without_tags = RE_PLACEHOLDER_ANY.sub("", s).strip()
    if not without_tags or RE_NON_PROSE_ONLY.match(without_tags):
        return s
    if RE_ONLY_URL.match(s) or RE_BIBTEX.match(s) or RE_RAW_JSON.match(s):
        return s

    tl = normalize_target_lang(target_lang)
    if tl == "en" or effective_tgt_label == "English":
        cjk_cnt = len(RE_CJK.findall(without_tags))
        if cjk_cnt == 0 and not RE_KANA.search(without_tags) and len(RE_LATIN_WORD.findall(without_tags)) >= 2:
            return s
        return None

    if tl == "zh" or effective_tgt_label == "Chinese":
        pl = (page_lang or "").lower()
        dh = (domain_hint or "").lower()
        is_ja_ctx = pl.startswith("ja") or dh.endswith(".jp") or "「" in s or "『" in s
        if not is_ja_ctx and not RE_KANA.search(without_tags):
            cjk_cnt = len(RE_CJK.findall(without_tags))
            latin_words = len(RE_LATIN_WORD.findall(without_tags))
            letters_and_cjk = cjk_cnt + sum(len(w) for w in RE_LATIN_WORD.findall(without_tags))
            if cjk_cnt >= 4 and latin_words <= 2 and (cjk_cnt / max(1, letters_and_cjk)) >= 0.80:
                return s
    return None


def _term_find_span(term: str, text: str) -> Optional[Tuple[int, int]]:
    if RE_ASCII_TERM.match(term):
        pat = re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(term)}(?![A-Za-z0-9_-])", re.IGNORECASE)
        m = pat.search(text)
        return m.span() if m else None
    if RE_KATAKANA_ONLY.match(term):
        pat = re.compile(rf"(?<![\u30a0-\u30ffー]){re.escape(term)}(?![\u30a0-\u30ffー])")
        m = pat.search(text)
        return m.span() if m else None
    idx = text.find(term)
    return (idx, idx + len(term)) if idx != -1 else None


def match_glossary_prefix(
    text: str,
    src_label: str,
    custom_glossary: Optional[Dict[str, str]] = None,
) -> str:
    hits: List[Tuple[str, str]] = []
    seen_keys = set()
    occupied_spans: List[Tuple[int, int]] = []

    def _overlaps(sp: Tuple[int, int]) -> bool:
        return any(not (sp[1] <= a or sp[0] >= b) for a, b in occupied_spans)

    if custom_glossary:
        sorted_custom = sorted(custom_glossary.items(), key=lambda kv: len(str(kv[0]).strip()), reverse=True)
        for k, v in sorted_custom:
            k_s, v_s = str(k).strip(), str(v).strip()
            if not k_s or not v_s or k_s.lower() in seen_keys:
                continue
            sp = _term_find_span(k_s, text)
            if sp and not _overlaps(sp):
                hits.append((k_s, v_s))
                seen_keys.add(k_s.lower())
                occupied_spans.append(sp)

    if src_label == "English":
        for k, v in DEFAULT_ACADEMIC_GLOSSARY:
            if len(hits) >= 5:
                break
            if k.lower() in seen_keys:
                continue
            sp = _term_find_span(k, text)
            if sp and not _overlaps(sp):
                hits.append((k, v))
                seen_keys.add(k.lower())
                occupied_spans.append(sp)
    elif src_label == "Japanese":
        for k, v in DEFAULT_JA_MANGA_GLOSSARY:
            if len(hits) >= 5:
                break
            if k.lower() in seen_keys:
                continue
            sp = _term_find_span(k, text)
            if sp and not _overlaps(sp):
                hits.append((k, v))
                seen_keys.add(k.lower())
                occupied_spans.append(sp)
    elif src_label == "Chinese":
        rev_pairs = sorted(DEFAULT_ACADEMIC_GLOSSARY, key=lambda kv: len(kv[1]), reverse=True)
        for en_term, zh_term in rev_pairs:
            if len(hits) >= 5:
                break
            if len(zh_term) < 2 or zh_term in seen_keys:
                continue
            sp = _term_find_span(zh_term, text)
            if sp and not _overlaps(sp):
                hits.append((zh_term, en_term))
                seen_keys.add(zh_term)
                occupied_spans.append(sp)

    if not hits:
        return ""
    return "Glossary: " + "; ".join(f"{k}={v}" for k, v in hits) + "\n"


def auto_protect_raw_spans(text: str) -> Tuple[str, Dict[str, str]]:
    """Wraps raw unmasked $...$, $$...$$, \\cite{...}, and `code` into temporary <xM/> placeholders."""
    existing = [int(m.group(1)) for m in RE_PLACEHOLDER.finditer(text)]
    next_id = (max(existing) + 1) if existing else 1
    temp_map: Dict[str, str] = {}

    def _repl(m: re.Match) -> str:
        nonlocal next_id
        span_txt = m.group(0)
        if RE_PLACEHOLDER.search(span_txt):
            return span_txt
        tag = f"<x{next_id}/>"
        temp_map[tag] = span_txt
        next_id += 1
        return tag

    protected = RE_RAW_PROTECT.sub(_repl, text)
    return protected, temp_map


def restore_raw_spans(text: str, temp_map: Dict[str, str]) -> str:
    for tag, raw in temp_map.items():
        text = text.replace(tag, raw)
    return text


def split_long_paragraph(text: str, src_label: str, max_chars: int = 300) -> List[str]:
    """Splits long multi-sentence EN/ZH paragraphs into 1-2 sentence chunks to prevent 1.5B state compression drops."""
    s = text.strip()
    if len(s) <= max_chars or src_label == "Japanese":
        return [s]

    if src_label == "English":
        parts: List[str] = []
        last = 0
        for m in RE_SENT_BOUNDARY_EN.finditer(s):
            end_punct = m.end(1)
            prefix = s[max(0, end_punct - 12) : end_punct].lower()
            if any(prefix.endswith(ab) for ab in ABBREV_SET):
                continue
            parts.append(s[last:end_punct].strip())
            last = m.end(2)
        if last < len(s):
            parts.append(s[last:].strip())
    else:
        raw_parts = RE_SENT_BOUNDARY_ZH.split(s)
        parts = []
        buf = ""
        for i, tok in enumerate(raw_parts):
            buf += tok
            if i % 3 == 2 and buf.strip():
                parts.append(buf.strip())
                buf = ""
        if buf.strip():
            parts.append(buf.strip())

    parts = [p for p in parts if p]
    if len(parts) <= 1:
        return [s]

    chunks: List[str] = []
    cur: List[str] = []
    cur_len = 0
    joiner = " " if src_label == "English" else ""
    for sent in parts:
        if cur and (cur_len + len(sent) > max_chars or len(cur) >= 2):
            chunks.append(joiner.join(cur))
            cur = [sent]
            cur_len = len(sent)
        else:
            cur.append(sent)
            cur_len += len(sent)
    if cur:
        chunks.append(joiner.join(cur))
    return chunks


def build_wire_prompt(
    text: str,
    src_label: str,
    tgt_label: str,
    prev_context: Optional[List[Dict[str, str]]] = None,
    custom_glossary: Optional[Dict[str, str]] = None,
) -> str:
    prefix = ""
    if (src_label in {"English", "Japanese"} and tgt_label == "Chinese") or (
        src_label == "Chinese" and tgt_label == "English"
    ):
        prefix += match_glossary_prefix(text, src_label, custom_glossary)
    if prev_context and src_label == "Japanese":
        lines = []
        for item in prev_context[-3:]:
            s = (item.get("src") or "").strip()
            t = (item.get("tgt") or "").strip()
            if s and t:
                lines.append(f"{s} => {t}")
        if lines:
            prefix += "Context:\n" + "\n".join(lines) + "\n"
    return f"{prefix}{src_label}: {text.strip()}\n\n{tgt_label}:"


def renumber_subchunk_tags(sub_txt: str) -> Tuple[str, List[Tuple[str, str]]]:
    seen_orig: List[str] = []
    for m in RE_PLACEHOLDER_ANY.finditer(sub_txt):
        tok = m.group(0)
        if tok not in seen_orig:
            seen_orig.append(tok)
    if not seen_orig or seen_orig == [f"<x{i+1}/>" for i in range(len(seen_orig))]:
        return sub_txt, []
    mapping: List[Tuple[str, str]] = []
    tmp_txt = sub_txt
    for idx, orig_tag in enumerate(seen_orig, start=1):
        canon_tag = f"<x{idx}/>"
        sentinel = f"__RWKV_TAG_{idx}__"
        tmp_txt = tmp_txt.replace(orig_tag, sentinel)
        mapping.append((canon_tag, orig_tag))
    for idx, (canon_tag, _) in enumerate(mapping, start=1):
        tmp_txt = tmp_txt.replace(f"__RWKV_TAG_{idx}__", canon_tag)
    return tmp_txt, mapping


def unrenumber_subchunk_tags(pred: str, mapping: List[Tuple[str, str]]) -> str:
    if not mapping:
        return pred
    tmp = pred
    for idx, (canon_tag, _) in enumerate(mapping, start=1):
        tmp = tmp.replace(canon_tag, f"__RWKV_RESTORE_{idx}__")
    for idx, (_, orig_tag) in enumerate(mapping, start=1):
        tmp = tmp.replace(f"__RWKV_RESTORE_{idx}__", orig_tag)
    return tmp


def placeholders_conserved(src: str, pred: str) -> bool:
    return collections.Counter(RE_PLACEHOLDER_ANY.findall(src)) == collections.Counter(RE_PLACEHOLDER_ANY.findall(pred))


class PersistentTranslationCache:
    """Thread-safe RAM LRU + SQLite WAL persistent translation & human-override cache."""

    def __init__(self, db_path: Optional[Path], max_ram_entries: int = 4096):
        self.enabled = db_path is not None
        self.db_path = db_path
        self.max_ram = max_ram_entries
        self._lock = threading.Lock()
        self._lru: "collections.OrderedDict[str, Tuple[str, str, bool]]" = collections.OrderedDict()
        self.hits = 0
        self.misses = 0
        self._conn: Optional[sqlite3.Connection] = None
        if self.enabled and db_path is not None:
            db_path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS translations (
                    cache_key TEXT PRIMARY KEY,
                    route TEXT NOT NULL,
                    tgt_lang TEXT NOT NULL,
                    src_text TEXT NOT NULL,
                    translation TEXT NOT NULL,
                    placeholders_ok INTEGER NOT NULL DEFAULT 1,
                    is_override INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL
                )
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_override_lookup ON translations(tgt_lang, src_text, is_override)"
            )
            self._conn.commit()

    @staticmethod
    def make_key(
        src_text: str,
        tgt_label: str,
        custom_glossary: Optional[Dict[str, str]] = None,
        prev_context: Optional[List[Dict[str, str]]] = None,
    ) -> str:
        g_sig = json.dumps(sorted((custom_glossary or {}).items()), ensure_ascii=False) if custom_glossary else ""
        c_sig = json.dumps(prev_context[-2:], ensure_ascii=False) if prev_context else ""
        raw = f"rwkv7_v1|{tgt_label}|{g_sig}|{c_sig}|{src_text}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def make_override_key(src_text: str, tgt_label: str) -> str:
        raw = f"override|{tgt_label}|{src_text.strip()}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def get(
        self,
        src_text: str,
        tgt_label: str,
        custom_glossary: Optional[Dict[str, str]] = None,
        prev_context: Optional[List[Dict[str, str]]] = None,
    ) -> Optional[Tuple[str, str, bool]]:
        if not self.enabled:
            return None
        ov_key = self.make_override_key(src_text, tgt_label)
        ck = self.make_key(src_text, tgt_label, custom_glossary, prev_context)
        with self._lock:
            for k in (ov_key, ck):
                if k in self._lru:
                    self._lru.move_to_end(k)
                    self.hits += 1
                    return self._lru[k]
            if self._conn is not None:
                for k in (ov_key, ck):
                    row = self._conn.execute(
                        "SELECT translation, route, placeholders_ok FROM translations WHERE cache_key = ?",
                        (k,),
                    ).fetchone()
                    if row:
                        val = (str(row[0]), str(row[1]), bool(row[2]))
                        self._put_ram_unlocked(k, val)
                        self.hits += 1
                        return val
            self.misses += 1
            return None

    def put(
        self,
        src_text: str,
        tgt_label: str,
        route: str,
        translation: str,
        placeholders_ok: bool,
        custom_glossary: Optional[Dict[str, str]] = None,
        prev_context: Optional[List[Dict[str, str]]] = None,
        is_override: bool = False,
    ) -> None:
        if not self.enabled or not translation:
            return
        ck = (
            self.make_override_key(src_text, tgt_label)
            if is_override
            else self.make_key(src_text, tgt_label, custom_glossary, prev_context)
        )
        val = (translation, route, placeholders_ok)
        now = int(time.time())
        with self._lock:
            self._put_ram_unlocked(ck, val)
            if self._conn is not None:
                self._conn.execute(
                    """
                    INSERT INTO translations(cache_key, route, tgt_lang, src_text, translation, placeholders_ok, is_override, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(cache_key) DO UPDATE SET
                        translation=excluded.translation,
                        route=excluded.route,
                        placeholders_ok=excluded.placeholders_ok,
                        is_override=excluded.is_override,
                        updated_at=excluded.updated_at
                    """,
                    (ck, route, tgt_label, src_text.strip(), translation, int(placeholders_ok), int(is_override), now),
                )
                self._conn.commit()

    def _put_ram_unlocked(self, k: str, val: Tuple[str, str, bool]) -> None:
        self._lru[k] = val
        self._lru.move_to_end(k)
        while len(self._lru) > self.max_ram:
            self._lru.popitem(last=False)

    def stats(self) -> dict:
        with self._lock:
            db_count = 0
            if self._conn is not None:
                row = self._conn.execute("SELECT COUNT(*) FROM translations").fetchone()
                db_count = int(row[0]) if row else 0
            return {
                "enabled": self.enabled,
                "hits": self.hits,
                "misses": self.misses,
                "ram_entries": len(self._lru),
                "sqlite_entries": db_count,
            }

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None


class BackendClient:
    """Persistent HTTP/1.1 Keep-Alive client to rwkv_lighting_cuda (:18060)."""

    def __init__(self, backend_url: str, en_adapter: str = "", ja_adapter: str = ""):
        self.backend_url = backend_url.rstrip("/")
        parsed = urllib.parse.urlparse(self.backend_url)
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or (443 if parsed.scheme == "https" else 80)
        self.scheme = parsed.scheme or "http"
        self.en_adapter = en_adapter
        self.ja_adapter = ja_adapter
        self._tls = threading.local()

    def _get_conn(self, reset: bool = False) -> http.client.HTTPConnection:
        conn: Optional[http.client.HTTPConnection] = getattr(self._tls, "conn", None)
        if conn is None or reset:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            if self.scheme == "https":
                conn = http.client.HTTPSConnection(self.host, self.port, timeout=180)
            else:
                conn = http.client.HTTPConnection(self.host, self.port, timeout=180)
            self._tls.conn = conn
        return conn

    def _request_json(self, method: str, path: str, payload: Optional[dict] = None, timeout: int = 180) -> dict:
        raw_body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        headers = {"Connection": "keep-alive"}
        if raw_body is not None:
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(raw_body))

        last_err: Optional[Exception] = None
        for attempt in range(2):
            conn = self._get_conn(reset=(attempt > 0))
            conn.timeout = timeout
            try:
                conn.request(method, path, body=raw_body, headers=headers)
                resp = conn.getresponse()
                data = resp.read()
                if resp.status >= 400:
                    raise RuntimeError(f"HTTP {resp.status}: {data.decode('utf-8', errors='replace')}")
                return json.loads(data.decode("utf-8"))
            except Exception as e:
                last_err = e
                self._get_conn(reset=True)
        assert last_err is not None
        raise last_err

    def register_adapter(self, adapter_id: str, path: Path) -> dict:
        return self._request_json("POST", "/v1/adapters", {"adapter_id": adapter_id, "path": str(path.resolve())}, timeout=30)

    def list_adapters(self) -> dict:
        return self._request_json("GET", "/v1/adapters", None, timeout=10)

    def batch_complete(self, prompts: List[str], route_key: str, max_tokens: Optional[int] = None) -> List[str]:
        adapter_id = self.ja_adapter if route_key == "ja" else self.en_adapter
        if max_tokens is None:
            longest_bytes = max((len(p.encode("utf-8")) for p in prompts), default=256)
            max_tokens = min(1792, max(512, int(longest_bytes * 1.25) + 256))
        payload: dict = {
            "contents": prompts,
            "stream": False,
            "max_tokens": max_tokens,
            "temperature": 0.2,
            "top_p": 0.3,
            "top_k": 50,
            "alpha_presence": 0.1,
            "alpha_frequency": 0.1,
            "alpha_decay": 0.996,
            "stop": ["\n\n"],
        }
        if adapter_id:
            payload["adapter_id"] = adapter_id
        body = self._request_json("POST", "/v1/batch/completions", payload, timeout=180)
        choices = sorted(body.get("choices", []), key=lambda c: c.get("index", 0))
        results: List[str] = []
        for ch in choices:
            txt = ch.get("message", {}).get("content", "")
            if txt.endswith("\n\n"):
                txt = txt[:-2]
            results.append(txt.strip())
        return results


def translate_segments_core(
    client: BackendClient,
    cache: PersistentTranslationCache,
    segments: List[dict],
    req_route: str = "auto",
    target_lang: str = "auto",
    domain_hint: str = "",
    page_lang: str = "",
    custom_gloss: Optional[Dict[str, str]] = None,
) -> Tuple[List[dict], float]:
    t0 = time.perf_counter()
    out_items: List[Optional[dict]] = [None] * len(segments)
    groups: Dict[str, List[Tuple[int, int, str, List[Tuple[str, str]], str, str, str]]] = {"en": [], "ja": []}
    seg_meta: Dict[int, dict] = {}

    for idx, seg in enumerate(segments):
        orig_txt = str(seg.get("text", "")).strip()
        seg_id = seg.get("id", str(idx))
        r_key, s_lbl, t_lbl = detect_route(orig_txt, req_route, target_lang, page_lang, domain_hint)

        passthrough = check_passthrough(orig_txt, target_lang, page_lang, domain_hint, effective_tgt_label=t_lbl)
        if passthrough is not None:
            out_items[idx] = {
                "id": seg_id,
                "route": r_key,
                "src_lang": s_lbl,
                "tgt_lang": t_lbl,
                "translation": passthrough,
                "placeholders_ok": True,
                "cached": True,
            }
            continue

        prev_ctx = seg.get("prev_context") or seg.get("context")
        cached_hit = cache.get(orig_txt, t_lbl, custom_gloss, prev_ctx)
        if cached_hit is not None:
            c_trans, c_route, c_ok = cached_hit
            out_items[idx] = {
                "id": seg_id,
                "route": c_route,
                "src_lang": s_lbl,
                "tgt_lang": t_lbl,
                "translation": c_trans,
                "placeholders_ok": c_ok,
                "cached": True,
            }
            continue

        prot_txt, temp_map = auto_protect_raw_spans(orig_txt)
        sub_chunks = split_long_paragraph(prot_txt, s_lbl)
        seg_meta[idx] = {
            "id": seg_id,
            "route": r_key,
            "s_lbl": s_lbl,
            "t_lbl": t_lbl,
            "orig_txt": orig_txt,
            "prev_ctx": prev_ctx,
            "temp_map": temp_map,
            "num_subs": len(sub_chunks),
            "sub_preds": [None] * len(sub_chunks),
            "sub_ok": [True] * len(sub_chunks),
        }
        for sub_i, sub_txt in enumerate(sub_chunks):
            canon_txt, tag_map = renumber_subchunk_tags(sub_txt)
            prompt = build_wire_prompt(
                canon_txt,
                s_lbl,
                t_lbl,
                prev_context=prev_ctx if sub_i == 0 else None,
                custom_glossary=custom_gloss,
            )
            groups[r_key].append((idx, sub_i, canon_txt, tag_map, s_lbl, t_lbl, prompt))

    if client.en_adapter == client.ja_adapter:
        batch_runs = [("en", groups["en"] + groups["ja"])]
    else:
        batch_runs = [("en", groups["en"]), ("ja", groups["ja"])]

    for r_key, items in batch_runs:
        if not items:
            continue
        preds = client.batch_complete([it[6] for it in items], route_key=r_key)
        for (seg_idx, sub_i, canon_txt, tag_map, s_lbl, t_lbl, _), pred in zip(items, preds):
            tag_ok = placeholders_conserved(canon_txt, pred)
            if not tag_ok and RE_PLACEHOLDER_ANY.search(canon_txt):
                retry_p = f"{s_lbl}: {canon_txt}\n\n{t_lbl}:"
                retry_out = client.batch_complete([retry_p], route_key=r_key)[0]
                if placeholders_conserved(canon_txt, retry_out):
                    pred = retry_out
                    tag_ok = True
            seg_meta[seg_idx]["sub_preds"][sub_i] = unrenumber_subchunk_tags(pred, tag_map)
            seg_meta[seg_idx]["sub_ok"][sub_i] = tag_ok

    for seg_idx, info in seg_meta.items():
        joiner = " " if info["t_lbl"] == "English" else ""
        joined = joiner.join(p or "" for p in info["sub_preds"]).strip()
        restored = restore_raw_spans(joined, info["temp_map"])
        final_ok = all(info["sub_ok"]) and placeholders_conserved(info["orig_txt"], restored)
        cache.put(
            src_text=info["orig_txt"],
            tgt_label=info["t_lbl"],
            route=info["route"],
            translation=restored,
            placeholders_ok=final_ok,
            custom_glossary=custom_gloss,
            prev_context=info["prev_ctx"],
        )
        out_items[seg_idx] = {
            "id": info["id"],
            "route": info["route"],
            "src_lang": info["s_lbl"],
            "tgt_lang": info["t_lbl"],
            "translation": restored,
            "placeholders_ok": final_ok,
            "cached": False,
        }

    dt_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return [it for it in out_items if it is not None], dt_ms


def _extract_openai_translation_input(messages: List[dict]) -> Tuple[str, str]:
    """Extracts source text and requested target language ('zh', 'en', or 'auto') from OpenAI chat messages."""
    sys_txt = ""
    user_txt = ""
    for m in messages:
        role = str(m.get("role", "")).lower()
        content = m.get("content", "")
        if isinstance(content, list):
            content = "\n".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
        content = str(content)
        if role == "system":
            sys_txt += "\n" + content
        elif role == "user":
            user_txt = content

    combined_hint = (sys_txt + "\n" + user_txt[:160]).lower()
    target_lang = "auto"
    if any(k in combined_hint for k in ("into english", "to english", "译为英文", "译成英文", "翻译成英文", "翻译为英语")):
        target_lang = "en"
    elif any(k in combined_hint for k in ("into chinese", "to chinese", "simplified chinese", "译为中文", "译成中文", "翻译成中文", "简体中文")):
        target_lang = "zh"

    # Strip common wrapper prefixes if external client embedded instructions inside the user message
    cleaned = re.sub(
        r"^(?:please\s+)?translate\s+(?:the\s+following\s+(?:text|paragraph|content)\s+)?(?:into|to)\s+(?:simplified\s+)?(?:chinese|english)\s*[:：\n]\s*",
        "",
        user_txt.strip(),
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"^请?将(?:以下|下面)(?:内容|文本|段落)?翻译(?:为|成)(?:简体)?(?:中文|英文|英语)\s*[:：\n]\s*",
        "",
        cleaned.strip(),
    )
    return cleaned or user_txt.strip(), target_lang


def make_handler(
    client: BackendClient,
    cache: PersistentTranslationCache,
    manga_engine: MangaVisionEngine,
    feedback_path: Path,
    api_key: str,
):
    class GatewayHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _send_cors(self) -> None:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header(
                "Access-Control-Allow-Headers",
                "Content-Type, Authorization, X-API-Key, Access-Control-Request-Private-Network",
            )
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Private-Network", "true")

        def _check_auth(self, body: Optional[dict] = None) -> bool:
            if not api_key:
                return True
            candidates: List[str] = []
            hdr = (self.headers.get("Authorization") or "").strip()
            if hdr:
                for prefix in ("Bearer ", "DeepL-Auth-Key "):
                    if hdr.startswith(prefix):
                        candidates.append(hdr[len(prefix) :].strip())
                candidates.append(hdr)
            x_key = (self.headers.get("X-API-Key") or "").strip()
            if x_key:
                candidates.append(x_key)
            if "?" in self.path:
                qs = urllib.parse.parse_qs(self.path.split("?", 1)[1])
                for qk in ("api_key", "auth_key"):
                    if qk in qs and qs[qk]:
                        candidates.append(str(qs[qk][-1]).strip())
            if body and isinstance(body, dict):
                bk = str(body.get("auth_key") or body.get("api_key") or "").strip()
                if bk:
                    candidates.append(bk)
            return any(hmac.compare_digest(c, api_key) for c in candidates if c)

        def _reply_json(self, obj: dict, status: int = 200) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self._send_cors()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self._send_cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:
            clean_path = self.path.split("?", 1)[0]
            if clean_path.startswith("/health"):
                try:
                    adapters = client.list_adapters()
                    self._reply_json(
                        {
                            "status": "ok",
                            "version": GATEWAY_VERSION,
                            "backend": client.backend_url if not api_key else "protected",
                            "mode": "w8a16" if not (client.en_adapter or client.ja_adapter) else "adapter",
                            "auth_required": bool(api_key),
                            "auth_valid": self._check_auth(),
                            "manga_webp": True,
                            "en_adapter": client.en_adapter,
                            "ja_adapter": client.ja_adapter,
                            "cache": cache.stats(),
                            "adapters": adapters,
                        }
                    )
                except Exception as e:
                    self._reply_json({"status": "degraded", "error": str(e), "cache": cache.stats()}, status=503)
                return

            if clean_path == "/v1/models":
                if not self._check_auth():
                    self._reply_json({"error": "unauthorized"}, status=401)
                    return
                self._reply_json(
                    {
                        "object": "list",
                        "data": [
                            {
                                "id": "rwkv7-1.5b-translator",
                                "object": "model",
                                "owned_by": "RWKV-OpenWorks",
                            }
                        ],
                    }
                )
                return

            self._reply_json({"error": "not found"}, status=404)

        def do_POST(self) -> None:
            clean_path = self.path.split("?", 1)[0]
            length = int(self.headers.get("Content-Length", "0"))
            header_authed = self._check_auth()
            # Reject unauthenticated oversized requests early; allow small DeepL form/JSON bodies to carry `auth_key`
            if not header_authed and (clean_path not in {"/v2/translate", "/translate"} or length > 1_048_576):
                self._reply_json({"error": "unauthorized"}, status=401)
                return
            raw_body = self.rfile.read(length) if length > 0 else b"{}"
            ctype = (self.headers.get("Content-Type") or "").lower()

            if "application/x-www-form-urlencoded" in ctype:
                qs = urllib.parse.parse_qs(raw_body.decode("utf-8", errors="replace"))
                body = {k: (v if k == "text" else v[-1]) for k, v in qs.items()}
            else:
                try:
                    body = json.loads(raw_body.decode("utf-8"))
                except Exception:
                    self._reply_json({"error": "invalid json"}, status=400)
                    return

            if not header_authed and not self._check_auth(body):
                self._reply_json({"error": "unauthorized"}, status=401)
                return

            if clean_path.startswith("/v1/feedback"):
                src = str(body.get("src", "")).strip()
                new_tgt = str(body.get("new_tgt", "")).strip()
                route = str(body.get("route", "en")).strip() or "en"
                tgt_lang_code = normalize_target_lang(str(body.get("target_lang", "")))
                if tgt_lang_code == "auto":
                    _, _, t_lbl = detect_route(src, "auto", "auto")
                else:
                    t_lbl = "English" if tgt_lang_code == "en" else "Chinese"

                record = {
                    "ts": int(time.time()),
                    "domain": body.get("domain", ""),
                    "route": route,
                    "target_lang": t_lbl,
                    "src": src,
                    "old_tgt": body.get("old_tgt", ""),
                    "new_tgt": new_tgt,
                }
                feedback_path.parent.mkdir(parents=True, exist_ok=True)
                with open(feedback_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(record, ensure_ascii=False) + "\n")
                if src and new_tgt:
                    cache.put(
                        src_text=src,
                        tgt_label=t_lbl,
                        route=route,
                        translation=new_tgt,
                        placeholders_ok=placeholders_conserved(src, new_tgt),
                        is_override=True,
                    )
                self._reply_json({"ok": True})
                return

            if clean_path.startswith("/v1/translate/batch"):
                segments = body.get("segments", [])
                if not isinstance(segments, list) or not segments:
                    self._reply_json({"error": "segments array required"}, status=400)
                    return
                page_ctx = body.get("page_context") or {}
                try:
                    out_items, dt_ms = translate_segments_core(
                        client=client,
                        cache=cache,
                        segments=segments,
                        req_route=str(body.get("route", "auto")),
                        target_lang=str(body.get("target_lang", "auto")),
                        domain_hint=str(body.get("domain_hint", "")),
                        page_lang=str(page_ctx.get("lang") or body.get("page_lang") or ""),
                        custom_gloss=page_ctx.get("glossary") or body.get("glossary") or None,
                    )
                except Exception as e:
                    self._reply_json({"error": f"backend inference error: {e}"}, status=502)
                    return
                self._reply_json({"translations": out_items, "elapsed_ms": dt_ms})
                return

            # In-Browser Manga / Comic Image & Canvas Translation (`POST /v1/translate/manga_image`)
            if clean_path == "/v1/translate/manga_image":
                img_b64 = str(body.get("image_base64", "")).strip()
                if not img_b64:
                    self._reply_json({"error": "image_base64 required"}, status=400)
                    return
                t_all0 = time.perf_counter()
                try:
                    img_bytes = decode_data_url_or_base64(img_b64)
                except Exception as e:
                    self._reply_json({"error": f"invalid base64 image: {e}"}, status=400)
                    return

                src_lang = str(body.get("source_lang", "auto")).strip() or "auto"
                target_lang = str(body.get("target_lang", "zh")).strip() or "zh"
                if target_lang == "auto":
                    target_lang = "zh"
                domain_hint = str(body.get("domain_hint", ""))
                custom_gloss = body.get("glossary") or (body.get("page_context") or {}).get("glossary") or None
                prev_ctx = body.get("prev_context") or []

                render_image = bool(body.get("render_image", True))
                raw_fmt = str(body.get("output_format", "webp")).lower().strip()
                if raw_fmt == "jpg":
                    raw_fmt = "jpeg"
                out_fmt = raw_fmt if raw_fmt in {"webp", "jpeg", "png"} else "webp"
                try:
                    img_qual = max(50, min(98, int(body.get("image_quality", 86))))
                except Exception:
                    img_qual = 86

                img_sha = hashlib.sha256(img_bytes).hexdigest()
                cache_tag = f"v12_bilingual_scanlation_{out_fmt}" if render_image else "v12_bilingual_boxes"
                img_cache_key = f"__manga_img_{cache_tag}__:{img_sha}"
                cached_img = cache.get(img_cache_key, f"{target_lang}:{src_lang}", custom_gloss)
                if cached_img is not None:
                    try:
                        cached_payload = json.loads(cached_img[0])
                        cached_payload["cached"] = True
                        cached_payload["elapsed_ms"] = round((time.perf_counter() - t_all0) * 1000.0, 1)
                        self._reply_json(cached_payload)
                        return
                    except Exception:
                        pass

                try:
                    bubbles, v_meta = manga_engine.extract_bubbles(img_bytes, source_lang=src_lang)
                except Exception as e:
                    self._reply_json({"error": f"manga vision OCR error: {e}"}, status=500)
                    return

                if not bubbles:
                    empty_res = {
                        "bubbles": [],
                        "meta": v_meta,
                        "cached": False,
                        "elapsed_ms": round((time.perf_counter() - t_all0) * 1000.0, 1),
                    }
                    self._reply_json(empty_res)
                    return

                eff_page_lang = "ja" if v_meta.get("lang") == "ja" else "en"
                # Use `"auto"` per-segment routing when a page mixes English speech bubbles + Japanese SFX (`ドキッ`)!
                bubble_langs = {b.get("lang", eff_page_lang) for b in bubbles}
                eff_route = "auto" if len(bubble_langs) > 1 else ("ja_acg" if eff_page_lang == "ja" else "en_academic_web")
                try:
                    if eff_page_lang == "ja" and len(bubbles) <= 18:
                        # Sequential reading-order dialogue chaining + split-sentence double-bubble joint translation!
                        rolling_ctx = [
                            c for c in (prev_ctx if isinstance(prev_ctx, list) else [])
                            if isinstance(c, dict) and c.get("src") and c.get("tgt")
                        ][-3:]
                        t_items: List[dict] = []
                        mt_ms = 0.0
                        page_h = max(1.0, float(v_meta.get("height") or 1200.0))

                        def _can_join_split_bubbles(b1: dict, b2: dict) -> bool:
                            if not (b1.get("in_bubble") and b2.get("in_bubble")):
                                return False
                            s1 = (b1.get("src_text") or "").strip()
                            s2 = (b2.get("src_text") or "").strip()
                            if not (2 <= len(s1) <= 18 and 2 <= len(s2) <= 28):
                                return False
                            if s1 in EXACT_JA_INTERJECTIONS or s2 in EXACT_JA_INTERJECTIONS:
                                return False
                            if s1[-1] in ".!?。！？…―—~～」』）)":
                                return False
                            cont_endings = ("に", "は", "が", "を", "で", "て", "と", "も", "へ", "ば", "の", "から", "けど", "なら", "し", "、")
                            if not s1.endswith(cont_endings):
                                return False
                            tb1 = b1.get("text_box_px") or [0, 0, 0, 0]
                            tb2 = b2.get("text_box_px") or [0, 0, 0, 0]
                            cy1 = 0.5 * (tb1[1] + tb1[3])
                            cy2 = 0.5 * (tb2[1] + tb2[3])
                            return abs(cy1 - cy2) <= page_h * 0.36

                        bi = 0
                        while bi < len(bubbles):
                            b = bubbles[bi]
                            s_cur = (b.get("src_text") or "").strip()

                            # 1. Exact short manga reaction interjections (`…へぇ` -> `……哦？`, `ふっ` -> `呵`)
                            if target_lang == "zh" and s_cur in EXACT_JA_INTERJECTIONS:
                                tr_fixed = EXACT_JA_INTERJECTIONS[s_cur]
                                t_items.append({"id": b["id"], "translation": tr_fixed, "route": "ja"})
                                rolling_ctx.append({"src": s_cur, "tgt": tr_fixed})
                                bi += 1
                                continue

                            # 2. Split-sentence double bubble (e.g. `ならばその身に` + `重き一撃刻んでくれよう`)
                            if target_lang == "zh" and bi + 1 < len(bubbles) and _can_join_split_bubbles(b, bubbles[bi + 1]):
                                b_next = bubbles[bi + 1]
                                s_next = (b_next.get("src_text") or "").strip()
                                s_clean1 = s_cur.rstrip("、")
                                joint_src = f"{s_clean1}、{s_next}"
                                joint_seg = [{
                                    "id": b["id"],
                                    "text": joint_src,
                                    "prev_context": list(rolling_ctx[-3:]) if rolling_ctx else None,
                                }]
                                j_items, j_ms = translate_segments_core(
                                    client=client,
                                    cache=cache,
                                    segments=joint_seg,
                                    req_route=eff_route,
                                    target_lang=target_lang,
                                    domain_hint=domain_hint,
                                    page_lang=eff_page_lang,
                                    custom_gloss=custom_gloss,
                                )
                                mt_ms += j_ms
                                j_tr = (j_items[0].get("translation") or "").strip()
                                split_m = re.split(r"[，,；]", j_tr, maxsplit=1)
                                if len(split_m) == 2 and len(split_m[0].strip()) >= 2 and len(split_m[1].strip()) >= 2:
                                    p1, p2 = split_m[0].strip(), split_m[1].strip()
                                    t_items.append({"id": b["id"], "translation": p1, "route": "ja"})
                                    t_items.append({"id": b_next["id"], "translation": p2, "route": "ja"})
                                    rolling_ctx.append({"src": joint_src, "tgt": j_tr})
                                    bi += 2
                                    continue

                            # 3. Standard single bubble with rolling page dialogue context
                            one_seg = [{
                                "id": b["id"],
                                "text": s_cur,
                                "prev_context": list(rolling_ctx[-3:]) if rolling_ctx else None,
                            }]
                            sub_items, sub_ms = translate_segments_core(
                                client=client,
                                cache=cache,
                                segments=one_seg,
                                req_route=eff_route,
                                target_lang=target_lang,
                                domain_hint=domain_hint,
                                page_lang=eff_page_lang,
                                custom_gloss=custom_gloss,
                            )
                            mt_ms += sub_ms
                            tr_one = sub_items[0]
                            t_items.append(tr_one)
                            if s_cur and tr_one.get("translation"):
                                rolling_ctx.append({"src": s_cur, "tgt": tr_one["translation"]})
                            bi += 1
                        mt_ms = round(mt_ms, 1)
                    else:
                        segs = [
                            {
                                "id": b["id"],
                                "text": b["src_text"],
                                "prev_context": prev_ctx if idx == 0 else None,
                            }
                            for idx, b in enumerate(bubbles)
                        ]
                        t_items, mt_ms = translate_segments_core(
                            client=client,
                            cache=cache,
                            segments=segs,
                            req_route=eff_route,
                            target_lang=target_lang,
                            domain_hint=domain_hint,
                            page_lang=eff_page_lang,
                            custom_gloss=custom_gloss,
                        )
                except Exception as e:
                    self._reply_json({"error": f"backend inference error: {e}"}, status=502)
                    return

                for b, tr in zip(bubbles, t_items):
                    b["translation"] = tr["translation"]
                    b["route"] = tr["route"]

                translated_data_url = ""
                if render_image:
                    try:
                        translated_data_url, render_ms = manga_engine.inpaint_and_typeset_manga(
                            img_bytes,
                            bubbles,
                            quality=img_qual,
                            output_format=out_fmt,
                        )
                        v_meta["render_ms"] = render_ms
                        v_meta["output_format"] = out_fmt
                        v_meta["payload_kb"] = round((len(translated_data_url) * 3 / 4) / 1024.0, 1)
                    except Exception as e:
                        v_meta["render_error"] = str(e)

                v_meta["mt_ms"] = mt_ms
                to_cache_obj = {"bubbles": bubbles, "meta": v_meta}
                if translated_data_url:
                    to_cache_obj["translated_image_data_url"] = translated_data_url

                final_payload = dict(to_cache_obj)
                final_payload["cached"] = False
                final_payload["elapsed_ms"] = round((time.perf_counter() - t_all0) * 1000.0, 1)
                print(
                    f"[Manga] OK bubbles={len(bubbles)} lang={eff_page_lang} fmt={out_fmt} "
                    f"kb={v_meta.get('payload_kb', 0)} total_ms={final_payload['elapsed_ms']}",
                    flush=True,
                )

                cache.put(
                    src_text=img_cache_key,
                    tgt_label=f"{target_lang}:{src_lang}",
                    route=eff_page_lang,
                    translation=json.dumps(to_cache_obj, ensure_ascii=False),
                    placeholders_ok=True,
                    custom_glossary=custom_gloss,
                )
                self._reply_json(final_payload)
                return

            # DeepL (`/v2/translate`) & DeepLX (`/translate`) compatibility for Zotero PDF Translate, Pot, Bob, etc.
            if clean_path in {"/v2/translate", "/translate"}:
                raw_texts = body.get("text", "")
                if isinstance(raw_texts, str):
                    texts = [raw_texts]
                elif isinstance(raw_texts, list):
                    texts = [str(x) for x in raw_texts]
                else:
                    self._reply_json({"error": "text field required"}, status=400)
                    return
                tl = normalize_target_lang(str(body.get("target_lang", body.get("target_language", "auto"))))
                segs = [{"id": str(i), "text": t} for i, t in enumerate(texts)]
                try:
                    items, dt_ms = translate_segments_core(client, cache, segs, target_lang=tl)
                except Exception as e:
                    self._reply_json({"error": f"backend inference error: {e}"}, status=502)
                    return
                lang_code_map = {"English": "EN", "Japanese": "JA", "Chinese": "ZH"}
                deepl_list = [
                    {
                        "detected_source_language": lang_code_map.get(it.get("src_lang", "English"), "EN"),
                        "text": it["translation"],
                    }
                    for it in items
                ]
                joined_single = "\n".join(it["translation"] for it in items)
                self._reply_json(
                    {
                        "code": 200,
                        "id": int(time.time() * 1000),
                        "data": joined_single,
                        "alternatives": [],
                        "translations": deepl_list,
                        "elapsed_ms": dt_ms,
                    }
                )
                return

            # OpenAI Chat Completions (`/v1/chat/completions`) compatibility for Calibre, BallonsTranslator, SDKs
            if clean_path == "/v1/chat/completions":
                messages = body.get("messages", [])
                if not isinstance(messages, list) or not messages:
                    self._reply_json({"error": "messages array required"}, status=400)
                    return
                src_txt, tl = _extract_openai_translation_input(messages)
                paragraphs = [p for p in src_txt.split("\n") if p.strip()] or [src_txt]
                segs = [{"id": str(i), "text": p} for i, p in enumerate(paragraphs)]
                try:
                    items, _ = translate_segments_core(client, cache, segs, target_lang=tl)
                except Exception as e:
                    self._reply_json({"error": f"backend inference error: {e}"}, status=502)
                    return
                final_text = "\n".join(it["translation"] for it in items)
                if body.get("stream"):
                    chunk_id = f"chatcmpl-rwkv-{int(time.time() * 1000)}"
                    self.send_response(200)
                    self._send_cors()
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    delta_pkt = {
                        "id": chunk_id,
                        "object": "chat.completion.chunk",
                        "created": int(time.time()),
                        "model": body.get("model", "rwkv7-1.5b-translator"),
                        "choices": [{"index": 0, "delta": {"role": "assistant", "content": final_text}, "finish_reason": None}],
                    }
                    done_pkt = {
                        "id": chunk_id,
                        "object": "chat.completion.chunk",
                        "created": int(time.time()),
                        "model": body.get("model", "rwkv7-1.5b-translator"),
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    }
                    self.wfile.write(f"data: {json.dumps(delta_pkt, ensure_ascii=False)}\n\n".encode("utf-8"))
                    self.wfile.write(f"data: {json.dumps(done_pkt, ensure_ascii=False)}\n\ndata: [DONE]\n\n".encode("utf-8"))
                    return
                self._reply_json(
                    {
                        "id": f"chatcmpl-rwkv-{int(time.time() * 1000)}",
                        "object": "chat.completion",
                        "created": int(time.time()),
                        "model": body.get("model", "rwkv7-1.5b-translator"),
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": final_text},
                                "finish_reason": "stop",
                            }
                        ],
                    }
                )
                return

            self._reply_json({"error": "not found"}, status=404)

        def log_message(self, fmt: str, *args) -> None:
            return

    return GatewayHandler


def main() -> None:
    ap = argparse.ArgumentParser(description="RWKV-7 1.5B Universal High-Concurrency Translation Gateway")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=18080)
    ap.add_argument("--backend", default="http://127.0.0.1:18060")
    ap.add_argument("--en-adapter-id", default="", help="Optional PEFT adapter ID")
    ap.add_argument("--en-adapter-path", type=Path, default=None)
    ap.add_argument("--ja-adapter-id", default="", help="Optional PEFT adapter ID")
    ap.add_argument("--ja-adapter-path", type=Path, default=None)
    default_root = Path(__file__).resolve().parent.parent
    ap.add_argument("--feedback", type=Path, default=default_root / "data/feedback.jsonl")
    ap.add_argument("--cache-db", default=str(default_root / "data/translation_cache.db"), help="SQLite cache path (empty string to disable)")
    ap.add_argument("--manga-model-dir", type=Path, default=default_root / "models/manga_vision")
    ap.add_argument("--api-key", default=os.environ.get("RWKV_API_KEY", ""))
    args = ap.parse_args()

    cache_path = Path(args.cache_db) if args.cache_db else None
    cache = PersistentTranslationCache(cache_path)
    manga_engine = MangaVisionEngine(args.manga_model_dir)

    client = BackendClient(args.backend, args.en_adapter_id, args.ja_adapter_id)
    if args.en_adapter_path and args.en_adapter_path.exists():
        print("Registering EN adapter:", client.register_adapter(args.en_adapter_id, args.en_adapter_path), flush=True)
    if args.ja_adapter_path and args.ja_adapter_path.exists():
        print("Registering JA adapter:", client.register_adapter(args.ja_adapter_id, args.ja_adapter_path), flush=True)

    srv = ThreadingHTTPServer((args.host, args.port), make_handler(client, cache, manga_engine, args.feedback, args.api_key))
    print(
        f"RWKV-7 Translation Gateway v{GATEWAY_VERSION} listening on http://{args.host}:{args.port} -> {args.backend} "
        f"(Endpoints: /v1/translate/batch, /v1/translate/manga_image, /v2/translate, /translate, /v1/chat/completions)",
        flush=True,
    )
    srv.serve_forever()


if __name__ == "__main__":
    main()
