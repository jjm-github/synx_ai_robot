#!/usr/bin/env bash
# Собирает Rust-шлюз и кладёт готовый бинарник в rust/bin/.
# Именно этот файл попадает в дистрибутивы (deb / установщик / бандл).
#
#   ./packaging/build_rust.sh
#
# Без cargo/rustc ничего не ломает: пакет соберётся без шлюза, и main.py
# будет работать по-старому (uvicorn в процессе Python).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

log() { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
ok()  { printf '\033[1;32m  ✓\033[0m %s\n' "$*"; }
warn(){ printf '\033[1;33m  !\033[0m %s\n' "$*" >&2; }

if ! command -v cargo >/dev/null 2>&1; then
    warn "cargo не найден — собираю пакет без Rust-шлюза (fallback на Python)"
    exit 0
fi

log "cargo build --release"
(cd rust && cargo build --release)

if [ -f rust/target/release/iirobot-gateway.exe ]; then
    BIN=iirobot-gateway.exe
else
    BIN=iirobot-gateway
fi
mkdir -p rust/bin
cp "rust/target/release/$BIN" "rust/bin/$BIN"
chmod +x "rust/bin/$BIN" 2>/dev/null || true
ok "rust/bin/$BIN ($(du -h "rust/bin/$BIN" | cut -f1))"
