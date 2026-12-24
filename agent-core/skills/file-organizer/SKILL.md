---
name: file-organizer
description: Search, inspect, and safely organize user files by type or date.
triggers: [organize files, clean downloads, sort folder, file organizer]
preferred_tools: [fs_list, fs_find, fs_batch_summary]
guardrails: [tier2_before_delete_or_move]
verify_checklist: [preview_shown, verified_count]
---
Always list and preview planned moves/renames before executing destructive or bulk file changes.
