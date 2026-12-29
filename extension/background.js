// Background Service Worker v1.2: proxies webpage text batches, WebP manga image OCR+translation,
// remote server health/auth checks, anti-hotlink Referer rules, and Android/Desktop tab targeting.

const DEFAULT_SETTINGS = {
  gatewayUrl: "http://127.0.0.1:18080",
  apiKey: "",
  route: "auto",
  targetLang: "auto",
  displayMode: "bilingual",
  selectionIcon: true,
  mangaHoverBtn: true,
  mobileFabMode: "auto",
  mangaOutputFormat: "webp",
  autoDomains: [],
  customGlossaryText: ""
};

function getSettings() {
  return new Promise((resolve) => {
    chrome.storage.local.get(DEFAULT_SETTINGS, (items) => resolve(items));
  });
}

function parseGlossaryText(raw) {
  const out = {};
  if (!raw || typeof raw !== "string") return out;
  for (const line of raw.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    const eqIdx = trimmed.indexOf("=");
    if (eqIdx <= 0) continue;
    const k = trimmed.slice(0, eqIdx).trim();
    const v = trimmed.slice(eqIdx + 1).trim();
    if (k && v) out[k] = v;
  }
  return out;
}

function isWebTabUrl(url) {
  return typeof url === "string" && /^https?:\/\//i.test(url);
}

// Finds the active web tab on both Desktop (popover popup) and Android browsers (where popup.html may open as a tab)
function findTargetWebTab(cb) {
  chrome.tabs.query({ active: true, currentWindow: true }, (activeTabs) => {
    const first = activeTabs && activeTabs[0];
    if (first && first.id && isWebTabUrl(first.url)) {
      cb(first, false);
      return;
    }
    chrome.tabs.query({ currentWindow: true }, (allTabs) => {
      const candidates = (allTabs || []).filter((t) => t && t.id && isWebTabUrl(t.url));
      if (!candidates.length) {
        cb(first || null, false);
        return;
      }
      candidates.sort((a, b) => (b.lastAccessed || b.index || 0) - (a.lastAccessed || a.index || 0));
      cb(candidates[0], true);
    });
  });
}

function sendToTabWithAutoInject(tabId, payload, done) {
  if (!tabId) {
    if (done) done({ ok: false, error: "No active tab" });
    return;
  }
  chrome.tabs.sendMessage(tabId, payload, (resp) => {
    if (!chrome.runtime.lastError) {
      if (done) done({ ok: true, resp });
      return;
    }
    chrome.scripting.insertCSS({ target: { tabId }, files: ["content.css"] }, () => {
      void chrome.runtime.lastError;
      chrome.scripting.executeScript({ target: { tabId }, files: ["content.js"] }, () => {
        if (chrome.runtime.lastError) {
          if (done) done({ ok: false, error: chrome.runtime.lastError.message });
          return;
        }
        chrome.tabs.sendMessage(tabId, payload, (resp2) => {
          void chrome.runtime.lastError;
          if (done) done({ ok: true, resp: resp2 });
        });
      });
    });
  });
}

let nextRefRuleId = 4000;
async function fetchCrossOriginImageAsDataUrl(imgUrl, pageReferrer) {
  let ruleId = null;
  try {
    const u = new URL(imgUrl);
    if (pageReferrer && chrome.declarativeNetRequest && chrome.declarativeNetRequest.updateSessionRules) {
      ruleId = nextRefRuleId++;
      if (nextRefRuleId > 4900) nextRefRuleId = 4000;
      await chrome.declarativeNetRequest.updateSessionRules({
        removeRuleIds: [ruleId],
        addRules: [
          {
            id: ruleId,
            priority: 1,
            action: {
              type: "modifyHeaders",
              requestHeaders: [{ header: "referer", operation: "set", value: pageReferrer }]
            },
            condition: {
              urlFilter: `||${u.hostname}/`,
              resourceTypes: ["xmlhttprequest", "other", "image"]
            }
          }
        ]
      });
    }
    const resp = await fetch(imgUrl, { credentials: "include" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const blob = await resp.blob();
    const buf = await blob.arrayBuffer();
    const bytes = new Uint8Array(buf);
    let binary = "";
    const chunk = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk) {
      binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
    }
    const mime = blob.type || "image/jpeg";
    return `data:${mime};base64,${btoa(binary)}`;
  } finally {
    if (ruleId !== null && chrome.declarativeNetRequest && chrome.declarativeNetRequest.updateSessionRules) {
      chrome.declarativeNetRequest.updateSessionRules({ removeRuleIds: [ruleId] }).catch(() => {});
    }
  }
}

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: "rwkv-toggle-page",
      title: "RWKV 双语翻译当前页面 / 划词 (Alt+A)",
      contexts: ["page", "selection"]
    });
    chrome.contextMenus.create({
      id: "rwkv-translate-image",
      title: "RWKV 漫译：识别并嵌字翻译漫画图片 / 开关整话漫译 (Alt+M)",
      contexts: ["image", "page"]
    });
  });
});

chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (!tab || !tab.id) return;
  if (info.menuItemId === "rwkv-toggle-page") {
    sendToTabWithAutoInject(tab.id, { type: "RWKV_SMART_ALT_A" });
  } else if (info.menuItemId === "rwkv-translate-image") {
    sendToTabWithAutoInject(tab.id, { type: "RWKV_TRANSLATE_SINGLE_IMAGE", srcUrl: info.srcUrl || "" });
  }
});

chrome.commands.onCommand.addListener((command) => {
  chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
    if (!tabs[0] || !tabs[0].id) return;
    if (command === "toggle-page") {
      sendToTabWithAutoInject(tabs[0].id, { type: "RWKV_SMART_ALT_A" });
    } else if (command === "toggle-manga") {
      sendToTabWithAutoInject(tabs[0].id, { type: "RWKV_TOGGLE_MANGA_PAGE" });
    }
  });
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg.type === "RWKV_FIND_TARGET_TAB") {
    findTargetWebTab((tab, isPopupTabFallback) => {
      sendResponse({
        ok: Boolean(tab && tab.id),
        tabId: tab ? tab.id : null,
        url: tab ? tab.url || "" : "",
        isPopupTabFallback
      });
    });
    return true;
  }

  if (msg.type === "RWKV_CHECK_HEALTH") {
    (async () => {
      const base = String(msg.gatewayUrl || "http://127.0.0.1:18080").trim().replace(/\/$/, "");
      const key = String(msg.apiKey || "").trim();
      const t0 = Date.now();
      try {
        const ctrl = new AbortController();
        const timer = setTimeout(() => ctrl.abort(), 3200);
        const headers = {};
        if (key) headers["Authorization"] = `Bearer ${key}`;
        const resp = await fetch(`${base}/healthz`, { headers, signal: ctrl.signal });
        clearTimeout(timer);
        const pingMs = Date.now() - t0;
        if (!resp.ok) {
          sendResponse({ ok: false, status: resp.status, pingMs });
          return;
        }
        const info = await resp.json();
        sendResponse({ ok: true, info, pingMs });
      } catch (err) {
        sendResponse({ ok: false, error: String(err), pingMs: Date.now() - t0 });
      }
    })();
    return true;
  }

  if (msg.type === "RWKV_TRIGGER_TOGGLE_ACTIVE_TAB") {
    findTargetWebTab((tab, needActivate) => {
      if (tab && tab.id) {
        if (needActivate) chrome.tabs.update(tab.id, { active: true });
        sendToTabWithAutoInject(tab.id, { type: "RWKV_TOGGLE_PAGE" }, (res) => sendResponse(res));
      } else {
        sendResponse({ ok: false });
      }
    });
    return true;
  }

  if (msg.type === "RWKV_TRIGGER_MANGA_ACTIVE_TAB") {
    findTargetWebTab((tab, needActivate) => {
      if (tab && tab.id) {
        if (needActivate) chrome.tabs.update(tab.id, { active: true });
        sendToTabWithAutoInject(tab.id, { type: "RWKV_TOGGLE_MANGA_PAGE" }, (res) => sendResponse(res));
      } else {
        sendResponse({ ok: false });
      }
    });
    return true;
  }

  if (msg.type === "RWKV_FETCH_IMAGE_BASE64") {
    (async () => {
      try {
        const dataUrl = await fetchCrossOriginImageAsDataUrl(msg.url, msg.referrer || "");
        sendResponse({ ok: true, dataUrl });
      } catch (err) {
        sendResponse({ ok: false, error: String(err) });
      }
    })();
    return true;
  }

  if (msg.type === "RWKV_TRANSLATE_MANGA_IMAGE") {
    (async () => {
      try {
        const cfg = await getSettings();
        const headers = { "Content-Type": "application/json" };
        if (cfg.apiKey) headers["Authorization"] = `Bearer ${cfg.apiKey}`;
        const userGlossary = parseGlossaryText(cfg.customGlossaryText);
        const routePref = msg.sourceLang || (cfg.route === "en_academic_web" ? "en" : cfg.route === "ja_acg" ? "ja" : "auto");
        const resp = await fetch(`${cfg.gatewayUrl.replace(/\/$/, "")}/v1/translate/manga_image`, {
          method: "POST",
          headers,
          body: JSON.stringify({
            image_base64: msg.imageBase64,
            source_lang: routePref,
            target_lang: cfg.targetLang === "en" ? "en" : "zh",
            output_format: cfg.mangaOutputFormat || "webp",
            domain_hint: msg.domainHint || "",
            prev_context: msg.prevContext || [],
            glossary: userGlossary
          })
        });
        if (!resp.ok) {
          const errTxt = await resp.text();
          sendResponse({ ok: false, error: `HTTP ${resp.status}: ${errTxt}` });
          return;
        }
        const data = await resp.json();
        sendResponse({ ok: true, data });
      } catch (err) {
        sendResponse({ ok: false, error: String(err) });
      }
    })();
    return true;
  }

  if (msg.type === "RWKV_TRANSLATE_BATCH") {
    (async () => {
      try {
        const cfg = await getSettings();
        const headers = { "Content-Type": "application/json" };
        if (cfg.apiKey) headers["Authorization"] = `Bearer ${cfg.apiKey}`;
        const userGlossary = parseGlossaryText(cfg.customGlossaryText);
        const pageCtx = Object.assign({}, msg.pageContext || {});
        if (Object.keys(userGlossary).length > 0) {
          pageCtx.glossary = Object.assign({}, userGlossary, pageCtx.glossary || {});
        }
        const resp = await fetch(`${cfg.gatewayUrl.replace(/\/$/, "")}/v1/translate/batch`, {
          method: "POST",
          headers,
          body: JSON.stringify({
            route: msg.route || cfg.route || "auto",
            target_lang: msg.targetLang || cfg.targetLang || "auto",
            domain_hint: msg.domainHint || "",
            page_context: pageCtx,
            segments: msg.segments || []
          })
        });
        if (!resp.ok) {
          const errTxt = await resp.text();
          sendResponse({ ok: false, error: `HTTP ${resp.status}: ${errTxt}` });
          return;
        }
        const data = await resp.json();
        sendResponse({ ok: true, data });
      } catch (err) {
        sendResponse({ ok: false, error: String(err) });
      }
    })();
    return true;
  }

  if (msg.type === "RWKV_SEND_FEEDBACK") {
    (async () => {
      try {
        const cfg = await getSettings();
        const headers = { "Content-Type": "application/json" };
        if (cfg.apiKey) headers["Authorization"] = `Bearer ${cfg.apiKey}`;
        await fetch(`${cfg.gatewayUrl.replace(/\/$/, "")}/v1/feedback`, {
          method: "POST",
          headers,
          body: JSON.stringify(msg.payload || {})
        });
        sendResponse({ ok: true });
      } catch (err) {
        sendResponse({ ok: false, error: String(err) });
      }
    })();
    return true;
  }
});
