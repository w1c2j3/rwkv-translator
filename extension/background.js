// Background Service Worker v1.1: proxies webpage text batches, manga image OCR+translation,
// anti-hotlink cross-origin image fetching (Referer session rule), and on-demand tab injection.

const DEFAULT_SETTINGS = {
  gatewayUrl: "http://127.0.0.1:18080",
  apiKey: "",
  route: "auto",
  targetLang: "auto",
  displayMode: "bilingual",
  selectionIcon: true,
  mangaHoverBtn: true,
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
  if (msg.type === "RWKV_TRIGGER_TOGGLE_ACTIVE_TAB") {
    chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
      if (tabs[0] && tabs[0].id) {
        sendToTabWithAutoInject(tabs[0].id, { type: "RWKV_TOGGLE_PAGE" }, (res) => sendResponse(res));
      } else {
        sendResponse({ ok: false });
      }
    });
    return true;
  }

  if (msg.type === "RWKV_TRIGGER_MANGA_ACTIVE_TAB") {
    chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
      if (tabs[0] && tabs[0].id) {
        sendToTabWithAutoInject(tabs[0].id, { type: "RWKV_TOGGLE_MANGA_PAGE" }, (res) => sendResponse(res));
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
        const resp = await fetch(`${cfg.gatewayUrl.replace(/\/$/, "")}/v1/translate/manga_image`, {
          method: "POST",
          headers,
          body: JSON.stringify({
            image_base64: msg.imageBase64,
            source_lang: msg.sourceLang || "auto",
            target_lang: cfg.targetLang === "en" ? "en" : "zh",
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
