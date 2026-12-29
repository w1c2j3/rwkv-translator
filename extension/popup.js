let currentHostname = "";
let autoDomainsList = [];

async function checkGatewayHealth(url) {
  const dot = document.getElementById("statusDot");
  const txt = document.getElementById("statusText");
  if (!dot || !txt) return;
  const base = (url || "http://127.0.0.1:18080").replace(/\/$/, "");
  try {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 1500);
    const resp = await fetch(`${base}/healthz`, { signal: ctrl.signal });
    clearTimeout(timer);
    if (resp.ok) {
      const info = await resp.json();
      dot.className = "dot ok";
      const entries = info && info.cache ? info.cache.sqlite_entries : null;
      txt.textContent = entries !== null ? `网关在线 v${info.version || "1.1"} · 缓存 ${entries} 条` : `本地网关在线 (${base})`;
      return;
    }
  } catch (_e) {}
  dot.className = "dot err";
  txt.textContent = "网关未启动 (运行 service_win.ps1 start)";
}

chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
  if (tabs[0] && tabs[0].url) {
    try {
      const u = new URL(tabs[0].url);
      if (u.protocol === "http:" || u.protocol === "https:") {
        currentHostname = u.hostname.toLowerCase();
        document.getElementById("autoDomainLabel").textContent = `在 ${currentHostname} 自动开启网页翻译`;
      } else {
        document.getElementById("autoDomainCheck").disabled = true;
      }
    } catch (_e) {}
  }

  chrome.storage.local.get(
    {
      gatewayUrl: "http://127.0.0.1:18080",
      apiKey: "",
      route: "auto",
      targetLang: "auto",
      displayMode: "bilingual",
      selectionIcon: true,
      mangaHoverBtn: true,
      autoDomains: [],
      customGlossaryText: ""
    },
    (cfg) => {
      document.getElementById("gatewayUrl").value = cfg.gatewayUrl;
      document.getElementById("apiKey").value = cfg.apiKey;
      document.getElementById("routeSelect").value = cfg.route;
      document.getElementById("targetLangSelect").value = cfg.targetLang || "auto";
      document.getElementById("displayModeSelect").value = cfg.displayMode || "bilingual";
      document.getElementById("selIconCheck").checked = cfg.selectionIcon !== false;
      document.getElementById("mangaHoverCheck").checked = cfg.mangaHoverBtn !== false;
      document.getElementById("customGlossary").value = cfg.customGlossaryText || "";
      autoDomainsList = Array.isArray(cfg.autoDomains) ? cfg.autoDomains : [];
      if (currentHostname) {
        document.getElementById("autoDomainCheck").checked = autoDomainsList.includes(currentHostname);
      }
      checkGatewayHealth(cfg.gatewayUrl);
    }
  );
});

function saveConfig() {
  const gatewayUrl = document.getElementById("gatewayUrl").value.trim() || "http://127.0.0.1:18080";
  const displayMode = document.getElementById("displayModeSelect").value;
  const selectionIcon = document.getElementById("selIconCheck").checked;
  const mangaHoverBtn = document.getElementById("mangaHoverCheck").checked;
  if (currentHostname) {
    const wantAuto = document.getElementById("autoDomainCheck").checked;
    const set = new Set(autoDomainsList);
    if (wantAuto) set.add(currentHostname);
    else set.delete(currentHostname);
    autoDomainsList = Array.from(set);
  }
  chrome.storage.local.set({
    gatewayUrl,
    apiKey: document.getElementById("apiKey").value.trim(),
    route: document.getElementById("routeSelect").value,
    targetLang: document.getElementById("targetLangSelect").value,
    displayMode,
    selectionIcon,
    mangaHoverBtn,
    autoDomains: autoDomainsList,
    customGlossaryText: document.getElementById("customGlossary").value
  });
  checkGatewayHealth(gatewayUrl);

  chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
    if (tabs[0] && tabs[0].id) {
      chrome.tabs.sendMessage(tabs[0].id, { type: "RWKV_UPDATE_PREFS", displayMode, selectionIcon, mangaHoverBtn }, () => {
        void chrome.runtime.lastError;
      });
    }
  });
}

for (const id of [
  "gatewayUrl",
  "apiKey",
  "routeSelect",
  "targetLangSelect",
  "displayModeSelect",
  "autoDomainCheck",
  "selIconCheck",
  "mangaHoverCheck",
  "customGlossary"
]) {
  document.getElementById(id).addEventListener("change", saveConfig);
}

document.getElementById("toggleBtn").addEventListener("click", () => {
  saveConfig();
  chrome.runtime.sendMessage({ type: "RWKV_TRIGGER_TOGGLE_ACTIVE_TAB" }, () => window.close());
});

document.getElementById("mangaToggleBtn").addEventListener("click", () => {
  saveConfig();
  chrome.runtime.sendMessage({ type: "RWKV_TRIGGER_MANGA_ACTIVE_TAB" }, () => window.close());
});
