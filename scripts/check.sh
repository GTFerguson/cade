#!/usr/bin/env bash
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
echo "Checking $(git rev-parse HEAD)"
git diff --check
git diff --cached --check
"${PYTHON:-.venv/bin/python}" -m pytest -q -p no:cacheprovider backend/tests
cd frontend
npm test -- --maxWorkers=4 --minWorkers=1
npm run build
