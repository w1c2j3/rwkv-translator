// RWKV-7 Content Script v2: Non-destructive DOM bilingual renderer with
// KaTeX/MathJax/code/link <xN/> placeholder preservation, table-safe insertion & Japanese <ruby> handling.

(() => {
  if (window.__RWKV_TRANS_LOADED__) return;
  window.__RWKV_TRANS_LOADED__ = true;

  const INLINE_PROTECT_SELECTOR =
    ".katex, .MathJax, mjx-container, math, code, var, kbd, samp, sup.reference, a[href]";
  const SKIP_CONTAINER_SELECTOR =
    "nav, header, footer, aside, pre, code, script, style, noscript, svg, canvas, textarea, input, button, select, option, " +
    "[data-rwkv-trans='1'], [hidden], [aria-hidden='true'], [contenteditable='true'], [translate='no'], .notranslate, " +
    "[role='navigation'], [role='menubar'], [role='menu'], [role='menuitem'], [role='toolbar'], [role='tablist'], [role='tab'], [role='button'], [role='dialog'], " +
    ".katex, .MathJax, .MathJax_Display, mjx-container, .ltx_eqn_table, .ltx_equation, .ltx_equationgroup, " +
    ".list-authors, .authors, .ltx_authors, .ltx_role_author, .submission-history, .dateline, .metatable, .paging, .pagination, .breadcrumbs";
  const STRIP_NOISE_SELECTOR =
    "[data-rwkv-trans='1'], [hidden], .sr-only, .visually-hidden, .mw-editsection, a.headerlink, a.anchor, .anchorjs-link, .copy-code-button";
  const BLOCK_SELECTOR =
    "p, li, blockquote, h1, h2, h3, h4, h5, h6, td, th, dd, figcaption, summary, div";
  const NESTED_BLOCK_CHILD_SELECTOR =
    "p, div:not([data-rwkv-trans='1']), ul, ol, dl, dt, dd, table, pre, blockquote, h1, h2, h3, h4, h5, h6, section, article, main, nav, header, footer, aside, form, figure, figcaption, details";
  const APPEND_INSIDE_TAGS = new Set(["TD", "TH", "LI", "DD", "BLOCKQUOTE", "FIGCAPTION", "SUMMARY"]);
  const CONTAINER_CHECK_TAGS = new Set(["DIV", "DD", "LI", "TD", "TH", "BLOCKQUOTE", "FIGCAPTION"]);

  const RE_KANA = /[\u3040-\u309f\u30a0-\u30ff]/;
  const RE_CJK = /[\u4e00-\u9fff]/g;
  const RE_LATIN_WORD = /[A-Za-z]{2,}/g;
  const RE_ONLY_NON_TEXT = /^[\s\d\p{P}\p{S}]+$/u;

  let pageActive = false;
  let activePageTargetLang = "zh";
  let currentDisplayMode = "bilingual";
  let selectionIconEnabled = true;
  let observer = null;
  let mutationObs = null;
  let pendingQueue = [];
  let flushTimer = null;
  const memoryCache = new Map();
  const translatedPairs = []; // [{el, blockDiv, srcText}] for live bilingual <-> replace mode switching
  const recentJaContext = []; // Ring buffer of {src, tgt} for Japanese pronoun resolution

  function getPageLang() {
    return ((document.documentElement && document.documentElement.lang) || "").toLowerCase().trim();
  }

  function isChineseText(textWithoutTags) {
    if (RE_KANA.test(textWithoutTags)) return false;
    const cjkMatches = textWithoutTags.match(RE_CJK) || [];
    const latinWords = textWithoutTags.match(RE_LATIN_WORD) || [];
    const latinChars = latinWords.reduce((acc, w) => acc + w.length, 0);
    return (
      cjkMatches.length >= 2 &&
      cjkMatches.length / Math.max(1, cjkMatches.length + latinChars) >= 0.45
    );
  }

  function isPureEnglishText(textWithoutTags) {
    if (RE_KANA.test(textWithoutTags)) return false;
    const cjkMatches = textWithoutTags.match(RE_CJK) || [];
    const latinWords = textWithoutTags.match(RE_LATIN_WORD) || [];
    return cjkMatches.length === 0 && latinWords.length >= 2;
  }

  function detectChinesePage() {
    if (isJapanesePage()) return false;
    const lang = getPageLang();
    if (lang.startsWith("zh")) return true;
    const blocks = Array.from(document.querySelectorAll("p, h1, h2, h3, li")).slice(0, 24);
    let zhBlocks = 0;
    let totalSampled = 0;
    for (const b of blocks) {
      const t = (b.textContent || "").trim();
      if (t.length < 6) continue;
      totalSampled += 1;
      if (isChineseText(t)) zhBlocks += 1;
    }
    return totalSampled >= 3 && zhBlocks / totalSampled >= 0.6;
  }

  function isJapanesePage() {
    const lang = getPageLang();
    const host = (location.hostname || "").toLowerCase();
    return (
      lang.startsWith("ja") ||
      host.endsWith(".jp") ||
      host.includes("syosetu.com") ||
      host.includes("pixiv.net") ||
      host.includes("dlsite.com") ||
      host.includes("booth.pm")
    );
  }

  // 1. arXiv PDF / Abstract -> Official HTML full-paper one-click helper
  function checkArxivPdf() {
    const m = location.href.match(/^https?:\/\/arxiv\.org\/(?:pdf|abs)\/([0-9.]+(?:v\d+)?)/i);
    if (!m) return;
    const htmlUrl = `https://arxiv.org/html/${m[1]}`;
    const banner = document.createElement("div");
    banner.className = "rwkv-arxiv-banner";
    banner.setAttribute("data-rwkv-trans", "1");
    banner.innerHTML = `<span>RWKV 学术模式：切换官方 HTML 版可 100% 保公式双语秒翻</span><a href="${htmlUrl}">打开 HTML 版</a>`;
    document.documentElement.appendChild(banner);
  }
  checkArxivPdf();

  // 2. Extract clean text with <ruby><rt> stripping & <xN/> placeholder map
  function extractWithPlaceholders(el) {
    const clone = el.cloneNode(true);
    // Strip CSS display:none children (e.g. arXiv hidden <span class="descriptor">Title:</span>) before extracting text
    const origAll = el.querySelectorAll("*");
    const cloneAll = clone.querySelectorAll("*");
    if (origAll.length === cloneAll.length) {
      for (let i = 0; i < origAll.length; i++) {
        const origNode = origAll[i];
        if (origNode.closest(".katex, .MathJax, mjx-container, math")) continue;
        if (origNode.hidden || window.getComputedStyle(origNode).display === "none") {
          cloneAll[i].remove();
        }
      }
    }
    clone.querySelectorAll(STRIP_NOISE_SELECTOR).forEach((n) => n.remove());

    // Critical for Japanese websites: strip <rt>/<rp> furigana and collapse intra-ruby indentation newlines!
    clone.querySelectorAll("ruby").forEach((rb) => {
      rb.querySelectorAll("rt, rp").forEach((n) => n.remove());
      rb.textContent = (rb.textContent || "").replace(/\s+/g, "");
    });
    clone.querySelectorAll("rt, rp").forEach((n) => n.remove());

    const nodeMap = new Map();
    let idx = 1;

    // Replace inline equations, code elements & technical/citation links with <x1/> .. <x32/>
    const protectedNodes = Array.from(clone.querySelectorAll(INLINE_PROTECT_SELECTOR));
    for (const pNode of protectedNodes) {
      if (!clone.contains(pNode)) continue;
      if (pNode.tagName === "A") {
        const aTxt = (pNode.textContent || "").trim();
        // Protect citations, arXiv/version IDs, URLs, code identifiers & acronyms; let normal prose word links translate!
        const hasCodeOrMath = pNode.querySelector(".katex, .MathJax, mjx-container, math, code");
        const isCitationOrToken =
          !hasCodeOrMath &&
          aTxt.length > 0 &&
          aTxt.length <= 48 &&
          (/^\[?\d+(?:[,\-–]\d+)*\]?$/.test(aTxt) ||
            /\b(?:et al\.|(?:19|20)\d\d[a-z]?)\b/.test(aTxt) ||
            (!/\s/.test(aTxt) &&
              (/[0-9_/:@#+=]/.test(aTxt) ||
                /^[a-z]+(?:[A-Z][a-z0-9]+)+$/.test(aTxt) ||
                /^[A-Z]{2,10}$/.test(aTxt))));
        if (!isCitationOrToken) continue;
      }
      if (idx > 32) break;
      const tag = `<x${idx}/>`;
      nodeMap.set(String(idx), pNode.cloneNode(true));
      pNode.replaceWith(document.createTextNode(tag));
      idx += 1;
    }

    const rawText = (clone.textContent || "").replace(/\s+/g, " ").trim();
    return { text: rawText, nodeMap };
  }

  // 3. Reconstruct translated DOM safely with zero innerHTML XSS and intact math/code/link nodes
  function renderTranslationIntoContainer(container, translatedText, nodeMap) {
    container.textContent = "";
    const parts = translatedText.split(/<x(\d+)\/>/g);
    for (let i = 0; i < parts.length; i++) {
      if (i % 2 === 0) {
        if (parts[i]) container.appendChild(document.createTextNode(parts[i]));
      } else {
        const key = parts[i];
        const saved = nodeMap.get(key);
        if (saved) {
          container.appendChild(saved.cloneNode(true));
        } else {
          container.appendChild(document.createTextNode(`<x${key}/>`));
        }
      }
    }
  }

  function isAlreadySimplifiedChinese(textWithoutTags) {
    if (isJapanesePage() || RE_KANA.test(textWithoutTags)) return false;
    if (/[「」『』]/.test(textWithoutTags)) return false;
    const cjkMatches = textWithoutTags.match(RE_CJK) || [];
    const latinWords = textWithoutTags.match(RE_LATIN_WORD) || [];
    const latinChars = latinWords.reduce((acc, w) => acc + w.length, 0);
    return (
      cjkMatches.length >= 4 &&
      latinWords.length <= 2 &&
      cjkMatches.length / Math.max(1, cjkMatches.length + latinChars) >= 0.8
    );
  }

  function isEligibleBlock(el) {
    if (!el || el.nodeType !== Node.ELEMENT_NODE) return false;
    if (el.getAttribute("data-rwkv-scanned") === "1") return false;
    if (el.closest(SKIP_CONTAINER_SELECTOR)) return false;
    // Skip container blocks that wrap nested block elements (prevents parent+child double translation)
    if (CONTAINER_CHECK_TAGS.has(el.tagName)) {
      if (el.querySelector(NESTED_BLOCK_CHILD_SELECTOR)) return false;
    }
    const cs = window.getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden") return false;
    const txt = (el.textContent || "").replace(/\s+/g, " ").trim();
    if (txt.length < 2 || RE_ONLY_NON_TEXT.test(txt)) return false;
    // Prevent generic leaf <div> UI badges/buttons ("Log in", "Donate", "1-50") from translating while keeping prose/titles
    if (el.tagName === "DIV") {
      const hasCjkOrKana = RE_KANA.test(txt) || (txt.match(RE_CJK) || []).length >= 2;
      if (!hasCjkOrKana) {
        const words = txt.match(RE_LATIN_WORD) || [];
        const isKnownContentDiv = el.matches(
          ".list-title, .list-comments, .list-subjects, [data-testid='tweetText'], .commtext, .markdown-body"
        );
        if (!isKnownContentDiv && (words.length < 3 || txt.length < 16)) return false;
      }
    }
    return true;
  }

  function attachFeedbackButton(blockDiv, srcText, stateBox, routeKey, spanHolder, nodeMap) {
    const btn = document.createElement("button");
    btn.className = "rwkv-trans-edit-btn";
    btn.textContent = "修译";
    btn.title = "修正此段译文并回流至训练库";
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const cur = stateBox.value;
      const edited = window.prompt("修改译文（保留 <x1/> 等占位符，提交后自动记入 NoRA 增量语料库）：", cur);
      if (edited && edited.trim() && edited.trim() !== cur) {
        const nextVal = edited.trim();
        stateBox.value = nextVal;
        memoryCache.set(`${activePageTargetLang}::${srcText}`, { translation: nextVal, route: routeKey });
        renderTranslationIntoContainer(spanHolder, nextVal, nodeMap);
        chrome.runtime.sendMessage({
          type: "RWKV_SEND_FEEDBACK",
          payload: {
            domain: location.hostname,
            route: routeKey,
            target_lang: activePageTargetLang,
            src: srcText,
            old_tgt: cur,
            new_tgt: nextVal
          }
        });
      }
    });
    blockDiv.prepend(btn);
  }

  function scheduleFlush() {
    if (flushTimer) return;
    flushTimer = setTimeout(flushBatch, 120);
  }

  async function flushBatch() {
    flushTimer = null;
    if (!pendingQueue.length) return;
    const jaPage = isJapanesePage();
    // Use 6-segment micro-batches on Japanese pages so recentJaContext updates rapidly down the page
    const batchLimit = jaPage ? 6 : 20;
    const batch = pendingQueue.splice(0, batchLimit);

    const segments = batch.map((item, i) => {
      const looksJa = jaPage || RE_KANA.test(item.text) || /[「」『』♡]/.test(item.text);
      return {
        id: String(i),
        text: item.text,
        prev_context: looksJa ? recentJaContext.slice(-3) : []
      };
    });

    chrome.runtime.sendMessage(
      {
        type: "RWKV_TRANSLATE_BATCH",
        targetLang: activePageTargetLang,
        domainHint: location.hostname,
        pageContext: { title: document.title || "", lang: getPageLang() },
        segments
      },
      (resp) => {
        if (!resp || !resp.ok || !resp.data || !resp.data.translations) {
          for (const item of batch) {
            item.spanHolder.textContent = `[翻译连接失败: ${(resp && resp.error) || "未启动网关"}]`;
            item.blockDiv.classList.remove("rwkv-trans-loading");
          }
          return;
        }
        const results = resp.data.translations;
        results.forEach((res, idx) => {
          const item = batch[idx];
          if (!item || !res) return;
          const stateBox = { value: res.translation || "" };
          const routeKey = res.route || "en";
          memoryCache.set(`${activePageTargetLang}::${item.text}`, { translation: stateBox.value, route: routeKey });
          item.blockDiv.classList.remove("rwkv-trans-loading");
          item.blockDiv.setAttribute("data-route", routeKey);
          renderTranslationIntoContainer(item.spanHolder, stateBox.value, item.nodeMap);
          attachFeedbackButton(item.blockDiv, item.text, stateBox, routeKey, item.spanHolder, item.nodeMap);
          registerTranslatedPair(item.el, item.blockDiv, item.text);

          if (routeKey === "ja" && stateBox.value) {
            recentJaContext.push({ src: item.text, tgt: stateBox.value });
            if (recentJaContext.length > 10) recentJaContext.shift();
          }
        });
        if (pendingQueue.length > 0) scheduleFlush();
      }
    );
  }

  function insertTranslationBlock(el, blockDiv) {
    // Never insert a sibling <div> directly inside <tr>, flex-row, or grid (shifts columns!)
    if (APPEND_INSIDE_TAGS.has(el.tagName)) {
      el.appendChild(blockDiv);
      return;
    }
    const parent = el.parentElement;
    if (parent) {
      const pDisp = window.getComputedStyle(parent).display || "";
      if (pDisp.includes("flex") || pDisp.includes("grid") || pDisp.includes("table") || pDisp.startsWith("inline")) {
        el.appendChild(blockDiv);
        return;
      }
    }
    el.insertAdjacentElement("afterend", blockDiv);
  }

  function enqueueElement(el) {
    if (!isEligibleBlock(el)) return;
    const { text, nodeMap } = extractWithPlaceholders(el);
    const stripped = text.replace(/<x\d+\/>/g, "").trim();
    if (stripped.length < 2 || RE_ONLY_NON_TEXT.test(stripped)) return;
    if (activePageTargetLang === "en") {
      if (isPureEnglishText(stripped)) return;
    } else {
      if (isAlreadySimplifiedChinese(stripped)) return;
    }

    el.setAttribute("data-rwkv-scanned", "1");

    const blockDiv = document.createElement("div");
    blockDiv.className = "rwkv-trans-block rwkv-trans-loading";
    blockDiv.setAttribute("data-rwkv-trans", "1");
    const spanHolder = document.createElement("span");
    spanHolder.textContent = "RWKV 并行翻译中...";
    blockDiv.appendChild(spanHolder);
    insertTranslationBlock(el, blockDiv);

    const cached = memoryCache.get(`${activePageTargetLang}::${text}`);
    if (cached) {
      const stateBox = { value: cached.translation };
      blockDiv.classList.remove("rwkv-trans-loading");
      blockDiv.setAttribute("data-route", cached.route);
      renderTranslationIntoContainer(spanHolder, stateBox.value, nodeMap);
      attachFeedbackButton(blockDiv, text, stateBox, cached.route, spanHolder, nodeMap);
      registerTranslatedPair(el, blockDiv, text);
      return;
    }

    pendingQueue.push({ el, text, nodeMap, blockDiv, spanHolder });
    scheduleFlush();
  }

  function applyPairDisplayMode(pair) {
    const canHideOrig = pair.blockDiv.parentElement !== pair.el;
    if (currentDisplayMode === "replace" && canHideOrig) {
      pair.el.classList.add("rwkv-orig-hidden");
      pair.blockDiv.title = `原文: ${pair.srcText}`;
    } else {
      pair.el.classList.remove("rwkv-orig-hidden");
      pair.blockDiv.removeAttribute("title");
    }
  }

  function registerTranslatedPair(el, blockDiv, srcText) {
    const pair = { el, blockDiv, srcText };
    translatedPairs.push(pair);
    applyPairDisplayMode(pair);
  }

  function setDisplayMode(mode) {
    currentDisplayMode = mode === "replace" ? "replace" : "bilingual";
    for (const pair of translatedPairs) {
      applyPairDisplayMode(pair);
    }
  }

  function startPageTranslation() {
    chrome.storage.local.get({ targetLang: "auto", displayMode: "bilingual" }, (cfg) => {
      currentDisplayMode = cfg.displayMode === "replace" ? "replace" : "bilingual";
      const pref = (cfg.targetLang || "auto").toLowerCase();
      if (pref === "en") activePageTargetLang = "en";
      else if (pref === "zh") activePageTargetLang = "zh";
      else activePageTargetLang = detectChinesePage() ? "en" : "zh";

      pageActive = true;
      showStatusToast(
        activePageTargetLang === "en" ? "RWKV 双语对照已开启 (中 → 英)" : "RWKV 双语对照已开启 (英/日 → 中)"
      );
      observer = new IntersectionObserver(
        (entries) => {
          for (const entry of entries) {
            if (entry.isIntersecting) {
              observer.unobserve(entry.target);
              enqueueElement(entry.target);
            }
          }
        },
        { rootMargin: "320px 0px" }
      );

      document.querySelectorAll(BLOCK_SELECTOR).forEach((el) => {
        if (isEligibleBlock(el)) observer.observe(el);
      });

      mutationObs = new MutationObserver((mutations) => {
        if (!pageActive) return;
        for (const m of mutations) {
          for (const node of m.addedNodes) {
            if (node.nodeType !== Node.ELEMENT_NODE) continue;
            if (node.getAttribute && node.getAttribute("data-rwkv-trans") === "1") continue;
            if (node.matches && node.matches(BLOCK_SELECTOR) && isEligibleBlock(node)) {
              observer.observe(node);
            }
            if (node.querySelectorAll) {
              node.querySelectorAll(BLOCK_SELECTOR).forEach((sub) => {
                if (isEligibleBlock(sub)) observer.observe(sub);
              });
            }
          }
        }
      });
      mutationObs.observe(document.body, { childList: true, subtree: true });
    });
  }

  function stopPageTranslation() {
    pageActive = false;
    pendingQueue = [];
    if (observer) {
      observer.disconnect();
      observer = null;
    }
    if (mutationObs) {
      mutationObs.disconnect();
      mutationObs = null;
    }
    document.querySelectorAll(".rwkv-trans-block[data-rwkv-trans='1']").forEach((n) => n.remove());
    document.querySelectorAll(".rwkv-orig-hidden").forEach((n) => n.classList.remove("rwkv-orig-hidden"));
    document.querySelectorAll("[data-rwkv-scanned='1']").forEach((n) => n.removeAttribute("data-rwkv-scanned"));
    translatedPairs.length = 0;
    showStatusToast("RWKV 双语翻译已关闭");
  }

  let toastEl = null;
  let toastTimer = null;
  function showStatusToast(text) {
    if (toastEl) toastEl.remove();
    if (toastTimer) clearTimeout(toastTimer);
    toastEl = document.createElement("div");
    toastEl.className = "rwkv-status-toast";
    toastEl.setAttribute("data-rwkv-trans", "1");
    toastEl.textContent = text;
    document.body.appendChild(toastEl);
    toastTimer = setTimeout(() => {
      if (toastEl) {
        toastEl.remove();
        toastEl = null;
      }
    }, 1800);
  }

  // Unified Alt + A shortcut & mouse selection floating quick button
  let tooltipEl = null;
  let quickBtnEl = null;
  let lastActionTs = 0;

  function removeQuickBtn() {
    if (quickBtnEl) {
      quickBtnEl.remove();
      quickBtnEl = null;
    }
  }

  function translateSelection(sel, txt, anchorRect) {
    removeQuickBtn();
    if (tooltipEl) tooltipEl.remove();
    const rect =
      anchorRect || (sel && sel.rangeCount > 0 ? sel.getRangeAt(0).getBoundingClientRect() : { bottom: 40, left: 40 });
    tooltipEl = document.createElement("div");
    tooltipEl.className = "rwkv-selection-tooltip";
    tooltipEl.setAttribute("data-rwkv-trans", "1");
    tooltipEl.style.top = `${Math.min(window.innerHeight - 120, Math.max(12, rect.bottom + 8))}px`;
    tooltipEl.style.left = `${Math.min(window.innerWidth - 450, Math.max(12, rect.left))}px`;
    tooltipEl.textContent = "RWKV 译中...";
    document.body.appendChild(tooltipEl);

    chrome.storage.local.get({ targetLang: "auto" }, (cfg) => {
      const pref = (cfg.targetLang || "auto").toLowerCase();
      const selTarget = pref === "auto" ? (!isJapanesePage() && isChineseText(txt) ? "en" : "zh") : pref;
      chrome.runtime.sendMessage(
        {
          type: "RWKV_TRANSLATE_BATCH",
          targetLang: selTarget,
          domainHint: location.hostname,
          pageContext: { title: document.title || "", lang: getPageLang() },
          segments: [{ id: "sel", text: txt, prev_context: isJapanesePage() ? recentJaContext.slice(-3) : [] }]
        },
        (resp) => {
          if (!tooltipEl) return;
          if (resp && resp.ok && resp.data && resp.data.translations && resp.data.translations[0]) {
            tooltipEl.textContent = resp.data.translations[0].translation;
          } else {
            tooltipEl.textContent = `错误: ${(resp && resp.error) || "连接失败"}`;
          }
        }
      );
    });
  }

  function togglePageTranslation() {
    if (pageActive) stopPageTranslation();
    else startPageTranslation();
  }

  function handleSmartAltA() {
    const now = Date.now();
    if (now - lastActionTs < 300) return;
    lastActionTs = now;
    const sel = window.getSelection();
    const txt = (sel ? sel.toString() : "").trim();
    if (txt) {
      translateSelection(sel, txt);
    } else {
      togglePageTranslation();
    }
  }

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      removeQuickBtn();
      if (tooltipEl) {
        tooltipEl.remove();
        tooltipEl = null;
      }
      return;
    }
    if (e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey && e.key.toLowerCase() === "a") {
      e.preventDefault();
      handleSmartAltA();
      return;
    }
    if (e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey && e.key.toLowerCase() === "t") {
      const sel = window.getSelection();
      const txt = (sel ? sel.toString() : "").trim();
      if (!txt) return;
      e.preventDefault();
      const now = Date.now();
      if (now - lastActionTs < 300) return;
      lastActionTs = now;
      translateSelection(sel, txt);
    }
  });

  document.addEventListener("mousedown", (e) => {
    if (quickBtnEl && !quickBtnEl.contains(e.target)) {
      removeQuickBtn();
    }
    if (tooltipEl && !tooltipEl.contains(e.target)) {
      tooltipEl.remove();
      tooltipEl = null;
    }
  });

  document.addEventListener("mouseup", (e) => {
    if (!selectionIconEnabled) return;
    if ((quickBtnEl && quickBtnEl.contains(e.target)) || (tooltipEl && tooltipEl.contains(e.target))) return;
    if (e.target && e.target.closest && e.target.closest("input, textarea, [contenteditable='true']")) return;
    setTimeout(() => {
      const sel = window.getSelection();
      const txt = (sel ? sel.toString() : "").trim();
      if (txt.length < 2 || txt.length > 1600 || RE_ONLY_NON_TEXT.test(txt)) return;
      removeQuickBtn();
      const rect = sel.rangeCount > 0 ? sel.getRangeAt(0).getBoundingClientRect() : null;
      quickBtnEl = document.createElement("button");
      quickBtnEl.className = "rwkv-sel-quick-btn";
      quickBtnEl.setAttribute("data-rwkv-trans", "1");
      quickBtnEl.textContent = "译";
      quickBtnEl.title = "RWKV 秒翻选中文本 (Alt+A)";
      const topPx = Math.min(window.innerHeight - 36, Math.max(8, (e.clientY || (rect && rect.bottom) || 40) + 8));
      const leftPx = Math.min(window.innerWidth - 36, Math.max(8, (e.clientX || (rect && rect.right) || 40) + 6));
      quickBtnEl.style.top = `${topPx}px`;
      quickBtnEl.style.left = `${leftPx}px`;
      const savedRect = rect
        ? { bottom: rect.bottom, left: rect.left }
        : { bottom: topPx, left: Math.max(12, leftPx - 60) };
      quickBtnEl.addEventListener("mousedown", (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        translateSelection(null, txt, savedRect);
      });
      document.body.appendChild(quickBtnEl);
    }, 20);
  });

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg.type === "RWKV_SMART_ALT_A") {
      handleSmartAltA();
      sendResponse({ active: pageActive });
    } else if (msg.type === "RWKV_TOGGLE_PAGE") {
      const now = Date.now();
      if (now - lastActionTs >= 300) {
        lastActionTs = now;
        togglePageTranslation();
      }
      sendResponse({ active: pageActive });
    } else if (msg.type === "RWKV_UPDATE_PREFS") {
      if (msg.displayMode) setDisplayMode(msg.displayMode);
      if (typeof msg.selectionIcon === "boolean") {
        selectionIconEnabled = msg.selectionIcon;
        if (!selectionIconEnabled) removeQuickBtn();
      }
      sendResponse({ ok: true });
    } else if (msg.type === "RWKV_GET_STATE") {
      sendResponse({ active: pageActive });
    }
  });

  // Initialize user preferences & per-domain auto-translate (including SPA URL navigation)
  function checkAutoTranslateForCurrentPage() {
    chrome.storage.local.get({ autoDomains: [], displayMode: "bilingual", selectionIcon: true }, (cfg) => {
      currentDisplayMode = cfg.displayMode === "replace" ? "replace" : "bilingual";
      selectionIconEnabled = cfg.selectionIcon !== false;
      const host = (location.hostname || "").toLowerCase();
      if (host && Array.isArray(cfg.autoDomains) && cfg.autoDomains.includes(host) && !pageActive) {
        startPageTranslation();
      }
    });
  }

  checkAutoTranslateForCurrentPage();

  let lastHref = location.href;
  setInterval(() => {
    if (location.href !== lastHref) {
      lastHref = location.href;
      recentJaContext.length = 0;
      if (pageActive) {
        stopPageTranslation();
        startPageTranslation();
      } else {
        checkAutoTranslateForCurrentPage();
      }
    }
  }, 1200);
})();
