---
title: Reviewing a change
created: 2026-12-26
updated: 2026-12-26
status: active
tags: [guides, review]
---

# Reviewing a change

## Overview

One round covers the whole change at one commit. Use a fresh agent without the author’s conversation. Give it the goal, checkout, base and head, and the PR when available. The reviewer never fixes or merges.

## Checks and reading order

1. Verify the head, list the diff with `git diff --name-status <base>...<head>` and run the full check in [[change-workflow]]. A failing suite stops the round. Resolve environmental problems and rerun before judging the code.
2. Read every changed file in full. Start with contracts and persistence, then services, API and sockets, shared components and UI, tooling, tests and docs. Trace callers of each changed function.
3. Test the claimed behaviour, failure paths, state transitions, resource cleanup and scope. Check permissions, session boundaries, reuse of existing logic and whether tests catch a missing fix. Check the install and upgrade consequences.
4. Verify the checkout still matches the reviewed commit. A changed target needs a fresh round.

## Verdict

Give each finding a file and line, trigger, consequence and evidence. Rank it **must fix** for wrong results, safety or rule violations, **should fix** for likely breakage or misleading behaviour, or **note** for optional improvements. Ask about unverified concerns. A clean round requires no outstanding must-fix or should-fix findings.

Record findings and a summary on the PR when authorised, otherwise in the conversation. Begin the summary with one of these headings using the round number and full commit ID. Include scope, checks and findings. The reviewer alone writes the heading.

```text
## Review round N at `<sha>`: changes needed
## Review round N at `<sha>`: clean round
```
