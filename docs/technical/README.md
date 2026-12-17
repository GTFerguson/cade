---
title: Technical Documentation
created: 2026-01-16
updated: 2026-11-26
status: active
tags: [index, technical]
---

# Technical Documentation

Technical documentation for CADE developers. This section covers implemented systems, APIs, and design decisions.

## Contents

### Core

Architecture and essential developer documentation.

- [[core/development-setup|Development Setup]] - Running CADE for development
- [[core/frontend-architecture|Frontend Architecture]] - Component architecture and mobile support
- [[core/remote-sessions|Remote Sessions]] - Multi-device terminal sessions: output broadcaster, sequenced reconnect, size policy, session directory, attention hooks, push, when a session ends
- [[core/tab-groups|Tab Groups]] - Workspaces: one group of tabs open at a time, Alt+w / Alt+Shift+w and the held list, why the session owns its group, folder rules, attention roll-up
- [[core/session-resume|Reopening Sessions]] - What is saved about each session and how a tab gets its agent, conversation, folder, output and view back after the backend stops
- [[core/project-picker|Project Picker and Per-Tab Agent]] - One keyboard-driven picker for a new tab: projects, handoffs, tab group, and which agent the tab runs
- [[core/pull-requests|Pull Request and Work State on Tabs]] - The `gh` poller and tab badge for a branch's pull request, and the strip above the terminal: pull request, branch and pending work, latest handoff
- [[core/board|The Board]] - A project's tickets joined to handoffs, worktrees and pull requests on one screen; worktree verdicts
- [[core/agent-orchestration|Agent Orchestration]] - Multi-agent coordination, MCP tools, two-gate approval flow
- [[core/provider-stack|Provider Stack]] - How a chat message becomes a model call: the tool loop, the tool registry, MCP adapters, failover and the context gauge, with what does not work today
- [[core/agent-tools|Agent Tool System]] - File, discovery, and shell tools for LiteLLM agents; permission gating
- [[core/prompt-composition|Prompt Composition]] - Modular system prompt assembly from markdown modules

### Reference

API documentation and specifications.

- [[reference/websocket-protocol|WebSocket Protocol]] - WebSocket message types and communication protocol
- [[reference/dashboard-interactive-primitives|Interactive Dashboard Primitives]] - The dashboard's interactive building blocks

### Design

Design rationale and decision records.

- [[design/visual-design-philosophy|Visual Design Philosophy]] - UI/UX principles, terminal aesthetics, keyboard-first design
- [[design/dashboard-system|Dashboard System Design]] - Why dashboards are driven by a config file, the decisions behind it, and where the built system stops short

## Adding Documentation

When adding technical documentation:
1. Place in the appropriate subdirectory (core, reference, or design)
2. Include YAML frontmatter
3. Link from this index
4. Cross-reference related docs

See `.claude/rules/documentation-organization.md` for full guidelines.

## See Also

- [[../README|Documentation Hub]]
- [[../future/README|Future Plans]]
