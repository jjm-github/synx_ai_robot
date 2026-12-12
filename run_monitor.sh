#!/usr/bin/env bash
# Монитор бот-воркеров: окно (или --server-only).
set -euo pipefail
cd "$(dirname "$0")" || exit 1
exec .venv/bin/python monitor.py "$@"
