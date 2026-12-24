# Architecture

**Sky is the Limit** splits native OS execution, AI orchestration, and browser control across three strict loopback-only boundaries.

## Components

| Component | Stack | Port | Responsibility |
| --- | --- | --- | --- |
| **Sky UI** (`win-driver/UI/sky-ui/`) | WebView2CompositionControl (HTML/CSS/JS) | In-process | Floating Liquid Frosted Glassmorphism pill, 60 FPS audio-reactive multi-wave canvas, inline Tier-2 review card, live theme & settings drawer. |
| **WinDriver** (`win-driver/`) | C# `.NET 9` (`WinExe`) + WPF | `ws://127.0.0.1:18789` | `PerMonitorV2` DPI, `AppIndexer`, Explorer medium-integrity launching, 3-stage `app.close`, COM UIA3 snapshots (`UiaWorker`), native WinRT OCR (`OcrWorker`), zero-border screen capture (`DxgiCapture`), tagged `SendInput` (`0x41474E54`), human-interrupt hooks, `OverlayWindow`. |
| **agent-core** (`agent-core/`) | Python 3.14 (`asyncio`) | Client + `:18790` host | CPU `Silero VAD` + `Moonshine Tiny` wake/STT (`"Hey Sky"`), `AudioMeter` (8-band FFT), Gear 0 `LocalRouter`, Gear 1 `gemini-live-1` Live session, Gear 2 `PlannerStateMachine` + `Assessor`, `ProviderRouter`, `PersistentShell`, `Guardrails`, SQLite `ProceduralStore`, `skill_loader`. |
| **browser-ext** (`browser-ext/`) | Chrome/Edge/Brave Manifest V3 | Connects to `:18790` | Privacy-domain blocking, Shadow-DOM-aware `#refs` snapshots, SPA `wait_ready`, rich-editor typing (`contenteditable`/Quill), `action="focus"`, `trace_id` echo. |

## Localhost Security Boundary

All WebSocket servers bind strictly to `127.0.0.1` (never `0.0.0.0`). High-frequency `ui.audio_level` frames use a zero-log coalescing fast path in `WinDriver` so audio metering never bloats `trace.jsonl` or `windriver.log`.

## Gear Routing

- **Gear 0 (LocalRouter, `< 250 ms`, 0 LLM calls):** Single-intent app launch/focus, close, media/volume, window/tab listing, inline `"Hey Sky, open <app>"`.
- **Gear 1 (Gemini Live, `v1beta`, `MINIMAL`):** Always-responsive full-duplex voice + screen turns with `NON_BLOCKING` parallel tool calls and `SILENT` / `INTERRUPT` / `WHEN_IDLE` response scheduling.
- **Gear 2 (PlannerStateMachine):** Multi-step goals with `ProviderRouter` failover, speculative `actions[]` batching, `in_flight` trace reconciliation, and evidence-gated `Assessor` checks.
