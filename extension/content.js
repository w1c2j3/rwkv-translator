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
  let mobileFabMode = "auto";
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
      updateTouchFabUI();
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
    updateTouchFabUI();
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
    const maxTipW = Math.min(450, Math.max(200, window.innerWidth - 20));
    tooltipEl.style.top = `${Math.min(window.innerHeight - 120, Math.max(12, rect.bottom + 8))}px`;
    tooltipEl.style.left = `${Math.max(10, Math.min(window.innerWidth - maxTipW, Math.max(12, rect.left)))}px`;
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

  function isLikelyMangaReaderPage() {
    const host = (location.hostname || "").toLowerCase();
    const path = (location.pathname || "").toLowerCase();
    if (
      /arxiv\.org|openreview\.net|github\.com|gitlab\.com|wikipedia\.org|stackoverflow\.com|nature\.com|science\.org|ieee\.org|acm\.org|springer\.com/.test(
        host
      )
    ) {
      return false;
    }
    const knownComicSite =
      /18comic|jmcomic|jm-comic|wnacg|e-hentai|exhentai|nhentai|hitomi|mangadex|pixiv\.net|rawkuma|klmanga|mangaraw|komiic|copymanga|manhuagui|dm5|dlsite|booth\.pm/.test(
        host
      ) || /\/(photo|album|manga|comic|chapter|viewer|artworks)\b/.test(path);

    let comicCount = 0;
    document.querySelectorAll("img, canvas").forEach((el) => {
      if (comicCount < 5 && isEligibleComicElement(el)) comicCount += 1;
    });
    if (knownComicSite && (comicCount >= 1 || document.querySelectorAll("canvas, img.lazy_img, img[data-original], img[data-src]").length >= 2)) {
      return true;
    }
    if (comicCount >= 2) {
      let longProse = 0;
      document.querySelectorAll("p").forEach((p) => {
        if (longProse < 8 && ((p.textContent || "").trim().length >= 80)) longProse += 1;
      });
      if (longProse < 6) return true;
    }
    return false;
  }

  function togglePageTranslation() {
    if (pageActive || mangaPageActive) {
      if (pageActive) stopPageTranslation();
      if (mangaPageActive) stopMangaPageTranslation();
    } else if (isLikelyMangaReaderPage()) {
      // On comic/doujinshi viewer pages (e.g. wnacg, 18comic), Alt+A translates the manga images directly
      // without translating the site's surrounding Chinese navigation chrome into English!
      startMangaPageTranslation();
    } else {
      startPageTranslation();
    }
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
    if (e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey && e.key.toLowerCase() === "m") {
      e.preventDefault();
      toggleMangaPageTranslation();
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

  // ============================================================================
  // v1.1 In-Browser Manga / Comic Image & <canvas> Speech-Bubble Overlay Engine
  // ============================================================================
  let mangaPageActive = false;
  let mangaHoverEnabled = true;
  let mangaObserver = null;
  let mangaMutationObs = null;
  let activeMangaJobs = 0;
  const MAX_CONCURRENT_MANGA = 2;
  const mangaQueue = [];
  const mangaStates = new WeakMap(); // el -> { status, layerEl, resizeObs, rawPeek }
  const translatedMangaSet = new Set();
  const mangaLayersSet = new Set();

  // Compact RFC1321 MD5 for JMComic (>=220980) horizontal slice count calculation when <canvas> is CORS-tainted
  function md5Hex(str) {
    function cmn(q, a, b, x, s, t) {
      a = (((a + q) | 0) + ((x + t) | 0)) | 0;
      return (((a << s) | (a >>> (32 - s))) + b) | 0;
    }
    function ff(a, b, c, d, x, s, t) { return cmn((b & c) | (~b & d), a, b, x, s, t); }
    function gg(a, b, c, d, x, s, t) { return cmn((b & d) | (c & ~d), a, b, x, s, t); }
    function hh(a, b, c, d, x, s, t) { return cmn(b ^ c ^ d, a, b, x, s, t); }
    function ii(a, b, c, d, x, s, t) { return cmn(c ^ (b | ~d), a, b, x, s, t); }
    const utf8 = unescape(encodeURIComponent(str));
    const n = utf8.length;
    const words = new Int32Array((((n + 8) >> 6) + 1) << 4);
    for (let i = 0; i < n; i++) words[i >> 2] |= utf8.charCodeAt(i) << ((i & 3) << 3);
    words[n >> 2] |= 0x80 << ((n & 3) << 3);
    words[words.length - 2] = n << 3;
    let a = 1732584193, b = -271733879, c = -1732584194, d = 271733878;
    for (let i = 0; i < words.length; i += 16) {
      const oa = a, ob = b, oc = c, od = d;
      a = ff(a, b, c, d, words[i + 0], 7, -680876936); d = ff(d, a, b, c, words[i + 1], 12, -389564586);
      c = ff(c, d, a, b, words[i + 2], 17, 606105819); b = ff(b, c, d, a, words[i + 3], 22, -1044525330);
      a = ff(a, b, c, d, words[i + 4], 7, -176418897); d = ff(d, a, b, c, words[i + 5], 12, 1200080426);
      c = ff(c, d, a, b, words[i + 6], 17, -1473231341); b = ff(b, c, d, a, words[i + 7], 22, -45705983);
      a = ff(a, b, c, d, words[i + 8], 7, 1770035416); d = ff(d, a, b, c, words[i + 9], 12, -1958414417);
      c = ff(c, d, a, b, words[i + 10], 17, -42063); b = ff(b, c, d, a, words[i + 11], 22, -1990404162);
      a = ff(a, b, c, d, words[i + 12], 7, 1804603682); d = ff(d, a, b, c, words[i + 13], 12, -40341101);
      c = ff(c, d, a, b, words[i + 14], 17, -1502002290); b = ff(b, c, d, a, words[i + 15], 22, 1236535329);
      a = gg(a, b, c, d, words[i + 1], 5, -165796510); d = gg(d, a, b, c, words[i + 6], 9, -1069501632);
      c = gg(c, d, a, b, words[i + 11], 14, 643717713); b = gg(b, c, d, a, words[i + 0], 20, -373897302);
      a = gg(a, b, c, d, words[i + 5], 5, -701558691); d = gg(d, a, b, c, words[i + 10], 9, 38016083);
      c = gg(c, d, a, b, words[i + 15], 14, -660478335); b = gg(b, c, d, a, words[i + 4], 20, -405537848);
      a = gg(a, b, c, d, words[i + 9], 5, 568446438); d = gg(d, a, b, c, words[i + 14], 9, -1019803690);
      c = gg(c, d, a, b, words[i + 3], 14, -187363961); b = gg(b, c, d, a, words[i + 8], 20, 1163531501);
      a = gg(a, b, c, d, words[i + 13], 5, -1444681467); d = gg(d, a, b, c, words[i + 2], 9, -51403784);
      c = gg(c, d, a, b, words[i + 7], 14, 1735328473); b = gg(b, c, d, a, words[i + 12], 20, -1926607734);
      a = hh(a, b, c, d, words[i + 5], 4, -378558); d = hh(d, a, b, c, words[i + 8], 11, -2022574463);
      c = hh(c, d, a, b, words[i + 11], 16, 1839030562); b = hh(b, c, d, a, words[i + 14], 23, -35309556);
      a = hh(a, b, c, d, words[i + 1], 4, -1530992060); d = hh(d, a, b, c, words[i + 4], 11, 1272893353);
      c = hh(c, d, a, b, words[i + 7], 16, -155497632); b = hh(b, c, d, a, words[i + 10], 23, -1094730640);
      a = hh(a, b, c, d, words[i + 13], 4, 681279174); d = hh(d, a, b, c, words[i + 0], 11, -358537222);
      c = hh(c, d, a, b, words[i + 3], 16, -722521979); b = hh(b, c, d, a, words[i + 6], 23, 76029189);
      a = hh(a, b, c, d, words[i + 9], 4, -640364487); d = hh(d, a, b, c, words[i + 12], 11, -421815835);
      c = hh(c, d, a, b, words[i + 15], 16, 530742520); b = hh(b, c, d, a, words[i + 2], 23, -995338651);
      a = ii(a, b, c, d, words[i + 0], 6, -198630844); d = ii(d, a, b, c, words[i + 7], 10, 1126891415);
      c = ii(c, d, a, b, words[i + 14], 15, -1416354905); b = ii(b, c, d, a, words[i + 5], 21, -57434055);
      a = ii(a, b, c, d, words[i + 12], 6, 1700485571); d = ii(d, a, b, c, words[i + 3], 10, -1894986606);
      c = ii(c, d, a, b, words[i + 10], 15, -1051523); b = ii(b, c, d, a, words[i + 1], 21, -2054922799);
      a = ii(a, b, c, d, words[i + 8], 6, 1873313359); d = ii(d, a, b, c, words[i + 15], 10, -30611744);
      c = ii(c, d, a, b, words[i + 6], 15, -1560198380); b = ii(b, c, d, a, words[i + 13], 21, 1309151649);
      a = ii(a, b, c, d, words[i + 4], 6, -145523070); d = ii(d, a, b, c, words[i + 11], 10, -1120210379);
      c = ii(c, d, a, b, words[i + 2], 15, 718787259); b = ii(b, c, d, a, words[i + 9], 21, -343485551);
      a = (a + oa) | 0; b = (b + ob) | 0; c = (c + oc) | 0; d = (d + od) | 0;
    }
    const hex = "0123456789abcdef";
    let out = "";
    for (const v of [a, b, c, d]) {
      for (let j = 0; j < 4; j++) {
        const byte = (v >>> (j * 8)) & 0xff;
        out += hex[byte >>> 4] + hex[byte & 0x0f];
      }
    }
    return out;
  }

  function getJmSliceCount(imgUrl) {
    if (!imgUrl) return 0;
    const m = imgUrl.match(/\/media\/photos\/(\d+)\/([^/?#.]+)\.(webp|jpg|jpeg|png)/i);
    if (!m) return 0;
    const aid = parseInt(m[1], 10);
    const pageStr = m[2];
    if (!aid || aid < 220980) return 0;
    if (aid <= 268850) return 10;
    const h = md5Hex(String(aid) + pageStr);
    const code = h.charCodeAt(31);
    return aid <= 421925 ? (code % 10) * 2 + 2 : (code % 8) * 2 + 2;
  }

  function drawScaledToJpegDataUrl(sourceDrawable, srcW, srcH, maxSide = 2800) {
    let dstW = srcW;
    let dstH = srcH;
    // Keep 100% native pixel dimensions for all normal & 2K manga pages (only cap ultra-huge >2800px 4K+ scans)
    if (srcH <= srcW * 2.4 && Math.max(srcW, srcH) > maxSide) {
      const ratio = maxSide / Math.max(srcW, srcH);
      dstW = Math.round(srcW * ratio);
      dstH = Math.round(srcH * ratio);
    } else if (srcH > srcW * 2.4 && srcW > 2200) {
      const ratio = 2200 / srcW;
      dstW = 2200;
      dstH = Math.round(srcH * ratio);
    }
    const c = document.createElement("canvas");
    c.width = Math.max(1, dstW);
    c.height = Math.max(1, dstH);
    const ctx = c.getContext("2d");
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, c.width, c.height);
    ctx.drawImage(sourceDrawable, 0, 0, c.width, c.height);
    try {
      const webpUrl = c.toDataURL("image/webp", 0.88);
      if (webpUrl && webpUrl.startsWith("data:image/webp")) return webpUrl;
    } catch (_e) {}
    return c.toDataURL("image/jpeg", 0.90);
  }

  function loadImageFromDataUrl(dataUrl) {
    return new Promise((resolve, reject) => {
      const im = new Image();
      im.onload = () => resolve(im);
      im.onerror = () => reject(new Error("Failed to decode fetched image"));
      im.src = dataUrl;
    });
  }

  function findBestImgUrl(el) {
    if (!el) return "";
    if (el.tagName === "IMG") {
      return (
        el.dataset.original ||
        el.dataset.src ||
        el.dataset.lazySrc ||
        el.currentSrc ||
        el.src ||
        ""
      );
    }
    if (el.parentElement) {
      const sibImg = el.parentElement.querySelector("img");
      if (sibImg) return findBestImgUrl(sibImg);
    }
    return "";
  }

  async function captureComicElementBase64(el) {
    // 1. Direct <canvas> export (fast path for JMComic unscrambled canvas when CORS-clean)
    if (el.tagName === "CANVAS") {
      if (el.width >= 160 && el.height >= 160) {
        try {
          return drawScaledToJpegDataUrl(el, el.width, el.height);
        } catch (_taintedErr) {
          // Fall through to background CORS-free fetch + unscrambler!
        }
      }
    }

    // 2. Direct <img> export when already loaded & CORS-clean
    if (el.tagName === "IMG") {
      if (!el.complete && el.decode) {
        try { await el.decode(); } catch (_e) {}
      }
      if (el.naturalWidth >= 160 && el.naturalHeight >= 160) {
        try {
          return drawScaledToJpegDataUrl(el, el.naturalWidth, el.naturalHeight);
        } catch (_taintedErr) {
          // Cross-origin <img> -> fetch via background Service Worker
        }
      }
    }

    // 3. Cross-origin / anti-hotlink fetch via background Service Worker + JMComic MD5 slice unscrambler
    const imgUrl = findBestImgUrl(el);
    if (!imgUrl || imgUrl.startsWith("data:")) {
      if (imgUrl && imgUrl.startsWith("data:")) return imgUrl;
      throw new Error("无法获取漫画图片地址");
    }

    const bgResp = await new Promise((resolve) => {
      chrome.runtime.sendMessage(
        { type: "RWKV_FETCH_IMAGE_BASE64", url: imgUrl, referrer: location.href },
        (r) => resolve(r)
      );
    });
    if (!bgResp || !bgResp.ok || !bgResp.dataUrl) {
      throw new Error((bgResp && bgResp.error) || "跨域图片拉取失败");
    }

    const rawImg = await loadImageFromDataUrl(bgResp.dataUrl);
    const w = rawImg.naturalWidth;
    const h = rawImg.naturalHeight;
    const slices = el.tagName === "CANVAS" || imgUrl.includes("/media/photos/") ? getJmSliceCount(imgUrl) : 0;
    if (slices > 1) {
      const unCanvas = document.createElement("canvas");
      unCanvas.width = w;
      unCanvas.height = h;
      const uCtx = unCanvas.getContext("2d");
      const rem = h % slices;
      for (let i = 0; i < slices; i++) {
        let sliceH = Math.floor(h / slices);
        const sy = h - sliceH * (i + 1) - rem;
        let dy = sliceH * i;
        if (i === 0) sliceH += rem;
        else dy += rem;
        uCtx.drawImage(rawImg, 0, sy, w, sliceH, 0, dy, w, sliceH);
      }
      return drawScaledToJpegDataUrl(unCanvas, w, h);
    }
    return drawScaledToJpegDataUrl(rawImg, w, h);
  }

  function resolveComicTarget(el) {
    if (!el || el.nodeType !== Node.ELEMENT_NODE) return null;
    const isNarrow = (window.innerWidth || 1024) < 640;
    const minW = isNarrow ? 190 : 260;
    const minH = isNarrow ? 210 : 320;
    if (el.tagName === "IMG" && el.parentElement) {
      // If JMComic rendered a visible sibling <canvas> for this hidden/0x0 <img>, target the visible <canvas>!
      const sibCanvas = el.parentElement.querySelector("canvas");
      if (sibCanvas && sibCanvas.offsetWidth >= minW && sibCanvas.offsetHeight >= minH) {
        return sibCanvas;
      }
    }
    if (el.tagName !== "IMG" && el.tagName !== "CANVAS") return null;
    return el;
  }

  function isEligibleComicElement(rawEl) {
    const el = resolveComicTarget(rawEl);
    if (!el) return false;
    if (el.closest("nav, header, footer, [data-rwkv-trans='1']")) return false;
    const rect = el.getBoundingClientRect();
    const w = rect.width || el.offsetWidth || 0;
    const h = rect.height || el.offsetHeight || 0;
    const isNarrow = (window.innerWidth || 1024) < 640;
    const minW = isNarrow ? 190 : 260;
    const minH = isNarrow ? 220 : 330;
    const minArea = isNarrow ? 50000 : 110000;
    if (w < minW || h < minH) return false;
    if (w * h < minArea) return false;
    return true;
  }

  function syncMangaLayerGeometry(el, layerEl) {
    if (!el || !layerEl || !el.parentElement) return;
    layerEl.style.left = `${el.offsetLeft}px`;
    layerEl.style.top = `${el.offsetTop}px`;
    layerEl.style.width = `${el.offsetWidth}px`;
    layerEl.style.height = `${el.offsetHeight}px`;
  }

  function renderMangaBubblesOverlay(el, bubbles) {
    const parent = el.parentElement;
    if (!parent) return null;
    const pStyle = window.getComputedStyle(parent);
    if (pStyle.position === "static") {
      parent.style.position = "relative";
    }

    const oldState = mangaStates.get(el);
    if (oldState && oldState.layerEl) {
      oldState.layerEl.remove();
      mangaLayersSet.delete(oldState.layerEl);
    }
    if (oldState && oldState.resizeObs) {
      oldState.resizeObs.disconnect();
    }

    const layer = document.createElement("div");
    layer.className = "rwkv-manga-layer";
    layer.setAttribute("data-rwkv-trans", "1");
    syncMangaLayerGeometry(el, layer);

    const dispW = Math.max(280, el.offsetWidth || 600);
    const dispH = Math.max(360, el.offsetHeight || 850);

    for (const b of bubbles) {
      const text = (b.translation || "").trim();
      if (!text) continue;
      const [x1p, y1p, x2p, y2p] = b.box_pct;
      const wp = Math.max(3.0, x2p - x1p);
      const hp = Math.max(3.0, y2p - y1p);
      const boxPxW = (wp / 100.0) * dispW;
      const boxPxH = (hp / 100.0) * dispH;

      const bDiv = document.createElement("div");
      const useVertical = Boolean(b.vertical) && boxPxH / Math.max(1, boxPxW) >= 1.75 && boxPxW < 84;
      bDiv.className = useVertical ? "rwkv-manga-bubble rwkv-manga-vertical" : "rwkv-manga-bubble";
      bDiv.style.left = `${Math.max(0, x1p - 0.35)}%`;
      bDiv.style.top = `${Math.max(0, y1p - 0.35)}%`;
      bDiv.style.width = `${Math.min(100 - x1p, wp + 0.7)}%`;
      bDiv.style.height = `${Math.min(100 - y1p, hp + 0.7)}%`;

      const charCount = Math.max(1, text.length);
      const estFont = Math.sqrt((boxPxW * boxPxH) / charCount) * 0.74;
      const fontPx = Math.max(11, Math.min(20, Math.round(estFont)));
      bDiv.style.fontSize = `${fontPx}px`;
      bDiv.title = `原文: ${b.src_text} (悬停透视原图)`;
      bDiv.textContent = text;
      layer.appendChild(bDiv);
    }

    parent.appendChild(layer);
    mangaLayersSet.add(layer);

    const ro = new ResizeObserver(() => syncMangaLayerGeometry(el, layer));
    ro.observe(el);
    return { layerEl: layer, resizeObs: ro };
  }

  function dataUrlToBlobUrl(dataUrl) {
    const comma = dataUrl.indexOf(",");
    const meta = dataUrl.slice(0, comma);
    const b64 = dataUrl.slice(comma + 1);
    const mimeMatch = meta.match(/data:([^;]+)/);
    const mime = mimeMatch ? mimeMatch[1] : "image/jpeg";
    const bin = atob(b64);
    const arr = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
    return URL.createObjectURL(new Blob([arr], { type: mime }));
  }

  function drawDataUrlOntoCanvas(canvasEl, srcUrl) {
    return new Promise((resolve, reject) => {
      const im = new Image();
      im.onload = () => {
        try {
          const ctx = canvasEl.getContext("2d");
          ctx.clearRect(0, 0, canvasEl.width, canvasEl.height);
          ctx.drawImage(im, 0, 0, canvasEl.width, canvasEl.height);
          resolve();
        } catch (e) {
          reject(e);
        }
      };
      im.onerror = () => reject(new Error("Canvas image decode failed"));
      im.src = srcUrl;
    });
  }

  async function applyBakedComicReplacement(el, origCapturedDataUrl, translatedDataUrl) {
    if (el.tagName === "IMG") {
      const rect = el.getBoundingClientRect();
      const renderedW = Math.round(rect.width || el.offsetWidth || 0);
      const origInlineWidth = el.style.width || "";
      const origInlineHeight = el.style.height || "";
      const origSrc = el.getAttribute("src") || el.src || "";
      const origSrcset = el.getAttribute("srcset") || "";
      const blobUrl = dataUrlToBlobUrl(translatedDataUrl);
      el.dataset.rwkvMangaSwapping = "1";
      el.dataset.rwkvMangaBaked = "1";
      // Lock exact rendered CSS pixel width so replacing <img src> NEVER shrinks or shifts layout on the page!
      if (renderedW >= 120) {
        el.style.width = `${renderedW}px`;
        if (!origInlineHeight) el.style.height = "auto";
      }
      if (origSrcset) el.removeAttribute("srcset");
      el.src = blobUrl;
      setTimeout(() => { delete el.dataset.rwkvMangaSwapping; }, 80);
      return {
        mode: "baked_img",
        origSrc,
        origSrcset,
        origInlineWidth,
        origInlineHeight,
        translatedBlobUrl: blobUrl
      };
    }
    if (el.tagName === "CANVAS") {
      const blobUrl = dataUrlToBlobUrl(translatedDataUrl);
      el.dataset.rwkvMangaBaked = "1";
      await drawDataUrlOntoCanvas(el, blobUrl);
      return {
        mode: "baked_canvas",
        origCanvasDataUrl: origCapturedDataUrl,
        translatedBlobUrl: blobUrl
      };
    }
    return null;
  }

  async function setComicRawPeekState(el, st, showRaw) {
    if (!st) return;
    if (st.mode === "baked_img" && el.tagName === "IMG") {
      el.dataset.rwkvMangaSwapping = "1";
      if (showRaw) {
        if (st.origSrcset) el.setAttribute("srcset", st.origSrcset);
        el.src = st.origSrc;
      } else {
        if (st.origSrcset) el.removeAttribute("srcset");
        el.src = st.translatedBlobUrl;
      }
      setTimeout(() => { delete el.dataset.rwkvMangaSwapping; }, 80);
    } else if (st.mode === "baked_canvas" && el.tagName === "CANVAS") {
      const targetUrl = showRaw ? st.origCanvasDataUrl : st.translatedBlobUrl;
      if (targetUrl) await drawDataUrlOntoCanvas(el, targetUrl);
    } else if (st.layerEl) {
      st.layerEl.classList.toggle("rwkv-manga-raw-peek", showRaw);
    }
  }

  function cleanupSingleMangaState(el) {
    const st = mangaStates.get(el);
    if (!st) return;
    if (st.mode === "baked_img" && el.tagName === "IMG") {
      el.dataset.rwkvMangaSwapping = "1";
      delete el.dataset.rwkvMangaBaked;
      if (st.origSrcset) el.setAttribute("srcset", st.origSrcset);
      if (st.origSrc) el.src = st.origSrc;
      el.style.width = st.origInlineWidth || "";
      el.style.height = st.origInlineHeight || "";
      setTimeout(() => { delete el.dataset.rwkvMangaSwapping; }, 80);
    } else if (st.mode === "baked_canvas" && el.tagName === "CANVAS" && st.origCanvasDataUrl) {
      delete el.dataset.rwkvMangaBaked;
      drawDataUrlOntoCanvas(el, st.origCanvasDataUrl).catch(() => {});
    }
    if (st.translatedBlobUrl) {
      try { URL.revokeObjectURL(st.translatedBlobUrl); } catch (_e) {}
    }
    if (st.resizeObs) st.resizeObs.disconnect();
    if (st.layerEl) {
      st.layerEl.remove();
      mangaLayersSet.delete(st.layerEl);
    }
    translatedMangaSet.delete(el);
    mangaStates.delete(el);
  }

  async function processSingleMangaElement(rawEl, showToastOnDone = false) {
    const el = resolveComicTarget(rawEl);
    if (!el) return;
    const existing = mangaStates.get(el);
    if (existing && (existing.status === "loading" || existing.status === "done")) {
      if (existing.status === "done" && showToastOnDone) {
        existing.rawPeek = !existing.rawPeek;
        await setComicRawPeekState(el, existing, existing.rawPeek);
        updateHoverPillLabel(el);
      }
      return;
    }

    const notifyThisJob = showToastOnDone || !firstMangaJobNotified;
    if (!firstMangaJobNotified) firstMangaJobNotified = true;
    mangaStates.set(el, { status: "loading", layerEl: null, resizeObs: null, rawPeek: false });
    updateHoverPillLabel(el);
    if (notifyThisJob) showStatusToast("RWKV 漫译：正在识别气泡并原位镶字...");

    try {
      const b64 = await captureComicElementBase64(el);
      const resp = await new Promise((resolve) => {
        chrome.runtime.sendMessage(
          {
            type: "RWKV_TRANSLATE_MANGA_IMAGE",
            imageBase64: b64,
            domainHint: location.hostname,
            prevContext: recentJaContext.slice(-2)
          },
          (r) => resolve(r)
        );
      });
      if (!resp || !resp.ok || !resp.data) {
        throw new Error((resp && resp.error) || "网关请求失败");
      }
      const bubbles = resp.data.bubbles || [];
      for (const b of bubbles) {
        if (b.route === "ja" && b.src_text && b.translation) {
          recentJaContext.push({ src: b.src_text, tgt: b.translation });
          if (recentJaContext.length > 10) recentJaContext.shift();
        }
      }

      let stateObj = {
        status: "done",
        bubblesCount: bubbles.length,
        layerEl: null,
        resizeObs: null,
        rawPeek: false
      };

      if (bubbles.length > 0 && resp.data.translated_image_data_url) {
        const baked = await applyBakedComicReplacement(el, b64, resp.data.translated_image_data_url);
        if (baked) {
          Object.assign(stateObj, baked);
        } else {
          const rendered = renderMangaBubblesOverlay(el, bubbles);
          stateObj.layerEl = rendered.layerEl;
          stateObj.resizeObs = rendered.resizeObs;
        }
      } else if (bubbles.length > 0) {
        const rendered = renderMangaBubblesOverlay(el, bubbles);
        stateObj.layerEl = rendered.layerEl;
        stateObj.resizeObs = rendered.resizeObs;
      }

      mangaStates.set(el, stateObj);
      if (bubbles.length > 0) translatedMangaSet.add(el);
      updateHoverPillLabel(el);
      updateTouchFabUI();
      if (notifyThisJob) {
        showStatusToast(
          bubbles.length > 0
            ? `RWKV 镶字替换完成：${bubbles.length} 个气泡 (${Math.round(resp.data.elapsed_ms || 0)}ms)`
            : "当前页未检测到对白气泡"
        );
      }
    } catch (err) {
      mangaStates.delete(el);
      updateHoverPillLabel(el);
      showStatusToast(`漫译失败: ${err.message || err}`);
    }
  }

  function pumpMangaQueue() {
    while (activeMangaJobs < MAX_CONCURRENT_MANGA && mangaQueue.length > 0) {
      const nextEl = mangaQueue.shift();
      const st = mangaStates.get(nextEl);
      if (st && (st.status === "loading" || st.status === "done")) continue;
      activeMangaJobs += 1;
      processSingleMangaElement(nextEl, false).finally(() => {
        activeMangaJobs -= 1;
        pumpMangaQueue();
      });
    }
  }

  function enqueueMangaElement(rawEl) {
    const el = resolveComicTarget(rawEl);
    if (!el || !isEligibleComicElement(el)) return;
    if (el.dataset && el.dataset.rwkvMangaBaked === "1") return;
    const st = mangaStates.get(el);
    if (st && (st.status === "loading" || st.status === "done")) return;
    if (!mangaQueue.includes(el)) {
      mangaQueue.push(el);
      pumpMangaQueue();
    }
  }

  let mangaSweepTimer = null;
  let firstMangaJobNotified = false;

  function scanEligibleComicsForObserver() {
    if (!mangaPageActive || !mangaObserver) return 0;
    let count = 0;
    document.querySelectorAll("img, canvas").forEach((raw) => {
      const target = resolveComicTarget(raw);
      if (!target || mangaStates.has(target)) return;
      if (target.dataset && target.dataset.rwkvMangaBaked === "1") return;
      if (isEligibleComicElement(target)) {
        mangaObserver.observe(target);
        count += 1;
      }
    });
    return count;
  }

  function startMangaPageTranslation() {
    if (mangaPageActive) return;
    mangaPageActive = true;
    firstMangaJobNotified = false;
    updateTouchFabUI();

    mangaObserver = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) {
            mangaObserver.unobserve(entry.target);
            enqueueMangaElement(entry.target);
          }
        }
      },
      { rootMargin: "1500px 0px" }
    );

    const initialFound = scanEligibleComicsForObserver();
    showStatusToast(
      initialFound > 0
        ? `RWKV 生肉漫画自动镶字已开启 (已发现 ${initialFound} 页，滚动自动预加载)`
        : "RWKV 生肉漫画自动镶字已开启 (等待漫画图片加载...)"
    );

    // Periodic sweep catches JMComic async img.onload -> <canvas> resize & lazy-loaded strips without Mutation events
    if (mangaSweepTimer) clearInterval(mangaSweepTimer);
    mangaSweepTimer = setInterval(() => {
      if (!mangaPageActive) return;
      scanEligibleComicsForObserver();
    }, 1000);

    mangaMutationObs = new MutationObserver((mutations) => {
      if (!mangaPageActive) return;
      for (const m of mutations) {
        for (const node of m.addedNodes) {
          if (node.nodeType !== Node.ELEMENT_NODE) continue;
          if (node.getAttribute && node.getAttribute("data-rwkv-trans") === "1") continue;
          if ((node.tagName === "IMG" || node.tagName === "CANVAS") && isEligibleComicElement(node)) {
            mangaObserver.observe(resolveComicTarget(node));
          } else if (node.querySelectorAll) {
            node.querySelectorAll("img, canvas").forEach((sub) => {
              if (isEligibleComicElement(sub)) mangaObserver.observe(resolveComicTarget(sub));
            });
          }
        }
      }
    });
    mangaMutationObs.observe(document.body, { childList: true, subtree: true });
  }

  function stopMangaPageTranslation() {
    mangaPageActive = false;
    mangaQueue.length = 0;
    if (mangaSweepTimer) {
      clearInterval(mangaSweepTimer);
      mangaSweepTimer = null;
    }
    if (mangaObserver) {
      mangaObserver.disconnect();
      mangaObserver = null;
    }
    if (mangaMutationObs) {
      mangaMutationObs.disconnect();
      mangaMutationObs = null;
    }
    for (const layer of mangaLayersSet) {
      layer.remove();
    }
    mangaLayersSet.clear();
    document.querySelectorAll("img, canvas").forEach((el) => cleanupSingleMangaState(el));
    translatedMangaSet.clear();
    if (hoveredComicEl) updateHoverPillLabel(hoveredComicEl);
    updateTouchFabUI();
    showStatusToast("RWKV 生肉漫画自动镶字已关闭（已恢复原图）");
  }

  // Catch lazy-loaded comic <img> strips AND delayed JMComic <canvas> unscrambling draws after img.onload
  document.addEventListener(
    "load",
    (e) => {
      if (!mangaPageActive || !mangaObserver) return;
      const t = e.target;
      if (!t || (t.tagName !== "IMG" && t.tagName !== "CANVAS")) return;
      if (t.dataset && t.dataset.rwkvMangaSwapping === "1") return;
      const checkLater = () => {
        if (!mangaPageActive || !mangaObserver) return;
        const resolved = resolveComicTarget(t);
        if (resolved && !mangaStates.has(resolved) && isEligibleComicElement(resolved)) {
          mangaObserver.observe(resolved);
        }
      };
      checkLater();
      setTimeout(checkLater, 90);
      setTimeout(checkLater, 420);
    },
    true
  );

  function toggleMangaPageTranslation() {
    if (mangaPageActive) stopMangaPageTranslation();
    else startMangaPageTranslation();
  }

  // Shared floating hover pill ("漫译") anchored to large comic images / canvases without mutating host DOM
  let hoverPillEl = null;
  let hoveredComicEl = null;

  function updateHoverPillLabel(el) {
    if (!hoverPillEl || hoveredComicEl !== el) return;
    const st = mangaStates.get(el);
    if (!st) {
      hoverPillEl.textContent = "漫译";
    } else if (st.status === "loading") {
      hoverPillEl.textContent = "嵌字中...";
    } else if (st.status === "done") {
      hoverPillEl.textContent = st.rawPeek ? "显示嵌字" : `看原图 (${st.bubblesCount || 0})`;
    }
  }

  function ensureHoverPill() {
    if (hoverPillEl) return hoverPillEl;
    hoverPillEl = document.createElement("button");
    hoverPillEl.className = "rwkv-manga-hover-pill";
    hoverPillEl.setAttribute("data-rwkv-trans", "1");
    hoverPillEl.style.display = "none";
    hoverPillEl.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (hoveredComicEl) {
        processSingleMangaElement(hoveredComicEl, true);
      }
    });
    document.body.appendChild(hoverPillEl);
    return hoverPillEl;
  }

  document.addEventListener("mousemove", (e) => {
    if (!mangaHoverEnabled) {
      if (hoverPillEl) hoverPillEl.style.display = "none";
      return;
    }
    if (hoverPillEl && hoverPillEl.contains(e.target)) return;
    let cand = e.target;
    if (cand && cand.classList && cand.classList.contains("rwkv-manga-bubble")) {
      return;
    }
    let comicEl = resolveComicTarget(cand);
    // Some comic viewers place a transparent click-next overlay <div> on top of <img>/<canvas>
    if (!comicEl && document.elementsFromPoint) {
      for (const under of document.elementsFromPoint(e.clientX, e.clientY)) {
        if (under.tagName === "IMG" || under.tagName === "CANVAS") {
          comicEl = resolveComicTarget(under);
          if (comicEl && isEligibleComicElement(comicEl)) break;
        }
      }
    }
    if (comicEl && isEligibleComicElement(comicEl)) {
      const rect = comicEl.getBoundingClientRect();
      if (rect.bottom > 40 && rect.top < window.innerHeight - 40) {
        hoveredComicEl = comicEl;
        const pill = ensureHoverPill();
        updateHoverPillLabel(comicEl);
        pill.style.top = `${Math.max(10, rect.top + 10)}px`;
        pill.style.left = `${Math.min(window.innerWidth - 95, Math.max(10, rect.right - 86))}px`;
        pill.style.display = "block";
        return;
      }
    }
    if (hoverPillEl) hoverPillEl.style.display = "none";
    hoveredComicEl = null;
  }, { passive: true });

  document.addEventListener("mousedown", (e) => {
    if (quickBtnEl && !quickBtnEl.contains(e.target)) {
      removeQuickBtn();
    }
    if (tooltipEl && !tooltipEl.contains(e.target)) {
      tooltipEl.remove();
      tooltipEl = null;
    }
  });

  function showSelectionQuickButton(clientX, clientY, delayMs = 20) {
    if (!selectionIconEnabled) return;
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
      const anchorY = clientY || (rect && rect.bottom) || 40;
      const anchorX = clientX || (rect && rect.right) || 40;
      const topPx = Math.min(window.innerHeight - 40, Math.max(8, anchorY + 10));
      const leftPx = Math.min(window.innerWidth - 40, Math.max(8, anchorX + 6));
      quickBtnEl.style.top = `${topPx}px`;
      quickBtnEl.style.left = `${leftPx}px`;
      const savedRect = rect
        ? { bottom: rect.bottom, left: rect.left }
        : { bottom: topPx, left: Math.max(12, leftPx - 60) };
      const triggerSel = (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        translateSelection(null, txt, savedRect);
      };
      quickBtnEl.addEventListener("mousedown", triggerSel);
      quickBtnEl.addEventListener("touchstart", triggerSel, { passive: false });
      document.body.appendChild(quickBtnEl);
    }, delayMs);
  }

  document.addEventListener("mouseup", (e) => {
    if (!selectionIconEnabled) return;
    if ((quickBtnEl && quickBtnEl.contains(e.target)) || (tooltipEl && tooltipEl.contains(e.target))) return;
    if (e.target && e.target.closest && e.target.closest("input, textarea, [contenteditable='true'], [data-rwkv-trans='1']")) return;
    showSelectionQuickButton(e.clientX, e.clientY, 20);
  });

  document.addEventListener("touchend", (e) => {
    if (!selectionIconEnabled) return;
    if ((quickBtnEl && quickBtnEl.contains(e.target)) || (tooltipEl && tooltipEl.contains(e.target))) return;
    if (e.target && e.target.closest && e.target.closest("input, textarea, [contenteditable='true'], [data-rwkv-trans='1']")) return;
    const t = e.changedTouches && e.changedTouches[0];
    showSelectionQuickButton(t ? t.clientX : 0, t ? t.clientY : 0, 180);
  }, { passive: true });

  // ============================================================================
  // v1.2 Android / Touch Draggable Edge Floating Ball (触屏悬浮球)
  // ============================================================================
  let touchFabWrap = null;
  let touchFabOrb = null;
  let fabWebBtn = null;
  let fabMangaBtn = null;
  let fabPeekOrSingleBtn = null;
  let mobileRawPeekAll = false;

  function isTouchMobileEnvironment() {
    const ua = navigator.userAgent || "";
    if (/Android|Mobile|Tablet/i.test(ua)) return true;
    const minSide = Math.min(window.innerWidth || 1024, (window.screen && window.screen.width) || 1024);
    return (navigator.maxTouchPoints || 0) > 0 && minSide <= 960;
  }

  function shouldShowTouchFab() {
    if (mobileFabMode === "always") return true;
    if (mobileFabMode === "off") return false;
    return isTouchMobileEnvironment();
  }

  function findViewportCenterComic() {
    const cy = window.innerHeight * 0.5;
    let best = null;
    let bestDist = Infinity;
    document.querySelectorAll("img, canvas").forEach((raw) => {
      const el = resolveComicTarget(raw);
      if (!el || !isEligibleComicElement(el)) return;
      const r = el.getBoundingClientRect();
      if (r.bottom < 30 || r.top > window.innerHeight - 30) return;
      const mid = 0.5 * (r.top + r.bottom);
      const dist = Math.abs(mid - cy);
      if (dist < bestDist) {
        bestDist = dist;
        best = el;
      }
    });
    return best;
  }

  async function handleMobilePeekOrSingleAction() {
    const activeItems = Array.from(translatedMangaSet).filter((el) => document.contains(el));
    if (activeItems.length > 0) {
      mobileRawPeekAll = !mobileRawPeekAll;
      for (const el of activeItems) {
        const st = mangaStates.get(el);
        if (st && st.status === "done") {
          st.rawPeek = mobileRawPeekAll;
          await setComicRawPeekState(el, st, mobileRawPeekAll);
        }
      }
      updateTouchFabUI();
      showStatusToast(mobileRawPeekAll ? "已切换显示生肉原图" : "已恢复显示中文嵌字");
      return;
    }
    const centerComic = findViewportCenterComic();
    if (centerComic) {
      processSingleMangaElement(centerComic, true);
    } else {
      showStatusToast("当前屏幕未检测到生肉漫画大图");
    }
  }

  function updateTouchFabUI() {
    if (!shouldShowTouchFab()) {
      if (touchFabWrap) touchFabWrap.style.display = "none";
      return;
    }
    ensureTouchFab();
    touchFabWrap.style.display = "flex";
    touchFabOrb.classList.toggle("rwkv-fab-web-on", pageActive && !mangaPageActive);
    touchFabOrb.classList.toggle("rwkv-fab-manga-on", mangaPageActive);
    touchFabOrb.textContent = mangaPageActive ? "漫" : "译";

    fabWebBtn.textContent = pageActive ? "关闭双语" : "网页双语";
    fabWebBtn.classList.toggle("rwkv-item-active-web", pageActive);

    fabMangaBtn.textContent = mangaPageActive ? "关闭漫译" : "整话漫译";
    fabMangaBtn.classList.toggle("rwkv-item-active-manga", mangaPageActive);

    const hasTranslatedComics = Array.from(translatedMangaSet).some((el) => document.contains(el));
    if (hasTranslatedComics) {
      fabPeekOrSingleBtn.textContent = mobileRawPeekAll ? "显示嵌字" : "对比原图";
    } else {
      fabPeekOrSingleBtn.textContent = "单图漫译";
    }
  }

  function ensureTouchFab() {
    if (touchFabWrap) return touchFabWrap;
    touchFabWrap = document.createElement("div");
    touchFabWrap.className = "rwkv-touch-fab-wrap";
    touchFabWrap.setAttribute("data-rwkv-trans", "1");

    touchFabOrb = document.createElement("button");
    touchFabOrb.type = "button";
    touchFabOrb.className = "rwkv-touch-fab-orb";
    touchFabOrb.textContent = "译";
    touchFabOrb.title = "RWKV 快捷翻译悬浮球";

    const menu = document.createElement("div");
    menu.className = "rwkv-touch-fab-menu";

    fabWebBtn = document.createElement("button");
    fabWebBtn.type = "button";
    fabWebBtn.className = "rwkv-touch-fab-item";
    fabWebBtn.textContent = "网页双语";
    fabWebBtn.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      touchFabWrap.classList.remove("rwkv-fab-open");
      togglePageTranslation();
    });

    fabMangaBtn = document.createElement("button");
    fabMangaBtn.type = "button";
    fabMangaBtn.className = "rwkv-touch-fab-item";
    fabMangaBtn.textContent = "整话漫译";
    fabMangaBtn.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      touchFabWrap.classList.remove("rwkv-fab-open");
      toggleMangaPageTranslation();
    });

    fabPeekOrSingleBtn = document.createElement("button");
    fabPeekOrSingleBtn.type = "button";
    fabPeekOrSingleBtn.className = "rwkv-touch-fab-item";
    fabPeekOrSingleBtn.textContent = "单图漫译";
    fabPeekOrSingleBtn.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      touchFabWrap.classList.remove("rwkv-fab-open");
      handleMobilePeekOrSingleAction();
    });

    menu.appendChild(fabWebBtn);
    menu.appendChild(fabMangaBtn);
    menu.appendChild(fabPeekOrSingleBtn);
    touchFabWrap.appendChild(touchFabOrb);
    touchFabWrap.appendChild(menu);

    // Smooth vertical finger / pointer drag with tap disambiguation
    let dragging = false;
    let moved = false;
    let startY = 0;
    let startTop = 0;

    touchFabOrb.addEventListener("pointerdown", (e) => {
      dragging = true;
      moved = false;
      startY = e.clientY;
      startTop = touchFabWrap.getBoundingClientRect().top;
      if (touchFabOrb.setPointerCapture) {
        try { touchFabOrb.setPointerCapture(e.pointerId); } catch (_err) {}
      }
    });

    touchFabOrb.addEventListener("pointermove", (e) => {
      if (!dragging) return;
      const dy = e.clientY - startY;
      if (Math.abs(dy) > 6) moved = true;
      if (moved) {
        const clampedTop = Math.min(window.innerHeight - 64, Math.max(24, startTop + dy));
        touchFabWrap.style.top = `${clampedTop}px`;
      }
    });

    touchFabOrb.addEventListener("pointerup", (e) => {
      if (!dragging) return;
      dragging = false;
      if (!moved) {
        e.preventDefault();
        e.stopPropagation();
        updateTouchFabUI();
        touchFabWrap.classList.toggle("rwkv-fab-open");
      }
    });

    document.addEventListener("pointerdown", (e) => {
      if (touchFabWrap && touchFabWrap.classList.contains("rwkv-fab-open") && !touchFabWrap.contains(e.target)) {
        touchFabWrap.classList.remove("rwkv-fab-open");
      }
    }, { passive: true });

    (document.body || document.documentElement).appendChild(touchFabWrap);
    return touchFabWrap;
  }

  let lastContextTarget = null;
  let lastContextX = 0;
  let lastContextY = 0;
  document.addEventListener(
    "contextmenu",
    (e) => {
      lastContextTarget = e.target;
      lastContextX = e.clientX || 0;
      lastContextY = e.clientY || 0;
    },
    true
  );

  function findComicElementForContextAction(srcUrl) {
    if (srcUrl) {
      for (const img of document.querySelectorAll("img")) {
        if ((img.currentSrc && img.currentSrc === srcUrl) || (img.src && img.src === srcUrl)) {
          const resolved = resolveComicTarget(img);
          if (resolved) return resolved;
        }
      }
    }
    if (lastContextTarget) {
      const direct = resolveComicTarget(lastContextTarget);
      if (direct && isEligibleComicElement(direct)) return direct;
      if (document.elementsFromPoint) {
        for (const under of document.elementsFromPoint(lastContextX, lastContextY)) {
          if (under.tagName === "IMG" || under.tagName === "CANVAS") {
            const r = resolveComicTarget(under);
            if (r && isEligibleComicElement(r)) return r;
          }
        }
      }
    }
    if (hoveredComicEl && isEligibleComicElement(hoveredComicEl)) {
      return hoveredComicEl;
    }
    return null;
  }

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
    } else if (msg.type === "RWKV_TOGGLE_MANGA_PAGE") {
      const now = Date.now();
      if (now - lastActionTs >= 300) {
        lastActionTs = now;
        toggleMangaPageTranslation();
      }
      sendResponse({ mangaActive: mangaPageActive });
    } else if (msg.type === "RWKV_TRANSLATE_SINGLE_IMAGE") {
      const targetComic = findComicElementForContextAction(msg.srcUrl || "");
      if (targetComic) {
        processSingleMangaElement(targetComic, true);
      } else {
        toggleMangaPageTranslation();
      }
      sendResponse({ ok: true });
    } else if (msg.type === "RWKV_UPDATE_PREFS") {
      if (msg.displayMode) setDisplayMode(msg.displayMode);
      if (typeof msg.selectionIcon === "boolean") {
        selectionIconEnabled = msg.selectionIcon;
        if (!selectionIconEnabled) removeQuickBtn();
      }
      if (typeof msg.mangaHoverBtn === "boolean") {
        mangaHoverEnabled = msg.mangaHoverBtn;
        if (!mangaHoverEnabled && hoverPillEl) hoverPillEl.style.display = "none";
      }
      if (msg.mobileFabMode) {
        mobileFabMode = msg.mobileFabMode;
        updateTouchFabUI();
      }
      sendResponse({ ok: true });
    } else if (msg.type === "RWKV_GET_STATE") {
      sendResponse({ active: pageActive, mangaActive: mangaPageActive });
    }
  });

  // Initialize user preferences & per-domain auto-translate (including SPA URL navigation)
  function checkAutoTranslateForCurrentPage() {
    chrome.storage.local.get(
      { autoDomains: [], displayMode: "bilingual", selectionIcon: true, mangaHoverBtn: true, mobileFabMode: "auto" },
      (cfg) => {
        currentDisplayMode = cfg.displayMode === "replace" ? "replace" : "bilingual";
        selectionIconEnabled = cfg.selectionIcon !== false;
        mangaHoverEnabled = cfg.mangaHoverBtn !== false;
        mobileFabMode = cfg.mobileFabMode || "auto";
        updateTouchFabUI();
        const host = (location.hostname || "").toLowerCase();
        if (host && Array.isArray(cfg.autoDomains) && cfg.autoDomains.includes(host) && !pageActive) {
          startPageTranslation();
        }
      }
    );
  }

  checkAutoTranslateForCurrentPage();

  let lastHref = location.href;
  setInterval(() => {
    if (location.href !== lastHref) {
      lastHref = location.href;
      recentJaContext.length = 0;
      if (mangaPageActive) {
        stopMangaPageTranslation();
        startMangaPageTranslation();
      }
      if (pageActive) {
        stopPageTranslation();
        startPageTranslation();
      } else {
        checkAutoTranslateForCurrentPage();
      }
    }
  }, 1200);
})();
