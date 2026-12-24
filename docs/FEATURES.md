# Features Overview

- **Voice Interaction:** Local CPU `"Hey Sky"` wake-word standby (`Silero VAD` + `sherpa-onnx` Moonshine Tiny), instant cached `yes_sir.wav` acknowledgment, live `gemini-live-1` full-duplex voice, and automatic `1011` quota circuit breaker with local voice fallback.
- **60 FPS Audio-Reactive UI:** Liquid Frosted Glassmorphism pill rendered via `WebView2CompositionControl` with 3 live presets (`frosted-dark`, `crystal-light`, `midnight-prism`), 8-band FFT `AudioMeter` (`audio_meter.py`), and zero-log coalescing bridge.
- **Screen Understanding & OCR:** 3-tier screen capture (`dxgi` → zero-border `gdi_fallback` when Win11 WGC borderless isn't active), native WinRT `Windows.Media.Ocr` (zero external OCR dependencies), and privacy-redacted frame gating.
- **Native Windows UI Automation:** Persistent COM UIA3 worker (`UiaWorker.cs`) with `max_nodes=250`, `max_depth=12`, `state_id`-keyed `ref_id` caching, and automatic physical-click fallback on no-op Electron/WebView2 controls.
- **Mouse & Keyboard Control:** `PerMonitorV2` DPI-exact `SendInput` tagged with `dwExtraInfo = 0x41474E54`, human-interrupt hooks, `1000 ms` post-approval grace window, and double-`Esc` emergency abort.
- **Browser Automation:** Chrome/Edge Manifest V3 extension (`:18790`) with Shadow-DOM `#refs`, SPA `wait_ready`, rich-editor typing, `action="focus"`, plus optional background HTTP/text fetcher (`browser_bg_fetch`).
- **Persistent Async PowerShell:** Warm PowerShell session (`persistent_shell.py`) preserving `cwd` and environment across calls with `CREATE_NO_WINDOW`, `shell_start`, `shell_poll`, and `shell_cancel`.
- **Memory & Declarative Skills:** Privacy-scrubbed local SQLite `ProceduralStore` (`%LOCALAPPDATA%\WinSkydive\memory.db`) and trigger-matched `SKILL.md` bundles (`dev-workspace-setup`, `repo-audit`, `web-research-brief`, `file-organizer`).
- **Windows Settings Fast Path:** Direct `ms-settings:*` launcher (`win_settings_open`) exposed in Gear 1 Live tool declarations.
