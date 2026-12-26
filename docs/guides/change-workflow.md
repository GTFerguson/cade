---
title: Change workflow
created: 2026-12-26
updated: 2026-12-26
status: active
tags: [guides, git, review]
---

# Change workflow

## Overview

Use a topic branch and a pull request for each change. Run `./scripts/install-git-hooks.sh` once per clone (`make setup` includes this). The tracked hooks refuse commits on main and pushes to main, check commit subjects and retain the desktop reinstall reminder. They apply in checkouts containing those hooks. They cannot enforce GitHub settings or stop a local fast-forward.

## Build and verify

1. Check `git status -sb`, fetch origin and branch from the fetched main with `git switch --no-track -c feat/topic origin/main`. Preserve work already on local main. Use a separate branch for unrelated changes.
2. Trace the current implementation. Include tests and update the relevant documentation with the code. Use subjects such as `fix(mobile): keep the preview on its session`. Types are `feat`, `fix`, `refactor`, `docs`, `test` and `chore`.
3. Run `./scripts/check.sh` at the commit. This runs backend tests, frontend tests and the production frontend build including TypeScript. Use the project virtualenv or set `PYTHON`. On Linux, when running inside Codex, use the normal desktop environment with the following command from the checkout root. A hook test inspects its parent processes and discovery tests pick up the bundled ripgrep on the Codex path.

```bash
systemd-run --user --wait --pipe --collect --working-directory="$PWD" "$PWD/scripts/check.sh"
```

## Review and merge

Follow Gary’s publication instructions. Unless authorised, keep the branch local and run [[reviewing-a-change]] in the conversation. For the first PR show the destination, branches, title, body and metadata for approval. Once authorised, push the topic branch and run `./scripts/open-pr.sh "<title>" <body-file>` using the repository template. No board is required.

The author fixes each verified finding on that branch with a test that failed before the fix. Run the check and ask a fresh reviewer to read the whole change again. Repeat until one round is clean. The author never writes a review heading. Put an explicitly held PR on hold with the `hold` label before any merge.

With merge authority, the author runs `./scripts/merge-pr.sh <number> <full-reviewed-sha>`. It reads review headings from Gary’s GitHub account, which both sessions share. It cannot tell the sessions apart. The PR must be open, ready, off hold and contain current main. If main moved, merge it into the branch and run the check again. Only a clean Git merge yielding exactly the same tree as the new head can carry the earlier review forward. Conflicts, further edits or unresolved findings on that combination require a new round. The squash request pins the head. GitHub can still advance the base between fetch and merge.

Update the installed app from merged main with `make install-desktop` for runtime changes. A merge grants no permission for remote deployment.
