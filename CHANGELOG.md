# Changelog

All notable changes to **Sky is the Limit** derived from git tags and verified releases.

## v3.3.2
- Fixed mid-task idle-sleep race: raised default `IDLE_SLEEP_SECONDS` from `8` to `20` and guarded `_idle_sleep_watchdog()` against sleeping while Live tool tasks are active.
- Exposed `win_settings_open(uri)` in Gear 1 Live function declarations so Windows 11 Settings pages open directly (`ms-settings:display`, `ms-settings:network-wifi`, etc.).
- Eliminated per-frame `capture.wgc_borderless_unavailable` log spam (logged once per process).
- Updated daemon startup banner and residual UI branding strings to **Sky is the Limit**.
- Rebuilt `scripts/record_readme_demos.py` with `PerMonitorV2` DPI-exact window capture, poster PNGs, and `1280×640` GitHub social preview.

## v3.3.1
- Switched `WinDriver.csproj` from `Exe` to `WinExe` and embedded multi-resolution `Assets\app.ico`.
- Added zero-terminal launcher `scripts/SkyIsTheLimit.vbs` (`pythonw.exe` + hidden window style).
- Added Apache License 2.0 `LICENSE` paired with mandatory-attribution `NOTICE`.

## v3.3.0
- Zero-border capture fallback in `DxgiCapture.cs` and `WDA_EXCLUDEFROMCAPTURE` on `OverlayWindow`.
- Defaulted `edge_glow = false` to eliminate unexpected amber/yellow perimeter glow.
- Added `subprocess.CREATE_NO_WINDOW` in `persistent_shell.py`.
- Built cropped 4× supersampled rounded-square logo assets (`docs/assets/logo.png`, `win-driver/UI/sky-ui/assets/logo.png`, `win-driver/Assets/app.ico`).
- Completed full rebrand to **Sky is the Limit** (`sky-ui/`, `sky-bridge.js`, `skyisthelimit.local`, `0` legacy references).

## v3.2.0
- Wired speculative batching (`execute_speculative_batch`), `in_flight` trace logging + read-only `state_get()` reconciliation, `Assessor` completion check, and `ProceduralStore` recipe saving in `planner_sm.py`.
- Enforced `DefaultMaxDepth = 12` in `UiaWorker.cs` BFS traversal and wired `memory.clear` IPC in `sky-bridge.js`.
- Added `handle_local_voice_fallback()` and `_safe_edge_glow()` in `daemon.py`.

## v3.1.0
- Connected `context_summon_snapshot()`, `memory.clear`, and `edge_glow`/`enable_som` settings in `daemon.py`.
- Added `test_v3_wiring.py` runtime integration tests and fixed `CS0169` warning in `UiaWorker.cs`.

## v3.0.2
- Completed live runtime imports/wiring across all 8 `v3` modules (`provider_router`, `skill_loader`, `procedural_store`, `assessor`, `persistent_shell`, `native_fastpaths`, `headless_worker`, `som_grounder`).

## v3.0.1
- Added `CheckExpectedStateId()` (`STALE_STATE`) guard and `uia.invoke_ref` route in `WsServer.cs`.
- Added typed `WinDriverClient` helpers, `WAKE_STANDBY` SoM unload, and `--skills` / `--memory` CLI flags.

## v3.0.0
- Liquid Frosted Glassmorphism UI (`frosted-dark`, `crystal-light`, `midnight-prism`) with 60 FPS CPU `audio_meter.py` (8 FFT voice-formant bands, zero-log `ui.audio_level` fast path).
- `OverlayWindow` coaching annotations, review target pointer, and optional edge glow.
- `StateId.cs`, `OpenClipboard` retry, `InputHooks` 1000 ms grace window, exact-call `approval_token` binding, `PersistentShell`, `ProviderRouter`, `Assessor`, `native_fastpaths`, `skill_loader` (4 built-in skills), SQLite `ProceduralStore`, `browser_bg_fetch`, `LazySomGrounder` (`0 MB` idle VRAM), `scripts/eval_suite.py`, and `scripts/package_release.ps1`.
