// WinSkydive Browser Bridge — Manifest V3 Service Worker
// Connects to AgentCore at ws://127.0.0.1:18790 with keepalive + privacy guardrails.

const WS_URL = "ws://127.0.0.1:18790";
const EXT_VERSION = "0.1.0";
const PING_INTERVAL_MS = 20000;
const MIN_RECONNECT_MS = 500;
const MAX_RECONNECT_MS = 5000;
const ALARM_NAME = "winskydive-keepalive";

const PRIVACY_BLOCKED_PREFIXES = ["chrome://", "edge://", "brave://", "chrome-extension://", "about:"];
const PRIVACY_BLOCKED_HOSTS = [
  "vault.bitwarden.com",
  "1password.com",
  "my.1password.com",
  "lastpass.com",
  "keepass",
  "netbanking",
  "onlinesbi.sbi",
  "hdfcbank.com",
  "icicibank.com",
  "axisbank.com",
  "paypal.com",
  "stripe.com",
];

let ws = null;
let reconnectDelay = MIN_RECONNECT_MS;
let reconnectTimer = null;
let pingTimer = null;
let connected = false;
let lastError = null;

function setStatus(isConnected, err = null) {
  connected = isConnected;
  lastError = err;
  chrome.storage.local.set({
    ws_connected: connected,
    ws_url: WS_URL,
    ws_last_error: lastError,
    ws_updated_at: Date.now(),
  });
  chrome.action.setBadgeText({ text: isConnected ? "ON" : "" });
  if (isConnected) {
    chrome.action.setBadgeBackgroundColor({ color: "#00D1FF" });
  }
}

function isBlockedUrl(url) {
  if (!url) return false;
  const lower = url.toLowerCase();
  if (PRIVACY_BLOCKED_PREFIXES.some((p) => lower.startsWith(p))) return true;
  try {
    const host = new URL(url).hostname.toLowerCase();
    return PRIVACY_BLOCKED_HOSTS.some((blocked) => host === blocked || host.endsWith("." + blocked) || host.includes(blocked));
  } catch {
    return false;
  }
}

function connect() {
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
    return;
  }
  clearTimeout(reconnectTimer);

  try {
    ws = new WebSocket(WS_URL);
  } catch (err) {
    setStatus(false, String(err));
    scheduleReconnect();
    return;
  }

  ws.onopen = () => {
    reconnectDelay = MIN_RECONNECT_MS;
    setStatus(true, null);
    startPingLoop();
    sendEvent("browser.ready", {
      version: EXT_VERSION,
      user_agent: navigator.userAgent,
    });
  };

  ws.onmessage = async (evt) => {
    let msg;
    try {
      msg = JSON.parse(evt.data);
    } catch {
      return;
    }

    if (msg.type === "pong" || msg.event === "pong") {
      return;
    }

    if (msg.id && msg.method) {
      const response = await handleRpc(msg);
      safeSend(response);
    }
  };

  ws.onerror = () => {
    setStatus(false, "WebSocket error");
  };

  ws.onclose = () => {
    stopPingLoop();
    ws = null;
    setStatus(false, "Disconnected");
    scheduleReconnect();
  };
}

function scheduleReconnect() {
  clearTimeout(reconnectTimer);
  const delay = reconnectDelay;
  reconnectDelay = Math.min(MAX_RECONNECT_MS, Math.round(reconnectDelay * 1.6));
  reconnectTimer = setTimeout(connect, delay);
}

function startPingLoop() {
  stopPingLoop();
  pingTimer = setInterval(() => {
    if (ws && ws.readyState === WebSocket.OPEN) {
      safeSend({ type: "ping", ts: Date.now() });
    }
  }, PING_INTERVAL_MS);
}

function stopPingLoop() {
  if (pingTimer) {
    clearInterval(pingTimer);
    pingTimer = null;
  }
}

function safeSend(obj) {
  if (ws && ws.readyState === WebSocket.OPEN) {
    try {
      ws.send(JSON.stringify(obj));
    } catch {
      // onclose will reconnect
    }
  }
}

function sendEvent(event, data) {
  safeSend({ event, data });
}

async function resolveTab(tabIdParam) {
  if (tabIdParam && tabIdParam !== "active") {
    return await chrome.tabs.get(Number(tabIdParam));
  }
  const [active] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  if (active) return active;
  const [fallback] = await chrome.tabs.query({ active: true });
  return fallback || null;
}

async function sendToContentScript(tabId, message) {
  try {
    return await chrome.tabs.sendMessage(tabId, message);
  } catch {
    // Inject content script for tabs that were already open before extension load.
    await chrome.scripting.executeScript({
      target: { tabId },
      files: ["content.js"],
    });
    return await chrome.tabs.sendMessage(tabId, message);
  }
}

function waitForTabComplete(tabId, timeoutMs = 15000) {
  return new Promise((resolve) => {
    let settled = false;
    const finish = (loaded, tab) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      chrome.tabs.onUpdated.removeListener(onUpdated);
      resolve({ loaded, tab });
    };

    const onUpdated = (updatedId, changeInfo, tab) => {
      if (updatedId === tabId && changeInfo.status === "complete") {
        finish(true, tab);
      }
    };

    const timer = setTimeout(async () => {
      try {
        const t = await chrome.tabs.get(tabId);
        finish(t.status === "complete", t);
      } catch {
        finish(false, null);
      }
    }, timeoutMs);

    chrome.tabs.onUpdated.addListener(onUpdated);
  });
}

async function handleRpc(req) {
  const { id, method, params = {}, trace_id = "sys" } = req;
  const t0 = performance.now();
  let meta = {};
  try {
    let result;
    switch (method) {
      case "browser.ping": {
        const active = await resolveTab("active");
        result = {
          version: EXT_VERSION,
          active_tab: active
            ? { tab_id: active.id, title: active.title || "", url: active.url || "" }
            : null,
        };
        break;
      }

      case "browser.list_tabs": {
        const tabs = await chrome.tabs.query({});
        result = tabs.map((t) => ({
          tab_id: t.id,
          window_id: t.windowId,
          title: t.title || "",
          url: t.url || "",
          active: !!t.active,
        }));
        break;
      }

      case "browser.open_tab": {
        const url = params.url;
        if (!url) throw new Error("Missing required param: url");
        const active = params.active !== false;
        const reuseIfOpen = !!params.reuse_if_open;
        const waitForLoad = params.wait_for_load !== false;

        let tab = null;
        if (reuseIfOpen) {
          const all = await chrome.tabs.query({});
          const targetHost = new URL(url).hostname.toLowerCase();
          tab = all.find((t) => {
            try {
              return new URL(t.url || "").hostname.toLowerCase() === targetHost;
            } catch {
              return false;
            }
          });
        }

        if (tab) {
          tab = await chrome.tabs.update(tab.id, { active: true });
          await chrome.windows.update(tab.windowId, { focused: true });
          result = {
            tab_id: tab.id,
            url: tab.url || url,
            title: tab.title || "",
            loaded: tab.status === "complete",
            reused: true,
          };
        } else {
          tab = await chrome.tabs.create({ url, active });
          if (active && tab.windowId !== undefined) {
            await chrome.windows.update(tab.windowId, { focused: true });
          }
          let loaded = tab.status === "complete";
          if (waitForLoad && !loaded) {
            const waited = await waitForTabComplete(tab.id, 15000);
            loaded = waited.loaded;
            if (waited.tab) tab = waited.tab;
          }
          result = {
            tab_id: tab.id,
            url: tab.url || url,
            title: tab.title || "",
            loaded,
            reused: false,
          };
        }
        break;
      }

      case "browser.focus_tab": {
        let tab = null;
        if (params.tab_id !== undefined) {
          tab = await chrome.tabs.get(Number(params.tab_id));
        } else if (params.query) {
          const q = String(params.query).toLowerCase();
          const all = await chrome.tabs.query({});
          tab = all.find(
            (t) =>
              (t.title || "").toLowerCase().includes(q) ||
              (t.url || "").toLowerCase().includes(q)
          );
        }
        if (!tab) throw new Error("Matching tab not found");
        await chrome.tabs.update(tab.id, { active: true });
        await chrome.windows.update(tab.windowId, { focused: true });
        result = { tab_id: tab.id, title: tab.title || "", url: tab.url || "" };
        break;
      }

      case "browser.dom_snapshot": {
        const tab = await resolveTab(params.tab_id);
        if (!tab) throw new Error("No active tab available");
        if (isBlockedUrl(tab.url)) {
          return { id, ok: false, result: null, error: "BLOCKED_PRIVACY_DOMAIN" };
        }
        const maxElements = Number(params.max_elements || 120);
        const snap = await sendToContentScript(tab.id, {
          type: "winskydive_dom_snapshot",
          max_elements: maxElements,
        });
        result = { tab_id: tab.id, url: tab.url || "", title: tab.title || "", ...snap };
        break;
      }

      case "browser.act": {
        const tab = await resolveTab(params.tab_id);
        if (!tab) throw new Error("No active tab available");
        if (isBlockedUrl(tab.url)) {
          return { id, ok: false, result: null, error: "BLOCKED_PRIVACY_DOMAIN" };
        }
        const actRes = await sendToContentScript(tab.id, {
          type: "winskydive_act",
          params,
        });
        if (actRes && actRes.ok === false) {
          return { id, ok: false, result: null, error: actRes.error || "ACT_FAILED" };
        }
        result = { tab_id: tab.id, url: tab.url || "", ...actRes };
        break;
      }

      default:
        return { id, ok: false, result: null, error: `UNKNOWN_METHOD: ${method}` };
    }

    const elapsed_ms = Math.round((performance.now() - t0) * 10) / 10;
    if (result && typeof result === "object" && !Array.isArray(result)) {
      if (result.tab_id !== undefined) meta.tab_id = result.tab_id;
      if (result.url) {
        try { meta.url_host = new URL(result.url).hostname; } catch {}
      }
      if (params.ref !== undefined) meta.matched_ref = params.ref;
    }
    return { id, ok: true, result, error: null, elapsed_ms, meta, trace_id };
  } catch (err) {
    const elapsed_ms = Math.round((performance.now() - t0) * 1000 / 1000 * 10) / 10;
    return {
      id,
      ok: false,
      result: null,
      error: String(err?.message || err),
      error_stack: String(err?.stack || "").slice(0, 800),
      elapsed_ms,
      meta,
      trace_id,
    };
  }
}

// MV3 Keepalive Alarm
chrome.alarms.create(ALARM_NAME, { periodInMinutes: 1 });
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === ALARM_NAME && (!ws || ws.readyState !== WebSocket.OPEN)) {
    connect();
  }
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg?.type === "get_status") {
    sendResponse({ connected, ws_url: WS_URL, last_error: lastError });
    return true;
  }
  if (msg?.type === "reconnect") {
    reconnectDelay = MIN_RECONNECT_MS;
    connect();
    sendResponse({ ok: true });
    return true;
  }
  return false;
});

chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);
connect();
