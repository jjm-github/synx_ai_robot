#!/usr/bin/env bash
# Сверка интерфейса: Python-сервер и Rust-шлюз должны отдавать одинаковые
# ответы на уже перенесённые роуты. Запуск: rust/parity.sh [python_port] [rust_port]
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

PY_PORT="${1:-8797}"
RS_PORT="${2:-8900}"
BIN=rust/target/debug/iirobot-gateway
[ -x "$BIN" ] || { echo "build first: (cd rust && cargo build)"; exit 1; }

.venv/bin/python main.py --server-only --port "$PY_PORT" >/tmp/opencode/parity_py.log 2>&1 &
PY=$!
"$BIN" --port "$RS_PORT" --backend-url "http://127.0.0.1:$PY_PORT" --no-sidecar \
  >/tmp/opencode/parity_rs.log 2>&1 &
RS=$!
cleanup() { kill $RS $PY 2>/dev/null; wait $RS $PY 2>/dev/null; }
trap cleanup EXIT

for _ in $(seq 1 80); do
  curl -sf "http://127.0.0.1:$PY_PORT/api/health" >/dev/null 2>&1 && \
  curl -sf "http://127.0.0.1:$RS_PORT/api/health" >/dev/null 2>&1 && break
  sleep 0.25
done

python3 - "$PY_PORT" "$RS_PORT" <<'PY'
import json, sys, urllib.request

py, rs = sys.argv[1], sys.argv[2]

JSON_ROUTES = [
    "/api/tasks?limit=50",
    "/api/tasks/active",
    "/api/config",
    "/api/bots",
    "/api/system-prompt",
    "/api/ui/zoom",
    "/api/ui/theme",
    "/api/ui/chat-panels",
    "/api/chat/sessions",
    "/api/chat/messages?session_id=default&limit=20",
    "/api/log?limit=20",
    "/api/meta",
]
BINARY_ROUTES = ["/", "/console", "/static/app.js", "/static/app.css",
                 "/static/index.html", "/static/theme.js"]

def get(port, path):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=20) as r:
        return r.status, r.read()

fails = 0

def diff(a, b, path=""):
    global fails
    if type(a) is not type(b):
        print(f"  {path}: type {type(a).__name__} != {type(b).__name__}")
        fails += 1
        return
    if isinstance(a, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a:
                print(f"  {path}.{k}: only in rust")
                fails += 1
            elif k not in b:
                print(f"  {path}.{k}: only in python")
                fails += 1
            else:
                diff(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, list):
        if len(a) != len(b):
            print(f"  {path}: len {len(a)} != {len(b)}")
            fails += 1
        for i, (x, y) in enumerate(zip(a, b)):
            diff(x, y, f"{path}[{i}]")
    elif a != b:
        print(f"  {path}: {str(a)[:100]!r} != {str(b)[:100]!r}")
        fails += 1

print("== JSON ==")
for route in JSON_ROUTES:
    s1, b1 = get(py, route)
    s2, b2 = get(rs, route)
    try:
        j1, j2 = json.loads(b1), json.loads(b2)
    except Exception as exc:
        print(f"FAIL {route}: {exc}")
        fails += 1
        continue
    before = fails
    diff(j1, j2)
    status = "ok  " if fails == before and s1 == s2 else "DIFF"
    print(f"{status} {route}  ({s1}/{s2})")

print("== BYTES ==")
for route in BINARY_ROUTES:
    s1, b1 = get(py, route)
    s2, b2 = get(rs, route)
    same = s1 == s2 and b1 == b2
    print(f"{'ok  ' if same else 'DIFF'} {route}  ({s1}/{s2}, {len(b1)}/{len(b2)} bytes)")
    if not same:
        fails += 1

print()
print("RESULT:", "IDENTICAL" if fails == 0 else f"{fails} difference(s)")
sys.exit(0 if fails == 0 else 1)
PY
