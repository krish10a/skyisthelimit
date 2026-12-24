<p align="center">
  <img src="docs/assets/logo.png" width="140" alt="Sky is the Limit Logo" />
</p>

<h1 align="center">Sky is the Limit</h1>

<p align="center">
  <strong>Remember, Sky is the Limit</strong><br />
  Hyper-fast, Windows 11–native hybrid AI desktop copilot with Liquid Frosted Glassmorphism UI, real-time 60 FPS voice waves, and strict NOCA safety guardrails.
</p>

<p align="center">
  <img alt="Platform" src="https://img.shields.io/badge/Windows-11-0078D4?style=flat-square&logo=windows" />
  <img alt=".NET" src="https://img.shields.io/badge/.NET-9%20WinExe-512BD4?style=flat-square&logo=dotnet" />
  <img alt="Python" src="https://img.shields.io/badge/Python-3.14-3776AB?style=flat-square&logo=python" />
  <img alt="License" src="https://img.shields.io/badge/License-Apache--2.0-22D3EE?style=flat-square" />
  <img alt="Tests" src="https://img.shields.io/badge/Tests-116%20Passing-10B981?style=flat-square" />
  <img alt="Eval" src="https://img.shields.io/badge/Eval-16%2F16%20PASS-10B981?style=flat-square" />
  <img alt="Privacy Leaks" src="https://img.shields.io/badge/Privacy%20Leaks-0-10B981?style=flat-square" />
</p>

---

## Top 3 Qualities — Live Demos

| Voice Waves & Hero | Live Glassmorphism Themes | Safety Tier-2 Review |
| :---: | :---: | :---: |
| ![Voice Waves](docs/assets/demo-1-voice-waves.gif) | ![Glass Themes](docs/assets/demo-2-glass-themes.gif) | ![Safety Review](docs/assets/demo-3-safety-review.gif) |

<p align="center">
  <img src="docs/assets/ui-hero.png" alt="Sky is the Limit Hero Pill" />
</p>

## Architecture

```mermaid
flowchart LR
    UI["Sky UI\n(WebView2 Liquid Frosted Glassmorphism\n60 FPS Audio-Reactive Waves)"]
    WD["WinDriver (.NET 9 WinExe :18789)\nBorderless Capture · COM UIA3 · WinRT OCR\nSendInput (0x41474E54) · OverlayWindow"]
    AC["agent-core (Python 3.14 asyncio)\nCPU Silero VAD + Moonshine Tiny\nGear 0 LocalRouter · Gear 1 Gemini Live\nGear 2 Speculative Planner + Assessor\nPersistent Async PowerShell · SQLite Memory"]
    EXT["Chrome MV3 Extension (:18790)\nShadow-DOM #refs · Rich Editors · Privacy Block"]

    UI <--> WD
    WD <--> AC
    AC <--> EXT
```

## 5-Control Security & Execution Pipeline

```mermaid
flowchart LR
    S["1. Summon Context\n(Zero-Clipboard UIA)"] --> G["2. state_id Guard\n(STALE_STATE Reject)"]
    G --> A["3. Exact-Call Approval\n(SHA-256 Token + Pointer)"]
    A --> R["4. in_flight Reconcile\n(Read-Only Check)"]
    R --> E["5. Evidence Assessor\n(Objective Verification)"]
```

## Quickstart (Zero-Terminal Launch)

```powershell
# Launch silently with zero console windows on screen or taskbar
wscript.exe "scripts\SkyIsTheLimit.vbs"

# Diagnostics & inspection CLI
agent-core\.venv\Scripts\python.exe agent-core\cli.py --doctor
agent-core\.venv\Scripts\python.exe agent-core\cli.py --logs --tail 50
agent-core\.venv\Scripts\python.exe agent-core\cli.py --skills
agent-core\.venv\Scripts\python.exe agent-core\cli.py --memory

# Build, Test & Eval
dotnet build win-driver/WinDriver.csproj -c Release
agent-core\.venv\Scripts\pytest.exe agent-core/tests -q
agent-core\.venv\Scripts\python.exe scripts\eval_suite.py
agent-core\.venv\Scripts\python.exe scripts\verify_ui.py
```

### Packaging

```powershell
.\scripts\package_release.ps1
```

## Verified Benchmarks (`v3.3.1`)

| Gate | Result |
| --- | --- |
| `dotnet build -c Release` | **0 Warnings, 0 Errors** (`WinExe`) |
| `pytest agent-core/tests` | **116 passed** |
| `scripts/eval_suite.py` | **16/16 PASS** |
| `scripts/verify_ui.py` | **12/12 PASS** (`js_errors=0`, `privacy_leaks=0`) |
| Legacy name grep check | **0 matches** |
| Idle GPU VRAM | **0 MB** |

## License & Mandatory Credits

Licensed under the **Apache License 2.0** — see [LICENSE](LICENSE) and [NOTICE](NOTICE).

**Copyright 2026 Krish Pandya (`@krish10a`)** — [https://github.com/krish10a/skyisthelimit](https://github.com/krish10a/skyisthelimit).  
All forks and redistributions must retain the `NOTICE` file and provide visible credit to **Krish Pandya**.
