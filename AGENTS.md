# WinSkydive — Agent & Workspace Invariants (`AGENTS.md`)

> Single source of truth for architectural boundaries, IPC contracts, Windows invariants, and Gemini Live SDK rules.

## 1. Repository Layout & Ownership Boundaries

Root: `c:\Users\ASUS\Desktop\skyisthelimit\`

| Folder | Stack | Owner Responsibility | Explicit Non-Goals (M1) |
| --- | --- | --- | --- |
| `win-driver/` | C# (`.NET 9`) + WPF | Headless native daemon, `PerMonitorV2` DPI, `Get-StartApps` UWP/Win32 cache, Explorer medium-integrity launching, reliable foreground focus, localhost WS server (`:18789`), `Themes/Theme.xaml` tokens | No full WPF pill UI animations (M2), no DXGI capture (M2/M3), no full UIA tree walker (M3) |
| `browser-ext/` | Chrome/Edge/Brave Manifest V3 | Local WS client (`:18790`), MV3 keepalive (`ping` + `chrome.alarms`), privacy domain blocking, Shadow-DOM-aware interactive DOM snapshot (`#refs`), SPA `wait_ready`, rich-editor typing (`contenteditable`/Quill) | No browser launch flags, no remote telemetry, no credential autofill |
| `agent-core/` | Python 3.11+ (`asyncio`) | Gear 0 deterministic local router (<250 ms), 3-tier safety guardrails, unified tool executors, Gear 1 `gemini-live-1` WS session, IPC bridges, CLI + latency telemetry | No local LLMs/VLMs on RTX 2050, no `sherpa-onnx` voice pipeline (M4), no OpenRouter pixel grounder (M3) |
| `docs/` | Markdown | Extracted design specs (`OPENSKY_UI_SPEC.md`) | — |
| `scripts/` | PowerShell / Python | Dev startup (`dev_up.ps1`) and automated Milestone 1 verification (`verify_m1.py`) | — |

## 2. Hardware & Resource Limits (Strict)

- **Target:** Windows 11, 16 GB RAM, NVIDIA RTX 2050 (4 GB VRAM).
- **Budget:** Total local footprint `< 800 MB RAM` and `< 300 MB VRAM`.
- Never load local LLMs/VLMs onto the RTX 2050 in Milestone 1.

## 3. Locked Localhost JSON-RPC WebSocket Contracts

Both sockets bind **strictly to `127.0.0.1`** (never `0.0.0.0`).

- **WinDriver Server:** `ws://127.0.0.1:18789` (hosted by `win-driver/Core/WsServer.cs`, consumed by `agent-core/ipc/windriver_client.py`)
- **Browser Extension Bridge:** `ws://127.0.0.1:18790` (hosted by `agent-core/ipc/browser_server.py`, connected by `browser-ext/background.js`)

### Message Envelopes
```json
// Request
{ "id": "req_01", "method": "app.launch_or_focus", "params": { "query": "whatsapp" } }

// Response
{ "id": "req_01", "ok": true, "result": { "status": "focused", "hwnd": 123456 }, "error": null }

// Push Event
{ "event": "driver.ready", "data": { "elevated": false, "dpi_mode": "PerMonitorV2", "indexed_apps": 142 } }
```

### WinDriver M1 + M2 Methods (`:18789`)
- `system.ping` → `{ status, elevated, dpi_mode, indexed_apps }`
- `app.list` → `{ apps: [...], windows: [...] }`
- `app.reindex` → refreshes `%LOCALAPPDATA%\WinSkydive\apps_cache.json`
- `app.launch_or_focus` (`{ query }`) → `{ status: "focused"|"launched", hwnd, title, process, app_id, elapsed_ms }`
- `app.close` (`{ query, force?, close_all? }`) → 3-stage verified closer (`WM_CLOSE` → save-dialog guard `prompt_blocked` → real UWP child PID close); hard-protects `WinDriver`, shell desktop/taskbar, and system procs
- `window.list` → live non-cloaked visible top-level windows
- `window.focus` (`{ hwnd }` or `{ query }`) → focuses window reliably
- `window.close` (`{ hwnd?, force? }`) → closes a specific top-level window (or foreground if omitted)
- `window.get_foreground` → `{ hwnd, title, process, pid }`
- `uia.snapshot` (`{ hwnd?, max_nodes?, max_controls?, timeout_ms? }`) → `{ snapshot_id, hwnd, process, title, elapsed_ms, truncated, nodes_visited, controls: [...] }`
- `uia.act` (`{ snapshot_id, ref, action, text?, enter?, allow_focus_type? }`) → `{ ok, status, method_used, error?, rect?, elapsed_ms }`
- `screen.wait_settle` (`{ timeout_ms?, quiet_ms?, min_change? }`) → `{ changed, frames_seen, elapsed_ms, backend }`
- `screen.capture_state` (`{ max_width?, quality?, include_image? }`) → `{ hwnd, process, title, screen_hash, backend, redacted, jpeg_b64? }`
- `ui.set_state` (`{ state, status_text?, gear? }`) → updates WPF `PillWindow`
- `ui.show_review` (`{ review_id, summary, detail?, tier }`) → opens Tier 2 `Allow once / Cancel` review sheet
- `ui.hide_review` (`{ review_id? }`) → closes Tier 2 review sheet

### WinDriver M3 Methods (`:18789`)
- `ocr.scan` (`{ hwnd? }`) → `{ ok, redacted, hwnd, process, elapsed_ms, capture_rect, lines }`
- `ocr.find_text` (`{ query, hwnd?, exact? }`) → `{ ok, redacted, query, elapsed_ms, matches: [{ text, score, cx, cy, rect }] }`
- `input.set_watch_mode` (`{ enabled }`) → `{ watch_mode }`
- `input.click_phys` (`{ x, y, button?, expected_hwnd?, show_reticle? }`) → `{ ok, action, error?, phys_x, phys_y, elapsed_ms }`
- `input.click_norm` (`{ x, y, capture_rect?, button?, expected_hwnd?, show_reticle? }`) → `{ ok, action, error?, phys_x, phys_y, elapsed_ms }`
- `input.type_text` (`{ text, enter?, expected_hwnd? }`) → Unicode `KEYEVENTF_UNICODE` `SendInput` (clipboard-safe)
- `input.key_combo` (`{ keys }`) → tagged `SendInput`
- `input.scroll` (`{ delta, x?, y? }`) → tagged `SendInput`
- `overlay.show_target` (`{ x, y, label? }`) → Electric Cyan click-through reticle (`WS_EX_NOACTIVATE`)
- `overlay.show_badges` (`{ badges: [{ label, x, y }] }`) → Guide-mode floating `#1`, `#2` pills
- `overlay.clear` → clears overlay visuals

### WinDriver M4 + M5 Methods (`:18789`)
- `screen.start_stream` (`{ max_fps?, max_width?, quality? }`) → `{ streaming, max_fps, max_width, quality }`
- `screen.stop_stream` (`{}`) → `{ streaming: false }`
- `ui.set_voice_level` (`{ rms, partial_text?, mode? }`) → drives Pill waveform bars
- `ui.update_status` (`{ browser_connected, voice_ready, voice_mode, live_active, show_reticles, echo_gate }`) → updates Settings Drawer badges
- `system.media` (`{ action: "play_pause"|"next"|"prev"|"stop"|"mute"|"volume_up"|"volume_down", steps? }`) → tagged `SendInput` (`AGENT_INPUT_TAG`)
- `system.clipboard_get` (`{ max_chars? }`) → `{ ok, redacted, text, truncated, length }` (Privacy Shield gated)
- `system.clipboard_set` (`{ text }`) → sets clipboard on WPF STA dispatcher

### WinDriver Push Events (`:18789` → AgentCore)
- `driver.ready` → `{ status, elevated, dpi_mode, indexed_apps }`
- `driver.log` → `{ level, event, category?, message }` (forwarded from rotating `%LOCALAPPDATA%\WinSkydive\logs\windriver.log`)
- `ui.command` → `{ text }`
- `ui.button_click` → `{ button, ... }` (button click telemetry)
- `ui.review_decision` → `{ review_id, approved }`
- `ui.voice_toggle` → `{ source: "button" | "hotkey" | "tray" }`
- `ui.settings_changed` → `{ voice_mode?, show_reticles?, echo_gate? }`
- `screen.frame` → `{ redacted, hwnd, process, title, capture_rect, screen_hash, jpeg_b64? }`
- `user.interrupt` → `{ reason: "mouse_moved" | "keyboard_input" }`
- `user.abort` → `{ source: "hotkey_escape" | "ui_cancel" | "double_escape" }`

### WinDriver TFM & Dependencies
- TargetFramework: `net9.0-windows10.0.19041.0` (native WinRT `Windows.Media.Ocr` + `Windows.Graphics.Imaging`, zero OCR NuGet deps)
- `Interop.UIAutomationClient` (`10.19041.0`)
- `Vortice.Direct3D11` (`3.9.0`)
- `Vortice.DXGI` (`3.9.0`)

### Browser Extension M1 Methods (`:18790`)
- `browser.ping` → `{ version, active_tab }`
- `browser.list_tabs` → `[{ tab_id, window_id, title, url, active }]`
- `browser.open_tab` (`{ url, active?, reuse_if_open?, wait_for_load? }`) → `{ tab_id, url, title, loaded }`
- `browser.focus_tab` (`{ tab_id }` or `{ query }`)
- `browser.dom_snapshot` (`{ tab_id?, max_elements? }`) → compact interactive element list with sequential integer `#refs`
- `browser.act` (`{ tab_id?, ref?, selector?, action: "click"|"type"|"press_enter"|"wait_ready", text?, enter?, timeout_ms? }`)

## 4. Mandatory Windows Invariants

1. **DPI Awareness:** `win-driver/app.manifest` MUST declare `PerMonitorV2` (`<dpiAware>true/pm</dpiAware>` + `<dpiAwareness>PerMonitorV2</dpiAwareness>`).
2. **Medium-Integrity App Launching:** Never spawn user apps directly via `Process.Start` from an elevated daemon. If `WinDriver` is running elevated, delegate launch through the Desktop Shell (`IShellDispatch2.ShellExecute` / explorer shell) so Chrome, WhatsApp, and user apps inherit normal medium integrity.
3. **UWP / MSIX Discovery & Launch:** Enumerate all installed Win32 + UWP/MSIX apps via `Get-StartApps` (cached at `%LOCALAPPDATA%\WinSkydive\apps_cache.json`). Launch packaged apps via `explorer.exe shell:AppsFolder\<AppID>`.
4. **Cloaked Window Filtering:** Always check `DwmGetWindowAttribute(DWMWA_CLOAKED)` in `EnumWindows` so hidden virtual-desktop or suspended UWP windows are never treated as active.
5. **Foreground Lock Bypass:** Use `AllowSetForegroundWindow` / `AttachThreadInput` + `ShowWindow(SW_RESTORE)` (when iconic) + `BringWindowToTop` + `SetForegroundWindow` with guaranteed thread detach in `finally`.
6. **Synthetic Input Tag:** All injected Win32 input events MUST set `dwExtraInfo = 0x41474E54` (`"AGNT"`).
7. **`sherpa-onnx` C++ View Invariant:** Always copy `seg.samples` into a NumPy array (`np.array(seg.samples, dtype=np.float32, copy=True)`) **BEFORE** calling `vad.pop()`, or the buffer is invalidated to length `0`.
8. **No Coordinate Guessing / No Pywinauto:** Do NOT use `pyautogui`, `pywinauto`, or fixed `time.sleep(5)` hacks.

## 5. Mandatory Gemini Live SDK Invariants (`agent-core/brain/live_session.py`)

1. Package: `google-genai>=3.0.0`.
2. **Client API Version:** Pin `http_options={"api_version": "v1beta"}` on `genai.Client(...)` (omitting `v1beta` returns HTTP 404 on Live API).
3. **Model ID:** Default `"gemini-live-1"` (configurable via `.env` `GEMINI_LIVE_MODEL`).
4. **Thinking Level:** `types.ThinkingConfig(thinking_level="MINIMAL")` — **MUST be UPPERCASE `"MINIMAL"`** (lowercase triggers WS error `1007`; never pass `thinking_budget` or `XHIGH`).
5. **Modalities & Transcription:** `response_modalities=["AUDIO"]` + `output_audio_transcription=types.AudioTranscriptionConfig()`. In M1 CLI, print transcribed text and discard raw PCM bytes cleanly (M4 drop-in).
6. **Non-Blocking Tools:** Every `types.FunctionDeclaration` uses `behavior=types.Behavior.NON_BLOCKING`. Dispatch tool execution with `asyncio.create_task(...)` so the receive loop never blocks, and reply using `types.FunctionResponse(..., scheduling="WHEN_IDLE")`.
7. **GoAway Reconnect:** Handle `go_away` cleanly by closing and reconnecting the Live session.

## 6. Build & Test Commands

```powershell
# WinDriver (.NET 9 WPF — Debug & Release)
dotnet build win-driver/WinDriver.csproj -c Debug
dotnet build win-driver/WinDriver.csproj -c Release

# Python Environment & Unit Tests
uv venv agent-core/.venv
uv pip install --python agent-core/.venv/Scripts/python.exe -r agent-core/requirements.txt
agent-core/.venv/Scripts/pytest.exe agent-core/tests -v

# Live WinDriver Smoke Test
agent-core/.venv/Scripts/python.exe scripts/verify_m1.py --windriver-only

# Start Full Dev Stack
./scripts/dev_up.ps1
```
