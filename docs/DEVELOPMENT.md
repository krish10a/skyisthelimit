# Development & Onboarding Guide

## Prerequisites
- **OS:** Windows 11 (x64)
- **.NET:** .NET 9 SDK (`dotnet --list-sdks`)
- **Python:** Python 3.11+ (`3.14` verified on target machine) + `uv`
- **Browser (optional):** Chrome, Edge, or Brave for loading `browser-ext/`

## Setup

```powershell
# 1. Create venv and install Python dependencies
uv venv agent-core\.venv
uv pip install --python agent-core\.venv\Scripts\python.exe -r agent-core\requirements.txt
uv pip install --python agent-core\.venv\Scripts\python.exe pillow

# 2. Download CPU voice models (Silero VAD + Moonshine Tiny int8)
agent-core\.venv\Scripts\python.exe scripts\download_voice_models.py

# 3. Configure environment (never commit .env)
Copy-Item .env.example .env
# Fill in GEMINI_API_KEY (and optional NVIDIA_API_KEY / OPENAI_API_KEY / OPENROUTER_API_KEY)

# 4. Build native WinDriver (Release WinExe)
dotnet build win-driver/WinDriver.csproj -c Release
```

## Run Verification

```powershell
agent-core\.venv\Scripts\pytest.exe agent-core/tests -v
agent-core\.venv\Scripts\python.exe scripts\eval_suite.py
agent-core\.venv\Scripts\python.exe scripts\verify_ui.py
agent-core\.venv\Scripts\python.exe agent-core\cli.py --doctor
```

## Regenerate README Media

```powershell
agent-core\.venv\Scripts\python.exe scripts\record_readme_demos.py
```

Uses `SetProcessDpiAwarenessContext(PER_MONITOR_AWARE_V2)` to capture exact physical `PillWindow` bounds across `100%`/`125%`/`150%` DPI displays and composes clean studio frames into `docs/assets/`.

## Packaging

```powershell
.\scripts\package_release.ps1
```

Outputs a clean distribution folder at `dist\SkyIsTheLimit-v3.3.2\`.
