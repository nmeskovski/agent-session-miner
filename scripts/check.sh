#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
targets=(scripts tests .claude/hooks)
uvx ruff check "${targets[@]}"
uvx ruff format --check "${targets[@]}"
uvx pyright
python3 scripts/no_comments.py "${targets[@]}"
python3 -B -m unittest discover -s tests -q
