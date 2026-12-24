<p align="center">
  <img src="docs/assets/logo.png" width="112" alt="Sky is the Limit" />
</p>

<h1 align="center">Sky is the Limit</h1>

<p align="center">
  <strong>Remember, Sky is the Limit.</strong><br />
  Native Windows 11 voice-and-vision AI desktop copilot with Liquid Frosted Glassmorphism UI,<br />
  COM UI Automation, persistent async PowerShell, and a five-control safety pipeline.
</p>

<p align="center">
  <a href="#product-showcase">Showcase</a> ·
  <a href="#capabilities">Capabilities</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#safety-architecture">Safety</a> ·
  <a href="#getting-started">Getting Started</a> ·
  <a href="docs/DEVELOPMENT.md">Development</a>
</p>

<p align="center">
  <img alt="Windows 11" src="https://img.shields.io/badge/Windows-11-0F172A?style=flat-square&logo=windows&logoColor=38BDF8" />
  <img alt=".NET 9" src="https://img.shields.io/badge/.NET-9%20WinExe-0F172A?style=flat-square&logo=dotnet&logoColor=38BDF8" />
  <img alt="Python 3.14" src="https://img.shields.io/badge/Python-3.14-0F172A?style=flat-square&logo=python&logoColor=38BDF8" />
  <img alt="License Apache-2.0" src="https://img.shields.io/badge/License-Apache--2.0-0F172A?style=flat-square&color=0891B2" />
  <img alt="Tests 116 passed" src="https://img.shields.io/badge/Tests-116%20passing-0F172A?style=flat-square&color=059669" />
  <img alt="Eval 16/16" src="https://img.shields.io/badge/Eval-16%2F16%20PASS-0F172A?style=flat-square&color=059669" />
  <img alt="Lazy SoM 0 MB idle" src="https://img.shields.io/badge/Lazy%20SoM-0%20MB%20idle%20model%20alloc-0F172A?style=flat-square&color=0891B2" />
</p>

<p align="center">
  <img src="docs/assets/ui-hero.png" width="840" alt="Sky is the Limit floating pill with real-time cyan voice waveform" />
</p>

---

## Why Sky is the Limit

Most AI assistants live inside a browser tab and struggle with real desktop software. **Sky is the Limit** is built natively for Windows 11—combining a lightweight `.NET 9` (`WinExe`) system driver, an asynchronous Python orchestration core, a zero-flag Manifest V3 browser bridge, and a WebView2 Liquid Frosted Glassmorphism interface.

- **Zero terminal clutter:** Runs as a windowless desktop app (`WinExe` + `pythonw.exe`).
- **Real OS control:** Native COM UIA3, WinRT OCR, DPI-exact `SendInput` tagged `0x41474E54`, and direct `ms-settings:*` navigation.
- **CPU-first voice & audio:** Local `Silero VAD` + `sherpa-onnx` Moonshine Tiny wake standby (`"Hey Sky"`) and 60 FPS 8-band FFT waveforms. Lazy SoM Grounder — 0 MB idle model allocation.
- **Safety before side effects:** Five runtime controls spanning summon context, `state_id` freshness, single-use approval tokens, `in_flight` reconciliation, and evidence-gated verification.

---

## Product Showcase

All media below is captured directly from the live `WinDriver.exe` Release binary on Windows 11 using `PerMonitorV2` DPI bounds via [`scripts/record_readme_demos.py`](scripts/record_readme_demos.py).

### 1. Voice & Real-Time Waveform Experience
<p align="center">
  <img src="docs/assets/demo-1-voice-waves.gif" width="820" alt="Idle to listening to speaking waveform animation" />
</p>

<sub>Deterministic visual capture driven by `AudioMeter` frames (synthetic listening envelope + cached `yes_sir.wav` playback for speaking state).</sub>

### 2. Liquid Frosted Glassmorphism & Live Settings
<p align="center">
  <img src="docs/assets/demo-2-glass-themes.gif" width="680" alt="Settings drawer switching between frosted-dark, crystal-light, and midnight-prism themes" />
</p>

<sub>Live switching across `frosted-dark`, `crystal-light`, and `midnight-prism` presets with adjustable opacity, blur, wave glow, and native controls.</sub>

### 3. Tier-2 Approval & Execution Review
<p align="center">
  <img src="docs/assets/demo-3-safety-review.gif" width="760" alt="Tier-2 safety approval card preview" />
</p>

<sub>Preview of the inline approval card for a harmless `dotnet test` command. Approval mints a single-use SHA-256 token bound to exact tool arguments and live `state_id`.</sub>

---

## Capabilities

| Area | What It Actually Does |
| --- | --- |
| **Voice Interaction** | Local CPU `"Hey Sky"` wake-word standby (`Silero VAD` + `Moonshine Tiny`), instant cached `yes_sir.wav` acknowledgment, full-duplex `gemini-live-1` audio turns, and a `1011` quota circuit breaker with local voice fallback. |
| **Screen Understanding & OCR** | 3-tier screen capture (`dxgi` → zero-border `gdi_fallback` when Win11 WGC borderless isn't active), native WinRT `Windows.Media.Ocr` (no external OCR deps), and privacy-blacklisted redaction. |
| **Native Windows UIA3** | Persistent COM UIA3 worker with `max_nodes=250`, `max_depth=12`, `state_id`-keyed `ref_id` caching, and automatic DPI-exact physical-click fallback on no-op Electron/WebView2 controls. |
| **Input & Human Control** | `PerMonitorV2` DPI-exact `SendInput` tagged `dwExtraInfo = 0x41474E54`, low-level `WH_MOUSE_LL`/`WH_KEYBOARD_LL` human-interrupt hooks, `1000 ms` post-approval grace window, and double-`Esc` emergency abort. |
| **Browser Automation** | Manifest V3 extension (`:18790`) with Shadow-DOM-aware `#refs`, SPA `wait_ready`, rich-editor typing (`contenteditable`/Quill), `action="focus"`, privacy blocking, and optional background HTTP extraction (`browser_bg_fetch`). |
| **Planning & Verification** | Gear 0 deterministic `LocalRouter` (`< 250 ms`, 0 LLM calls), Gear 1 full-duplex Live session, and Gear 2 `PlannerStateMachine` with `ProviderRouter` failover, speculative batching, and evidence-gated `Assessor`. |
| **Persistent Async Shell** | Warm PowerShell session (`persistent_shell.py`) preserving `cwd` and environment across calls with `CREATE_NO_WINDOW`, `shell_start`, `shell_poll`, and `shell_cancel`. |
| **Memory & Skills** | Privacy-scrubbed local SQLite `ProceduralStore` (`%LOCALAPPDATA%\WinSkydive\memory.db`) and trigger-matched declarative `SKILL.md` bundles (`dev-workspace-setup`, `repo-audit`, `web-research-brief`, `file-organizer`). |

See [`docs/FEATURES.md`](docs/FEATURES.md) for the complete breakdown.

---

## Architecture

```mermaid
flowchart LR
    UI["Sky UI\nWebView2CompositionControl\nGlassmorphism + 60 FPS Waves"]
    WD["WinDriver (.NET 9 WinExe)\nws://127.0.0.1:18789\nUIA3 · WinRT OCR · Capture · SendInput"]
    AC["agent-core (Python 3.14 asyncio)\nVAD/STT · Router · Gemini Live\nPlanner · Shell · Memory · Guardrails"]
    EXT["browser-ext (Manifest V3)\nws://127.0.0.1:18790\nShadow DOM · Rich Editors"]

    UI <--> WD
    WD <--> AC
    AC <--> EXT
```

- **Sky UI** renders the floating pill, waveform canvas, inline Tier-2 review sheet, and Settings drawer inside `WebView2CompositionControl` with per-pixel alpha transparency.
- **WinDriver** executes privileged-free Windows OS primitives strictly over `127.0.0.1:18789`, using a zero-log coalescing fast path for `ui.audio_level`.
- **agent-core** routes single-intent commands locally (Gear 0), handles full-duplex voice/vision turns (Gear 1), and orchestrates multi-step verified workflows (Gear 2).
- **browser-ext** connects over `127.0.0.1:18790` with zero browser launch flags required.

Deep dive: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) · [`docs/SKY_UI_SPEC.md`](docs/SKY_UI_SPEC.md).

---

## Safety Architecture

Every sensitive operation passes through five concrete runtime controls:

```mermaid
flowchart LR
    C1["1. Summon Context\nZero-Clipboard UIA"] --> C2["2. state_id Guard\nSTALE_STATE Reject"]
    C2 --> C3["3. Exact-Call Token\nSHA-256 + Review Card"]
    C3 --> C4["4. in_flight Reconcile\nRead-Only state_get()"]
    C4 --> C5["5. Evidence Assessor\nObjective Check"]
```

1. **Summon Context:** Captures active foreground metadata and non-redacted selection without touching the clipboard; returns `redacted: true` for password/blocked windows.
2. **`state_id` Freshness Guard:** Hashes `hwnd | window_rect | dpi | uia_root_sig` and rejects mutating actions with `STALE_STATE` when focus or bounds drift.
3. **Exact-Call Approval Token:** Single-use `SHA-256(tool_name | canonical_json(args) | state_id)` token enforced on Tier-2 actions and destructive UIA verbs.
4. **`in_flight` Reconciliation:** Logs intent before dispatch; on transport errors (`1008`/timeout), records `uncertain` and performs a read-only `state_get()` check instead of blind replay.
5. **Evidence-Gated Assessor:** Verifies objective evidence (exit codes, file existence, `verified_effect`) before multi-step completion is accepted.

Full policy and action tiers: [`docs/SAFETY.md`](docs/SAFETY.md).

---

## Getting Started

### Prerequisites
- **Windows 11** (x64)
- **.NET 9 SDK**
- **Python 3.11+** (`3.14` verified on this machine) and **`uv`**
- *(Optional)* Chrome, Edge, or Brave for loading `browser-ext/`

### Developer Setup

```powershell
# 1. Python environment
uv venv agent-core\.venv
uv pip install --python agent-core\.venv\Scripts\python.exe -r agent-core\requirements.txt
uv pip install --python agent-core\.venv\Scripts\python.exe pillow

# 2. Local CPU voice models (Silero VAD + Moonshine Tiny int8)
agent-core\.venv\Scripts\python.exe scripts\download_voice_models.py

# 3. Environment config (never commit .env)
Copy-Item .env.example .env
# Add GEMINI_API_KEY (and optional NVIDIA_API_KEY / OPENAI_API_KEY / OPENROUTER_API_KEY)

# 4. Build WinDriver (Release WinExe)
dotnet build win-driver/WinDriver.csproj -c Release
```

### End-User Launch (Zero Terminal)

```powershell
wscript.exe "scripts\SkyIsTheLimit.vbs"
```

- **Hotkeys:** `Ctrl+Space` (toggle pill), `Ctrl+Shift+Space` (toggle voice), `Esc` (cancel active state), double-`Esc` (emergency abort).
- **Packaging:** `.\scripts\package_release.ps1` builds a clean bundle at `dist\SkyIsTheLimit-v3.3.2\`.

### CLI Diagnostics

```powershell
agent-core\.venv\Scripts\python.exe agent-core\cli.py --doctor
agent-core\.venv\Scripts\python.exe agent-core\cli.py --logs --tail 50
agent-core\.venv\Scripts\python.exe agent-core\cli.py --logs --errors
agent-core\.venv\Scripts\python.exe agent-core\cli.py --skills
agent-core\.venv\Scripts\python.exe agent-core\cli.py --memory
```

Full setup details: [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md).

---

## Verified Engineering (`v3.3.2`)

Automated checks executed on Windows 11 (16 GB RAM, RTX 2050 4 GB VRAM):

| Check | Result | Notes |
| --- | --- | --- |
| `dotnet build win-driver/WinDriver.csproj -c Release` | **0 Warnings, 0 Errors** | `WinExe` with embedded `app.ico` |
| `pytest agent-core/tests -q` | **116 passed** | Automated unit & runtime wiring suite |
| `scripts/eval_suite.py` | **16/16 PASS** | Deterministic offline subsystem evaluation |
| `scripts/verify_ui.py` | **12/12 PASS** | `js_errors=0`, `privacy_leaks=0`, `ui_audio_level_spam=0` |
| Lazy SoM Grounder | **0 MB idle model allocation** | Disabled by default; CPU-only VAD, STT, and audio metering |

*Real-world cloud voice latency depends on network conditions and active Gemini API quota.*

---

## Project Structure

```text
skyisthelimit/
├── win-driver/          # C# .NET 9 WinExe: UIA3, WinRT OCR, capture, input, overlay, WebView2 UI
│   └── UI/sky-ui/       # Liquid Frosted Glassmorphism HTML/CSS/JS + 60 FPS waveform renderer
├── agent-core/          # Python asyncio core: audio meter, VAD/STT, routers, planner, shell, memory
│   ├── brain/           # LocalRouter, Gemini Live session, PlannerStateMachine, VisionGrounder
│   ├── safety/          # 3-tier Guardrails + exact-call approval tokens
│   ├── skills/          # Declarative SKILL.md loader + 4 built-in skills
│   └── tests/           # 116 automated pytest tests
├── browser-ext/         # Chrome/Edge/Brave Manifest V3 bridge
├── docs/                # Architecture, safety, features, dev guide, UI spec, and README media
└── scripts/             # Launchers, logo builder, demo recorder, UI verifier, eval suite, packager
```

---

## Documentation & Credits

- [`docs/FEATURES.md`](docs/FEATURES.md) — Detailed feature summary
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — Component boundaries and gear routing
- [`docs/SAFETY.md`](docs/SAFETY.md) — Five-control safety model and action tiers
- [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) — Local setup, testing, and packaging
- [`CHANGELOG.md`](CHANGELOG.md) — Release history (`v3.0.0` – `v3.3.2`)
- [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) — Open-source attributions

### License & Attribution

Licensed under the **Apache License 2.0** — see [LICENSE](LICENSE) and [NOTICE](NOTICE).

**Copyright 2026 Krish Pandya (`@krish10a`)** — [github.com/krish10a/skyisthelimit](https://github.com/krish10a/skyisthelimit).
All forks and redistributions must retain the `NOTICE` file and provide visible credit to **Krish Pandya**.
