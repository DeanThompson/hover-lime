#!/usr/bin/env bash
# Generate pip-compatible files directly from both reviewed lockfiles.
set -euo pipefail
cd "$(dirname "$0")/.."
flags=(--frozen --no-emit-project --no-dev --no-hashes --no-annotate --no-header --format requirements-txt)
uv export "${flags[@]}" -o requirements/core.txt >/dev/null
uv export "${flags[@]}" --extra mac -o requirements/speech.txt >/dev/null
uv export "${flags[@]}" --project workers/vision -o "$PWD/requirements/multimodal.txt" >/dev/null
