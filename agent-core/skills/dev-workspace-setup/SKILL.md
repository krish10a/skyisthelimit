---
name: dev-workspace-setup
description: Open editor, terminal, and repo docs quickly for coding sessions.
triggers: [setup workspace, start coding, dev setup, open workspace]
preferred_tools: [app_launch_or_focus, shell_start, fs_list]
guardrails: [tier1_auto_allow]
verify_checklist: [editor_focused, terminal_ready]
---
Focus VS Code first, check git status with `shell_start`, and summarize active branch cleanly.
