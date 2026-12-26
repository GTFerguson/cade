#!/usr/bin/env bash
# Point this checkout at the repository's own git hooks. Run once per clone.
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"
git config core.hooksPath scripts/git-hooks
echo "Git hooks installed from scripts/git-hooks:"
ls scripts/git-hooks
