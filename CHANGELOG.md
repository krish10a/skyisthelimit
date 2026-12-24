# Changelog

## v3.0.0
- **Phase 1A:** Sky is the Limit 0.9.3 UI/waveform parity, 60 FPS CPU `audio_meter.py` (8 FFT voice-formant bands, zero-log `ui.audio_level` fast path), Liquid Frosted Glassmorphism reskin (`frosted-dark`, `crystal-light`, `midnight-prism`) with live Settings controls.
- **Phase 1B:** `OverlayWindow` coaching annotations (`overlay.annotate`), autonomous screen-edge glow (`overlay.edge_glow`), and pulsing amber Tier-2 review target pointer (`overlay.show_review_pointer`).
- **Phase 2:** Observation-bound `state_id` (`StateId.cs`), `capture.wait_settled`, `context.summon_snapshot`, `OpenClipboard` exponential retry (5 attempts), and `InputHooks` 1000 ms grace window.
- **Phase 3:** Exact-call single-use `approval_token` binding, destructive-verb auto-gate, persistent async PowerShell (`persistent_shell.py`), and multi-provider failover router (`provider_router.py`).
- **Phase 4:** Evidence-gated `Assessor` (`assessor.py`) and native API fast paths (`office_read_write`, `win_settings_open`, `fs_batch_summary`).
- **Phase 5:** Declarative `skills/` loader with 4 built-in skills, privacy-scrubbed SQLite `ProceduralStore`, dual-track background `browser_bg_fetch`, and lazy `LazySomGrounder` (`0 MB` idle VRAM).
- **Phase 6:** 16-task offline `scripts/eval_suite.py`, `scripts/package_release.ps1`, `THIRD_PARTY_NOTICES.md`, and `v3.0.0` regression test suite.
