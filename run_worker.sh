#!/usr/bin/env bash
# Запуск бот-воркера synx (машина, где «живёт» бот).
set -euo pipefail
cd "$(dirname "$0")" || exit 1
exec .venv/bin/python bot_worker.py "$@"
