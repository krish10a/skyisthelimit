# WinSkydive v1.0

Fast, Windows-native, hybrid AI desktop agent designed for **low RAM/VRAM laptops** (16 GB RAM, RTX 2050 4 GB VRAM untouched by local models).

## Architecture (3 Gears × 4 Action Rungs)

| Gear | Engine | Purpose | Cost / Latency |
| --- | --- | --- | --- |
| **Gear 0** | Local deterministic router + CPU `Silero VAD` / `sherpa-onnx` Moonshine Tiny | Single-intent app launches, URL shortcuts, window/tab introspection, $0 CPU voice | `$0` · `< 250 ms` |
| **Gear 1** | `gemini-live-1` (`v1beta`, `MINIMAL`, `NON_BLOCKING` tools) | Fast multi-step orchestration & continuous **Skydive Live** audio + change-gated screen streaming | Live WS |
| **Gear 2** | `gemini-3.8-flash` UFO² State Machine (`PLAN → ACT → WAIT_UI_SETTLE → VERIFY → RECOVER`) | Deep recovery, structured plans, and full rung escalation | On-demand |

### Action Rung Ladder
- **Rung 0 (OS):** `Get-StartApps` Win32 + UWP/MSIX cache (`%LOCALAPPDATA%\WinSkydive\apps_cache.json`) + `explorer.exe shell:AppsFolder\<AppID>` + Explorer medium-integrity delegation.
- **Rung 1 (Browser):** Chrome/Edge/Brave Manifest V3 extension (`ws://127.0.0.1:18790`) with Shadow-DOM `#refs` and rich-editor typing (`contenteditable` / Quill).
- **Rung 2 (UIA3):** Persistent COM `CUIAutomation8` worker (`uia.snapshot` / `uia.act`) with stale/drift guardrails and zero cursor hijacking.
- **Rung 2.5 (OCR):** Native Windows WinRT `Windows.Media.Ocr` (`ocr.scan` / `ocr.find_text`), `$0` local, Privacy Shield protected.
- **Rung 3 (Vision):** OpenRouter `qwen/qwen3-vl-8b-instruct` with automatic `gemini-3.8-flash` fallback + DPI-exact `SendInput` (`AGENT_INPUT_TAG = 0x41474E54`).

## Global Hotkeys
- **`Ctrl+Space`** *(fallback: `Alt+Space` → `Ctrl+Alt+Space`)* — Toggle floating pill
- **`Ctrl+Shift+Space`** *(fallback: `Alt+Shift+Space`)* — Toggle Voice (`Fast Local` or `Skydive Live`)
- **`Esc`** — Stop listening / abort active task (armed only while active)
- **Double `Esc` (≤ 450 ms)** or **mouse nudge (> 12 px)** — Instant physical interrupt & overlay clear

## Quick Start
1. **Copy env & add key:**
   ```powershell
   Copy-Item .env.example .env
   # Set GEMINI_API_KEY=... (optional: OPENROUTER_API_KEY=...)
   ```
2. **Download CPU voice models (one-time):**
   ```powershell
   agent-core\.venv\Scripts\python.exe scripts\download_voice_models.py
   ```
3. **Load Chrome Extension:**
   Open `chrome://extensions` → enable **Developer mode** → **Load unpacked** → select `browser-ext\`.
4. **Launch WinSkydive (Daily Driver):**
   - **Desktop shortcut (windowless):** double-click **`WinSkydive`** on your Desktop (re-create anytime via `.\scripts\create_shortcut.ps1`).
   - **Dev console:** run `.\scripts\dev_up.ps1`.
   - Clicking **Quit WinSkydive** in the Pill Settings Drawer or Tray icon cleanly stops **both** `WinDriver.exe` and `daemon.py` (`driver.shutdown`).
5. *(Optional)* **Admin-window control without UAC on boot:**
   Run `.\scripts\install_elevated_task.ps1` from an Administrator PowerShell prompt. (`ShellLauncher.cs` continues launching user apps as normal medium-integrity.)

### Key Defaults (`v2.0.0`)
- **UI:** Exact Sky is the Limit renderer HTML/CSS/SVG/JS hosted natively in WPF `WebView2CompositionControl` (`https://skyisthelimit.local/index.html`, zero Electron/Node).
- **Voice:** `VOICE_MODE_DEFAULT=live` + `ALWAYS_LIVE_ON_BOOT=true` — continuous full-duplex `gemini-live-1` audio with Hybrid VAD (`320 ms` pre-roll + instant `audio_stream_end=True`, zero silence bytes sent), `session_resumption`, `context_window_compression`, and pure-numpy 80 Hz high-pass + soft AGC DSP.
- `GROUNDER_PROVIDER=gemini` (`gemini-3.5-flash-lite` primary, optional NVIDIA fallback with 2-strike `300s` circuit breaker).
- `GEMINI_PLANNER_MODEL=gemini-3.5-flash-lite` (`~2.0s` structured planning).
