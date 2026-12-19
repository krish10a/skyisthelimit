// WinSkydive WebView2 Preload Bridge for Opensky's exact renderer UI
// Emulates Opensky's app/preload.js `window.sky` IPC contract over WebView2 postMessage.
(() => {
  if (window.__WINSKYDIVE_BRIDGE_READY__) return;
  window.__WINSKYDIVE_BRIDGE_READY__ = true;

  const listeners = { ui: [], mark: [], clear: [] };
  let invokeSeq = 1;
  const pendingInvokes = new Map();

  let currentSettings = {
    voice: true,
    configured: true,
    setup: false,
    connected: true,
    model: "WinSkydive Live · gemini-live-1",
    voice_mode: "live",
    show_reticles: true,
    echo_gate: true,
    wayland: false,
    browser_connected: false,
    voice_ready: true,
    live_active: false,
    hotkey: "Ctrl+Space",
    permissions: {
      input: "ready",
      screen: "ready",
      mic: "ready",
    },
  };

  // Forward JS errors to C# webview2_errors.log so UI issues are never silent.
  window.addEventListener("error", (e) => {
    post("ui.js_error", { message: String(e.message || e), source: e.filename || "", line: e.lineno || 0 });
  });
  window.addEventListener("unhandledrejection", (e) => {
    post("ui.js_error", { message: String(e.reason || "unhandledrejection") });
  });
  const origConsoleError = console.error.bind(console);
  console.error = (...args) => {
    origConsoleError(...args);
    post("ui.js_error", { message: args.map(String).join(" ").slice(0, 400) });
  };

  function post(type, payload) {
    if (window.chrome && window.chrome.webview) {
      window.chrome.webview.postMessage(JSON.stringify({ type, payload }));
    }
  }

  function emit(channel, ...args) {
    const list = listeners[channel] || [];
    for (const fn of list) {
      try {
        fn(...args);
      } catch (err) {
        console.error("[opensky-bridge] listener error", channel, err);
      }
    }
  }

  window.sky = {
    on(name, fn) {
      if (listeners[name]) listeners[name].push(fn);
    },
    send(name, ...args) {
      switch (name) {
        case "resize":
          post("window.resize", { width: Number(args[0] || 240), height: Number(args[1] || 42) });
          break;
        case "command":
          post("ui.command", { text: String(args[0] || "") });
          break;
        case "stop":
          post("user.abort", { source: args[0] ? String(args[0]) : "ui_cancel" });
          break;
        case "hide":
          post("window.hide", {});
          break;
        case "warm":
          post("live.warm", {});
          break;
        case "next":
          post("ui.next", { action: args[0], request_id: args[1] });
          break;
        case "result":
          post("ui.result", { id: args[0], value: args[1], error: args[2] });
          break;
        case "audio":
          // Audio capture runs natively in agent-core (faster & zero browser echo).
          break;
        default:
          post("ui.send", { name, args });
      }
    },
    invoke(name, ...args) {
      return new Promise((resolve) => {
        if (name === "settings") {
          resolve({ ...currentSettings });
          return;
        }
        if (name === "set") {
          const [key, val] = args;
          if (key) currentSettings[key] = val;
          post("ui.settings_changed", { key, value: val, ...currentSettings });
          resolve({ ...currentSettings });
          return;
        }
        if (name === "voice") {
          post("ui.voice_toggle", { source: "button", automatic: !!args[0] });
          // Return null so Opensky's bar.js does NOT grab a second duplicate mic stream.
          resolve(null);
          return;
        }
        if (name === "models") {
          resolve(["WinSkydive Live · gemini-live-1", "gemini-3.5-flash-lite"]);
          return;
        }
        if (name === "connect") {
          resolve({ ok: true, connected: true });
          return;
        }
        if (name === "permissions" || name === "testAccess") {
          resolve({ input: "ready", screen: "ready", mic: "ready" });
          return;
        }
        const id = invokeSeq++;
        pendingInvokes.set(id, resolve);
        post("ui.invoke", { id, name, args });
        setTimeout(() => {
          if (pendingInvokes.has(id)) {
            pendingInvokes.delete(id);
            resolve(null);
          }
        }, 3000);
      });
    },
  };

  // Called from C# PillWindow via ExecuteScriptAsync
  window.__winSkydiveReceive = (msg) => {
    if (!msg || typeof msg !== "object") return;
    if (msg.channel === "invoke_reply" && pendingInvokes.has(msg.id)) {
      const res = pendingInvokes.get(msg.id);
      pendingInvokes.delete(msg.id);
      res(msg.value);
      return;
    }
    if (msg.channel === "ui" && msg.name === "settings_sync" && msg.data) {
      currentSettings = { ...currentSettings, ...msg.data };
      emit("ui", "prefs", { ...currentSettings });
      return;
    }
    if (msg.channel === "ui") {
      emit("ui", msg.name, msg.data);
      return;
    }
    if (msg.channel === "clear") {
      emit("clear");
    }
  };

  // Apply Windows corner radius class matching Opensky's `.win` override
  document.addEventListener("DOMContentLoaded", () => {
    document.documentElement.classList.add("win");
    // Native Win32 dragging on the Opensky icon handle
    const handle = document.querySelector("#command img");
    if (handle) {
      handle.addEventListener("mousedown", (e) => {
        if (e.button === 0) {
          e.preventDefault();
          post("window.drag_start", {});
        }
      });
    }
    emit("ui", "prefs", { ...currentSettings });
    post("ui.ready", {});
  });
})();
