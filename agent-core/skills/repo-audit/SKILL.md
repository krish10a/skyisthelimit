---
name: repo-audit
description: Inspect repository health, logs, tests, and git status without modifying files.
triggers: [audit repo, repo audit, check project health, inspect logs]
preferred_tools: [fs_list, fs_read_text, shell_start]
guardrails: [readonly_first]
verify_checklist: [git_status_checked, test_summary_reported]
---
Run strictly read-only inspection (`git status`, test counts, log errors). Never edit source files during an audit.
