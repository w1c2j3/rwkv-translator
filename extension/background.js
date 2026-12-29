// Background Service Worker: proxies translation & feedback requests, parses custom user glossary,
// and injects content scripts on demand into pre-existing tabs when Alt+A is pressed.

const DEFAULT_SETTINGS = {
  gatewayUrl: "http://127.0.0.1:18080",
  apiKey: "",
  route: "auto",
  targetLang: "auto",
  displayMode: "bilingual",
  selectionIcon: true,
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

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: "rwkv-toggle-page",
      title: "RWKV 双语翻译当前页面 / 划词 (Alt+A)",
      contexts: ["page", "selection"]
    });
  });
});

chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (info.menuItemId === "rwkv-toggle-page" && tab && tab.id) {
    sendToTabWithAutoInject(tab.id, { type: "RWKV_SMART_ALT_A" });
  }
});

chrome.commands.onCommand.addListener((command) => {
  if (command === "toggle-page") {
    chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
      if (tabs[0] && tabs[0].id) {
        sendToTabWithAutoInject(tabs[0].id, { type: "RWKV_SMART_ALT_A" });
      }
    });
  }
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
