let currentHostname = "";
let targetTabId = null;
let needSwitchBackOnClose = false;
let autoDomainsList = [];

function isRemoteUrl(url) {
  const u = String(url || "").trim().toLowerCase();
  return Boolean(u && !u.includes("127.0.0.1") && !u.includes("localhost"));
}

function checkGatewayHealth(url, apiKey) {
  const dot = document.getElementById("statusDot");
  const txt = document.getElementById("statusText");
  const remoteBox = document.getElementById("remoteDetails");
  if (!dot || !txt) return;
  const base = (url || "http://127.0.0.1:18080").trim().replace(/\/$/, "");
  txt.textContent = `正在连接 ${base} ...`;

  chrome.runtime.sendMessage(
    { type: "RWKV_CHECK_HEALTH", gatewayUrl: base, apiKey: apiKey || "" },
    (res) => {
      if (res && res.ok && res.info) {
        const info = res.info;
        if (info.auth_required && info.auth_valid === false) {
          dot.className = "dot warn";
          txt.textContent = `网关在线 (${res.pingMs}ms) · 需填写正确 API Key`;
          if (remoteBox) remoteBox.open = true;
          return;
        }
        dot.className = "dot ok";
        const tag = isRemoteUrl(base) ? "远程网关" : "本地网关";
        const authNote = info.auth_required ? " · 鉴权通过" : "";
        txt.textContent = `${tag}在线 v${info.version || "1.2"} (${res.pingMs}ms)${authNote}`;
        return;
      }
      dot.className = "dot err";
      txt.textContent = isRemoteUrl(base)
        ? `远程网关无法连接 (${base})`
        : "本地网关未启动 (可填远程地址或启动本地服务)";
      if (remoteBox) remoteBox.open = true;
    }
  );
}

chrome.runtime.sendMessage({ type: "RWKV_FIND_TARGET_TAB" }, (tabRes) => {
  if (tabRes && tabRes.ok && tabRes.tabId) {
    targetTabId = tabRes.tabId;
    needSwitchBackOnClose = Boolean(tabRes.isPopupTabFallback);
    if (tabRes.url) {
      try {
        const u = new URL(tabRes.url);
        if (u.protocol === "http:" || u.protocol === "https:") {
          currentHostname = u.hostname.toLowerCase();
          document.getElementById("autoDomainLabel").textContent = `在 ${currentHostname} 自动开启网页翻译`;
        } else {
          document.getElementById("autoDomainCheck").disabled = true;
        }
      } catch (_e) {}
    }
  } else {
    document.getElementById("autoDomainCheck").disabled = true;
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
      mobileFabMode: "auto",
      autoDomains: [],
      customGlossaryText: ""
    },
    (cfg) => {
      document.getElementById("gatewayUrl").value = cfg.gatewayUrl;
      document.getElementById("apiKey").value = cfg.apiKey;
      document.getElementById("routeSelect").value = cfg.route;
      document.getElementById("targetLangSelect").value = cfg.targetLang || "auto";
      document.getElementById("displayModeSelect").value = cfg.displayMode || "bilingual";
      document.getElementById("mobileFabSelect").value = cfg.mobileFabMode || "auto";
      document.getElementById("selIconCheck").checked = cfg.selectionIcon !== false;
      document.getElementById("mangaHoverCheck").checked = cfg.mangaHoverBtn !== false;
      document.getElementById("customGlossary").value = cfg.customGlossaryText || "";
      if (isRemoteUrl(cfg.gatewayUrl)) {
        document.getElementById("remoteDetails").open = true;
      }
      autoDomainsList = Array.isArray(cfg.autoDomains) ? cfg.autoDomains : [];
      if (currentHostname) {
        document.getElementById("autoDomainCheck").checked = autoDomainsList.includes(currentHostname);
      }
      checkGatewayHealth(cfg.gatewayUrl, cfg.apiKey);
    }
  );
});

function saveConfig() {
  const gatewayUrl = document.getElementById("gatewayUrl").value.trim() || "http://127.0.0.1:18080";
  const apiKey = document.getElementById("apiKey").value.trim();
  const displayMode = document.getElementById("displayModeSelect").value;
  const mobileFabMode = document.getElementById("mobileFabSelect").value;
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
    apiKey,
    route: document.getElementById("routeSelect").value,
    targetLang: document.getElementById("targetLangSelect").value,
    displayMode,
    mobileFabMode,
    selectionIcon,
    mangaHoverBtn,
    autoDomains: autoDomainsList,
    customGlossaryText: document.getElementById("customGlossary").value
  });
  checkGatewayHealth(gatewayUrl, apiKey);

  if (targetTabId) {
    chrome.tabs.sendMessage(
      targetTabId,
      { type: "RWKV_UPDATE_PREFS", displayMode, selectionIcon, mangaHoverBtn, mobileFabMode },
      () => {
        void chrome.runtime.lastError;
      }
    );
  }
}

for (const id of [
  "gatewayUrl",
  "apiKey",
  "routeSelect",
  "targetLangSelect",
  "displayModeSelect",
  "mobileFabSelect",
  "autoDomainCheck",
  "selIconCheck",
  "mangaHoverCheck",
  "customGlossary"
]) {
  document.getElementById(id).addEventListener("change", saveConfig);
}

document.getElementById("testConnBtn").addEventListener("click", () => {
  saveConfig();
});

function closePopupCleanly() {
  if (needSwitchBackOnClose) {
    chrome.tabs.getCurrent((curTab) => {
      if (curTab && curTab.id) {
        chrome.tabs.remove(curTab.id);
      } else {
        window.close();
      }
    });
  } else {
    window.close();
  }
}

document.getElementById("toggleBtn").addEventListener("click", () => {
  saveConfig();
  chrome.runtime.sendMessage({ type: "RWKV_TRIGGER_TOGGLE_ACTIVE_TAB" }, () => closePopupCleanly());
});

document.getElementById("mangaToggleBtn").addEventListener("click", () => {
  saveConfig();
  chrome.runtime.sendMessage({ type: "RWKV_TRIGGER_MANGA_ACTIVE_TAB" }, () => closePopupCleanly());
});
