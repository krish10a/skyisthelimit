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
    shortcutKeys: ["Ctrl", "Space"],
    shortcutFixed: false,
    platform: "win32",
    language: "en",
    autoStart: false,
    sound: true,
    providers: [],
    models: ["WinSkydive Live · gemini-live-1", "gemini-3.5-flash-lite"],
    voices: [],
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

  // Render Opensky's exact Tier 2 confirmation card inline inside #sheet
  // (Opensky Electron uses a separate review.html window; bar.js only shows "Waiting for you").
  function renderReviewSheet(data) {
    const sheet = document.getElementById("sheet");
    const bar = document.getElementById("bar");
    if (!sheet || !bar) return;

    sheet.replaceChildren();
    sheet.dataset.kind = "review";

    const h = document.createElement("h1");
    h.className = "sh";
    h.textContent = String((data && data.title) || "Confirm action");
    sheet.appendChild(h);

    if (data && data.details) {
      const p = document.createElement("p");
      p.className = "sp2";
      p.style.whiteSpace = "pre-wrap";
      p.style.maxHeight = "160px";
      p.style.overflow = "auto";
      p.textContent = String(data.details);
      sheet.appendChild(p);
    }

    const row = document.createElement("div");
    row.className = "two";
    row.style.marginTop = "12px";

    const cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.className = "btn sec";
    cancelBtn.textContent = "Cancel";
    cancelBtn.onclick = () => {
      hideReviewSheet();
      window.sky.send("next", "cancel");
    };

    const allowBtn = document.createElement("button");
    allowBtn.type = "button";
    allowBtn.className = "btn pri";
    allowBtn.textContent = "Allow once";
    allowBtn.onclick = () => {
      hideReviewSheet();
      window.sky.send("next", "allow");
    };

    row.appendChild(cancelBtn);
    row.appendChild(allowBtn);
    sheet.appendChild(row);
    sheet.hidden = false;
    bar.style.width = "352px";
    requestAnimationFrame(() => {
      const targetH = Math.max(42, bar.offsetHeight || 160);
      window.sky.send("resize", 352, targetH);
    });
  }

  function hideReviewSheet() {
    const sheet = document.getElementById("sheet");
    if (!sheet || sheet.dataset.kind !== "review") return;
    sheet.hidden = true;
    sheet.dataset.kind = "";
    sheet.replaceChildren();
    window.sky.send("resize", 240, 42);
  }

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
    if (msg.channel === "ui" && msg.name === "review") {
      emit("ui", "review", msg.data);
      if (msg.data) renderReviewSheet(msg.data);
      else hideReviewSheet();
      return;
    }
    if (msg.channel === "ui") {
      emit("ui", msg.name, msg.data);
      return;
    }
    if (msg.channel === "clear") {
      hideReviewSheet();
      emit("clear");
    }
  };

  // Wire real WinSkydive action bar inside Opensky's #settings sheet and hide dead Electron-only rows.
  function enhanceSettingsPanel() {
    const settings = document.getElementById("settings");
    if (!settings) return;
    if (settings.hidden || settings.querySelector("#ws-actions-panel")) return;

    // Hide dead Electron-only controls (updates, external links, macOS permissions, API key inputs)
    for (const el of settings.querySelectorAll("a[href], button")) {
      const txt = (el.textContent || "").toLowerCase();
      if (/(check for updates|sign in|api key|openai|anthropic|openrouter|setup|mac|accessibility|github|discord|website)/.test(txt)) {
        const row = el.closest(".ln") || el;
        row.style.display = "none";
      }
    }

    const panel = document.createElement("div");
    panel.id = "ws-actions-panel";
    panel.style.cssText = "border-top:1px solid var(--color-line);margin-top:10px;padding-top:10px;display:flex;flex-direction:column;gap:8px;";

    const mkBtn = (id, label, cls, onClick) => {
      const b = document.createElement("button");
      b.id = id;
      b.type = "button";
      b.className = cls;
      b.textContent = label;
      b.onclick = () => {
        post("ui.button_click", { button: id });
        onClick(b);
      };
      return b;
    };

    const row1 = document.createElement("div");
    row1.className = "two";
    const reindexBtn = mkBtn("ws-reindex", "Reindex Apps", "btn sec sm", () => post("ui.reindex_apps", {}));
    const logsBtn = mkBtn("ws-open-logs", "Open Debug Logs", "btn sec sm", () => post("ui.open_logs", {}));
    row1.appendChild(reindexBtn);
    row1.appendChild(logsBtn);

    const row2 = document.createElement("div");
    row2.className = "two";
    const retBtn = mkBtn(
      "ws-reticles",
      `Reticles: ${currentSettings.show_reticles ? "ON" : "OFF"}`,
      "btn sec sm",
      (b) => {
        currentSettings.show_reticles = !currentSettings.show_reticles;
        b.textContent = `Reticles: ${currentSettings.show_reticles ? "ON" : "OFF"}`;
        post("ui.settings_changed", { show_reticles: currentSettings.show_reticles });
      }
    );
    const echoBtn = mkBtn(
      "ws-echo-gate",
      `Echo Gate: ${currentSettings.echo_gate ? "ON" : "OFF"}`,
      "btn sec sm",
      (b) => {
        currentSettings.echo_gate = !currentSettings.echo_gate;
        b.textContent = `Echo Gate: ${currentSettings.echo_gate ? "ON" : "OFF"}`;
        post("ui.settings_changed", { echo_gate: currentSettings.echo_gate });
      }
    );
    row2.appendChild(retBtn);
    row2.appendChild(echoBtn);

    const quitBtn = mkBtn("ws-quit", "Quit WinSkydive", "btn sec sm", () => post("ui.quit", {}));
    quitBtn.style.color = "var(--color-stop)";

    panel.appendChild(row1);
    panel.appendChild(row2);
    panel.appendChild(quitBtn);
    settings.appendChild(panel);
  }

  // Apply Windows corner radius class matching Opensky's `.win` override
  document.addEventListener("DOMContentLoaded", () => {
    document.documentElement.classList.add("win");
    // Track clicks on core Opensky pill buttons for unified debug telemetry
    for (const id of ["go", "stop", "gear", "carry"]) {
      const btn = document.getElementById(id);
      if (btn) {
        btn.addEventListener("click", () => post("ui.button_click", { button: `pill-${id}` }), true);
      }
    }
    const settingsEl = document.getElementById("settings");
    if (settingsEl && window.MutationObserver) {
      new MutationObserver(() => enhanceSettingsPanel()).observe(settingsEl, {
        attributes: true,
        childList: true,
        attributeFilter: ["hidden"],
      });
    }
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
