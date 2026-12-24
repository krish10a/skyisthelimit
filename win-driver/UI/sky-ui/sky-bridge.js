// WinSkydive WebView2 Preload Bridge for Sky is the Limit's exact renderer UI
// Emulates Sky is the Limit's app/preload.js `window.sky` IPC contract over WebView2 postMessage.
(() => {
  if (window.__WINSKYDIVE_BRIDGE_READY__) return;
  window.__WINSKYDIVE_BRIDGE_READY__ = true;

  const STORAGE_KEY = "winskydive.ui.prefs.v1";
  const VALID_PRESETS = new Set(["frosted-dark", "crystal-light", "midnight-prism"]);
  const listeners = { ui: [], mark: [], clear: [] };
  let invokeSeq = 1;
  const pendingInvokes = new Map();
  let lastTraceId = null;

  const clamp = (v, min, max, fallback) => {
    const n = Number(v);
    if (!Number.isFinite(n)) return fallback;
    return Math.min(max, Math.max(min, n));
  };

  const defaultSettings = {
    voice: true,
    configured: true,
    setup: false,
    connected: true,
    model: "Sky is the Limit · gemini-live-1",
    provider: "gemini",
    hears: "ai",
    reviewMode: "matters",
    version: "2.5.0-dev",
    preferences: "",
    show: "bar",
    voice_mode: "wake_standby",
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
    languages: [
      { id: "auto", label: "Automatic", native: "Automatic" },
      { id: "en", label: "English", native: "English" },
    ],
    credentials: {},
    autoStart: false,
    sound: true,
    providers: [],
    models: ["Sky is the Limit · gemini-live-1", "gemini-3.5-flash-lite"],
    voices: [],
    permissions: {
      input: "ready",
      screen: "ready",
      mic: "ready",
    },
    glassPreset: "frosted-dark",
    glassOpacity: 0.56,
    glassBlur: 24,
    waveGlow: true,
  };

  function normalizeSettings(raw) {
    const merged = { ...defaultSettings, ...(raw && typeof raw === "object" ? raw : {}) };
    if (!Array.isArray(merged.languages) || merged.languages.length === 0) {
      merged.languages = [...defaultSettings.languages];
    }
    if (!merged.credentials || typeof merged.credentials !== "object") {
      merged.credentials = {};
    }
    if (!Array.isArray(merged.shortcutKeys) || merged.shortcutKeys.length === 0) {
      merged.shortcutKeys = [...defaultSettings.shortcutKeys];
    }
    if (!merged.permissions || typeof merged.permissions !== "object") {
      merged.permissions = { ...defaultSettings.permissions };
    }
    merged.glassPreset = VALID_PRESETS.has(merged.glassPreset) ? merged.glassPreset : "frosted-dark";
    merged.glassOpacity = Number(clamp(merged.glassOpacity, 0.30, 0.85, 0.56).toFixed(2));
    merged.glassBlur = Math.round(clamp(merged.glassBlur, 8, 36, 24));
    merged.waveGlow = merged.waveGlow !== false;
    return merged;
  }

  function loadPersistedPrefs() {
    try {
      const raw = window.localStorage?.getItem(STORAGE_KEY);
      if (!raw) return {};
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch {
      return {};
    }
  }

  function savePersistedPrefs(settings) {
    try {
      const payload = {
        glassPreset: settings.glassPreset,
        glassOpacity: settings.glassOpacity,
        glassBlur: settings.glassBlur,
        waveGlow: !!settings.waveGlow,
        show_reticles: !!settings.show_reticles,
        echo_gate: !!settings.echo_gate,
        voice_mode: settings.voice_mode,
        language: settings.language,
        reviewMode: settings.reviewMode,
        show: settings.show,
        preferences: settings.preferences,
        shortcutKeys: Array.isArray(settings.shortcutKeys) ? settings.shortcutKeys : ["Ctrl", "Space"],
      };
      window.localStorage?.setItem(STORAGE_KEY, JSON.stringify(payload));
    } catch {
      // Ignore storage quota/availability errors
    }
  }

  let currentSettings = normalizeSettings(loadPersistedPrefs());

  function applyGlassTokens(settings = currentSettings) {
    const root = document.documentElement;
    if (!root) return;
    const preset = VALID_PRESETS.has(settings.glassPreset) ? settings.glassPreset : "frosted-dark";
    const opacity = clamp(settings.glassOpacity, 0.30, 0.85, 0.56);
    const blur = Math.round(clamp(settings.glassBlur, 8, 36, 24));
    const glow = settings.waveGlow === false ? "0" : "1";

    root.setAttribute("data-glass-preset", preset);
    root.style.setProperty("--glass-opacity", opacity.toFixed(2));
    root.style.setProperty("--glass-blur", `${blur}px`);
    root.style.setProperty("--glass-glow", glow);
  }

  // Apply glass tokens immediately so reload never flashes unstyled defaults.
  applyGlassTokens(currentSettings);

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
      const enriched =
        lastTraceId && payload && typeof payload === "object" && !("trace_id" in payload)
          ? { ...payload, trace_id: lastTraceId }
          : payload;
      window.chrome.webview.postMessage(JSON.stringify({ type, payload: enriched }));
    }
  }

  function emit(channel, ...args) {
    const list = listeners[channel] || [];
    for (const fn of list) {
      try {
        fn(...args);
      } catch (err) {
        console.error("[skyisthelimit-bridge] listener error", channel, err);
      }
    }
  }

  // High-frequency CPU-only audio metering sink (never logs to console or window.sky)
  window.__skyAudioFrame = (frame) => {
    if (!frame || typeof frame !== "object") return;
    const rawLevel = Number(frame.level);
    const level = Number.isFinite(rawLevel) ? Math.max(0, Math.min(1, rawLevel)) : 0;
    const rawPeak = Number(frame.peak);
    const peak = Number.isFinite(rawPeak) ? Math.max(0, Math.min(1, rawPeak)) : level;
    const rawBands = Array.isArray(frame.bands) ? frame.bands : null;
    const bands = new Array(8);
    for (let i = 0; i < 8; i++) {
      const b = rawBands ? Number(rawBands[i]) : level;
      bands[i] = Number.isFinite(b) ? Math.max(0, Math.min(1, b)) : 0;
    }
    const normalized = {
      type: "ui.audio_level",
      source: typeof frame.source === "string" && frame.source ? frame.source : "mic",
      level,
      peak,
      bands,
      speaking: typeof frame.speaking === "boolean" ? frame.speaking : level > 0.02,
      ts_ms: Number.isFinite(Number(frame.ts_ms)) ? Number(frame.ts_ms) : Date.now(),
    };
    if (window.__skyisthelimitWave && typeof window.__skyisthelimitWave.setFrame === "function") {
      window.__skyisthelimitWave.setFrame(normalized);
    }
  };

  // Listen to native WebView2 PostWebMessageAsJson frames
  if (window.chrome && window.chrome.webview && typeof window.chrome.webview.addEventListener === "function") {
    window.chrome.webview.addEventListener("message", (e) => {
      let msg = e?.data;
      if (typeof msg === "string") {
        try {
          msg = JSON.parse(msg);
        } catch {
          return;
        }
      }
      if (!msg || typeof msg !== "object") return;
      if (msg.type === "ui.audio_level") {
        window.__skyAudioFrame(msg);
      }
    });
  }

  window.sky = {
    on(name, fn) {
      if (listeners[name]) listeners[name].push(fn);
    },
    send(name, ...args) {
      switch (name) {
        case "resize":
          post("window.resize", { width: Number(args[0] || 340), height: Number(args[1] || 42) });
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
        case "memory.clear":
          post("memory.clear", args[0] || {});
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
          if (key) {
            currentSettings = normalizeSettings({ ...currentSettings, [key]: val });
            applyGlassTokens(currentSettings);
            savePersistedPrefs(currentSettings);
            post("ui.settings_changed", { key, value: currentSettings[key], ...currentSettings });
          }
          resolve({ ...currentSettings });
          return;
        }
        if (name === "voice") {
          post("ui.voice_toggle", { source: "button", automatic: !!args[0] });
          // Return null so Sky is the Limit's bar.js does NOT grab a second duplicate mic stream.
          resolve(null);
          return;
        }
        if (name === "models") {
          resolve([...currentSettings.models]);
          return;
        }
        if (name === "connect") {
          resolve({ ok: true, connected: true });
          return;
        }
        if (name === "permissions" || name === "testAccess") {
          resolve({ ...currentSettings.permissions });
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

  // Render Sky is the Limit's exact Tier 2 confirmation card inline inside #sheet
  function renderReviewSheet(data) {
    const sheet = document.getElementById("sheet");
    const bar = document.getElementById("bar");
    if (!sheet || !bar) return;

    sheet.replaceChildren();
    sheet.dataset.kind = "review";
    bar.dataset.state = "review";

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
      post("ui.button_click", { button: "review-cancel" });
      hideReviewSheet();
      window.sky.send("next", "cancel");
    };

    const allowBtn = document.createElement("button");
    allowBtn.type = "button";
    allowBtn.className = "btn pri";
    allowBtn.textContent = "Allow once";
    allowBtn.onclick = () => {
      post("ui.button_click", { button: "review-allow" });
      hideReviewSheet();
      window.sky.send("next", "allow");
    };

    row.appendChild(cancelBtn);
    row.appendChild(allowBtn);
    sheet.appendChild(row);
    sheet.hidden = false;
    bar.style.width = "380px";
    requestAnimationFrame(() => {
      const targetH = Math.max(42, bar.offsetHeight || 160);
      window.sky.send("resize", 380, targetH);
    });
  }

  function hideReviewSheet() {
    const sheet = document.getElementById("sheet");
    const bar = document.getElementById("bar");
    if (!sheet || sheet.dataset.kind !== "review") return;
    sheet.hidden = true;
    sheet.dataset.kind = "";
    sheet.replaceChildren();
    if (bar && bar.dataset.state === "review") {
      bar.dataset.state = "idle";
    }
    window.sky.send("resize", 340, 42);
  }

  // Called from C# PillWindow via ExecuteScriptAsync
  window.__winSkydiveReceive = (msg) => {
    if (!msg || typeof msg !== "object") return;
    if (msg.trace_id) lastTraceId = String(msg.trace_id);
    if (msg.data && typeof msg.data === "object" && msg.data.trace_id) {
      lastTraceId = String(msg.data.trace_id);
    }

    if (msg.channel === "invoke_reply" && pendingInvokes.has(msg.id)) {
      const res = pendingInvokes.get(msg.id);
      pendingInvokes.delete(msg.id);
      res(msg.value);
      return;
    }
    if (msg.channel === "ui" && msg.name === "settings_sync" && msg.data) {
      currentSettings = normalizeSettings({ ...currentSettings, ...msg.data });
      applyGlassTokens(currentSettings);
      savePersistedPrefs(currentSettings);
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

  // Wire real WinSkydive action bar inside Sky is the Limit's #settings sheet and hide dead Electron-only rows.
  function enhanceSettingsPanel() {
    const settings = document.getElementById("settings");
    const bar = document.getElementById("bar");
    if (!settings || settings.hidden || settings.querySelector("#ws-actions-panel")) return;
    if (bar && bar.classList.contains("paged")) return;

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
        savePersistedPrefs(currentSettings);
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
        savePersistedPrefs(currentSettings);
        post("ui.settings_changed", { echo_gate: currentSettings.echo_gate });
      }
    );
    row2.appendChild(retBtn);
    row2.appendChild(echoBtn);

    const quitBtn = mkBtn("ws-quit", "Quit Sky is the Limit", "btn sec sm", () => post("ui.quit", {}));
    quitBtn.style.color = "var(--color-stop)";

    panel.appendChild(row1);
    panel.appendChild(row2);
    panel.appendChild(quitBtn);
    settings.appendChild(panel);
  }

  // Synchronous inspection seam for offline UI verification (`verify_ui.py`)
  window.__skyInspect = () => {
    const bar = document.getElementById("bar");
    const waveEl = document.getElementById("wave");
    const sheetEl = document.getElementById("sheet");
    const settingsEl = document.getElementById("settings");
    const rootStyle = getComputedStyle(document.documentElement);
    const barStyle = bar ? getComputedStyle(bar) : null;
    const waveStyle = waveEl ? getComputedStyle(waveEl) : null;
    const barRect = bar ? bar.getBoundingClientRect() : { width: 0, height: 0 };
    const waveRect = waveEl ? waveEl.getBoundingClientRect() : { width: 0, height: 0 };
    const w = window.__skyisthelimitWave;
    const state = bar?.dataset?.state || "idle";

    return {
      state,
      bar: {
        width: Math.round(barRect.width),
        height: Math.round(barRect.height),
        visible: Boolean(bar && !bar.hidden && barRect.width > 0 && barRect.height > 0),
        hidden: Boolean(!bar || bar.hidden),
        classes: bar ? [...bar.classList] : [],
        state,
      },
      wave: {
        hidden: Boolean(!waveEl || waveEl.hidden),
        width: Math.round(waveRect.width),
        height: Math.round(waveRect.height),
        active: Boolean(w && w.active && w.frame),
        frameCount: Number(w?.frameCount || 0),
        level: Number((w?.level ?? 0).toFixed(4)),
        peak: Number((w?.peak ?? 0).toFixed(4)),
        bands: w?.bands ? Array.from(w.bands, (v) => Number(v.toFixed(4))) : [0, 0, 0, 0, 0, 0, 0, 0],
        source: String(w?.source || "idle"),
        colorPrimary: (waveStyle?.getPropertyValue("--wave-color-primary") || waveStyle?.getPropertyValue("--color-text") || "").trim(),
        colorSecondary: (waveStyle?.getPropertyValue("--wave-color-secondary") || waveStyle?.getPropertyValue("--color-ice") || "").trim(),
        glow: (waveStyle?.getPropertyValue("--wave-glow") || waveStyle?.getPropertyValue("--color-glow") || "").trim(),
      },
      glass: {
        preset: document.documentElement.getAttribute("data-glass-preset") || currentSettings.glassPreset,
        opacity: Number(parseFloat(rootStyle.getPropertyValue("--glass-opacity")) || currentSettings.glassOpacity),
        blur: (rootStyle.getPropertyValue("--glass-blur") || `${currentSettings.glassBlur}px`).trim(),
        glow: rootStyle.getPropertyValue("--glass-glow").trim() !== "0",
        backdropFilter: barStyle ? (barStyle.backdropFilter || barStyle.webkitBackdropFilter || "none") : "none",
        backgroundImage: barStyle ? (barStyle.backgroundImage || "none") : "none",
        boxShadow: barStyle ? (barStyle.boxShadow || "none") : "none",
        borderRadius: barStyle ? (barStyle.borderRadius || "0px") : "0px",
      },
      settings: {
        open: Boolean(settingsEl && !settingsEl.hidden),
        page: window.__skyisthelimitSettings?.getPage?.() || "",
        glassPreset: currentSettings.glassPreset,
        glassOpacity: currentSettings.glassOpacity,
        glassBlur: currentSettings.glassBlur,
        waveGlow: Boolean(currentSettings.waveGlow),
        shortcutKeys: Array.isArray(currentSettings.shortcutKeys) ? [...currentSettings.shortcutKeys] : [],
      },
      review: {
        visible: Boolean(sheetEl && !sheetEl.hidden && sheetEl.dataset.kind === "review"),
        kind: sheetEl && !sheetEl.hidden ? (sheetEl.dataset.kind || "") : "",
      },
    };
  };

  // Synchronous test action seam for offline UI verification (`verify_ui.py`)
  window.__skyTestAction = (action, params = {}) => {
    switch (action) {
      case "open_settings": {
        const targetPage = params?.page || "main";
        if (window.__skyisthelimitSettings?.open) {
          window.__skyisthelimitSettings.open(targetPage);
        } else if (typeof window.openSettings === "function") {
          window.openSettings(targetPage);
        }
        enhanceSettingsPanel();
        return {
          ok: true,
          action,
          open: !document.getElementById("settings")?.hidden,
          page: window.__skyisthelimitSettings?.getPage?.() || targetPage,
        };
      }
      case "close_settings": {
        if (window.__skyisthelimitSettings?.close) {
          window.__skyisthelimitSettings.close();
        } else if (typeof window.closeSettings === "function") {
          window.closeSettings();
        }
        return {
          ok: true,
          action,
          open: !document.getElementById("settings")?.hidden,
        };
      }
      case "set_glass": {
        const patch = {};
        const p = params || {};
        if (p.glassPreset !== undefined) patch.glassPreset = p.glassPreset;
        else if (p.preset !== undefined) patch.glassPreset = p.preset;
        if (p.glassOpacity !== undefined) patch.glassOpacity = p.glassOpacity;
        else if (p.opacity !== undefined) patch.glassOpacity = p.opacity;
        if (p.glassBlur !== undefined) patch.glassBlur = p.glassBlur;
        else if (p.blur !== undefined) patch.glassBlur = p.blur;
        if (p.waveGlow !== undefined) patch.waveGlow = p.waveGlow;
        else if (p.glow !== undefined) patch.waveGlow = p.glow;

        currentSettings = normalizeSettings({ ...currentSettings, ...patch });
        applyGlassTokens(currentSettings);
        savePersistedPrefs(currentSettings);
        post("ui.settings_changed", {
          glassPreset: currentSettings.glassPreset,
          glassOpacity: currentSettings.glassOpacity,
          glassBlur: currentSettings.glassBlur,
          waveGlow: currentSettings.waveGlow,
        });
        emit("ui", "prefs", { ...currentSettings });
        enhanceSettingsPanel();
        return {
          ok: true,
          action,
          glassPreset: currentSettings.glassPreset,
          glassOpacity: currentSettings.glassOpacity,
          glassBlur: currentSettings.glassBlur,
          waveGlow: currentSettings.waveGlow,
        };
      }
      case "get_settings":
        return { ok: true, action, settings: { ...currentSettings } };
      default:
        return { ok: false, action: String(action || ""), error: "unknown_action" };
    }
  };

  window.__skyisthelimitBridgeInternal = {
    applyGlassTokens,
    enhanceSettingsPanel,
    savePersistedPrefs,
  };

  // Apply Windows corner radius class matching Sky is the Limit's `.win` override
  document.addEventListener("DOMContentLoaded", () => {
    document.documentElement.classList.add("win");
    applyGlassTokens(currentSettings);

    // Track clicks on core Sky is the Limit pill buttons for unified debug telemetry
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
    // Native Win32 dragging on the Sky is the Limit icon handle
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
