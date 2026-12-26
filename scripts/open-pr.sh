#!/usr/bin/env bash
set -euo pipefail
if [[ $# != 2 || ! -s "$2" ]]; then
  echo "Usage: open-pr.sh <title> <body file>" >&2
  exit 2
fi
origin="$(git config --get remote.origin.url)"
if ! [[ ${origin,,} =~ ^(git@github.com:|https://github.com/|ssh://git@github.com/)gtferguson/cade(\.git)?/?$ ]]; then
  echo "Expected origin to be GTFerguson/cade." >&2
  exit 1
fi
branch="$(git symbolic-ref --quiet HEAD)"
branch="${branch#refs/heads/}"
if [[ $branch == main || $(git ls-remote origin "refs/heads/$branch" | cut -f1) != "$(git rev-parse HEAD)" ]]; then
  echo "Push the topic branch at its current commit first." >&2
  exit 1
fi
SQUASH_TITLE=1 "$(dirname "$0")/git-hooks/commit-msg" /dev/stdin <<<"$1"
gh pr create --repo GTFerguson/cade --base main --head "$branch" --title "$1" --body-file "$2"
