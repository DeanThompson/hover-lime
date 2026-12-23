#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
# Lockfiles describe the public PyPI resolution, independent of a user's default mirror.
(
  unset UV_INDEX_URL UV_DEFAULT_INDEX UV_INDEX UV_EXTRA_INDEX_URL
  uv --no-config lock --check --python 3.12
  uv --no-config lock --project workers/vision --check --python 3.12
)
uvx ruff@0.17.8 format --check hover_lime firmware scripts tests
uvx ruff@0.17.8 check hover_lime firmware scripts tests
uvx mypy@2.5.0 --python-executable .local/env/bin/python hover_lime firmware scripts
.local/env/bin/python scripts/audit.py
git diff --cached --check
./lime demo
./lime test
