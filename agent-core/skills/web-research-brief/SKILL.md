---
name: web-research-brief
description: Gather concise technical facts from web pages without hijacking user tabs.
triggers: [research, look up docs, web brief, summarize url]
preferred_tools: [browser_bg_fetch, browser_open_tab]
guardrails: [respect_privacy_blacklist]
verify_checklist: [sources_cited, concise_summary]
---
Prefer silent background fetch (`browser_bg_fetch`) for static documentation pages; only open a foreground tab when login or interactivity is required.
