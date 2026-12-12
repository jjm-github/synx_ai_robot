#!/usr/bin/env python3
"""Монитор бот-воркеров synx (GUI, кросс-платформенный).

Показывает в реальном времени:
  * воркеров (инстанс, бот, статус, pending, модель);
  * пользователей, которые пишут боту;
  * сессии и расход токенов (сегодня/всего);
  * отдельное окно с перепиской каждого пользователя.

Данные берутся локально: `data-bots/<инстанс>/{bot_worker.sqlite3,
robot.sqlite3}` + health воркеров и справочник пользователей из
`/api/presence/users` каждого инстанса.

Запуск:
    ./run_monitor.sh                 # окно
    ./run_monitor.sh --server-only   # только сервер, без окна
"""
from __future__ import annotations

import argparse
import json
import re
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests
import uvicorn
from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse

if getattr(sys, "frozen", False):
    # PyInstaller/.app: ресурсы лежат в _MEIPASS, а не рядом с .py.
    ROOT = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
else:
    ROOT = Path(__file__).resolve().parent
WEB = ROOT / "monitor_web"
DATA_ROOT = ROOT / "data-bots"
VERSION = "0.1.0"
TODAY_SQL = "date(created_at)=date('now','localtime')"

# IPv4-first для Cloudflare (см. synx.py): на muzzy IPv6 не работает.
try:
    import synx  # noqa: F401  (импорт патчит getaddrinfo)
except Exception:
    pass

app = FastAPI(title="iiRobot monitor", version=VERSION)

_health_cache: dict[str, tuple[float, dict]] = {}
_directory_cache: dict[str, tuple[float, dict[str, dict]]] = {}


# --------------------------------------------------------------- данные ----

@contextmanager
def ro_conn(path: Path):
    conn = None
    if path.is_file():
        try:
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=5000")
        except Exception:
            conn = None
    try:
        yield conn
    finally:
        if conn is not None:
            conn.close()


def load_instances() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not DATA_ROOT.is_dir():
        return out
    for d in sorted(DATA_ROOT.iterdir()):
        wpath = d / "bot_worker.json"
        cpath = d / "config.json"
        if not wpath.is_file() or not cpath.is_file():
            continue
        try:
            worker = json.loads(wpath.read_text(encoding="utf-8"))
            cfg = json.loads(cpath.read_text(encoding="utf-8"))
        except Exception:
            continue
        synx = cfg.get("synx") or {}
        bot = (worker.get("bot") or {})
        wcfg = worker.get("worker") or {}
        ecfg = worker.get("engine") or {}
        ai = cfg.get("ai") or {}
        out.append({
            "name": d.name,
            "dir": d,
            "base_url": synx.get("base_url") or "",
            "token": synx.get("token") or "",
            "bot": bot.get("short_name") or "p.robot",
            "bot_id": bot.get("id") or "",
            "listen_port": int(wcfg.get("listen_port") or 0),
            "engine_port": int((ecfg.get("url") or "").rsplit(":", 1)[-1] or 0),
            "provider": ai.get("base_url") or "",
            "model": ai.get("model") or "",
            "projects": synx.get("projects") or [],
        })
    return out


def worker_health(inst: dict[str, Any]) -> dict[str, Any]:
    port = inst["listen_port"]
    key = inst["name"]
    now = time.time()
    cached = _health_cache.get(key)
    if cached and now - cached[0] < 2:
        return cached[1]
    data = {"online": False, "pending": 0, "worker_id": ""}
    if port:
        try:
            r = requests.get(f"http://127.0.0.1:{port}/health", timeout=1.2)
            if r.ok:
                body = r.json()
                data = {
                    "online": True,
                    "pending": int(body.get("pending") or 0),
                    "worker_id": str(body.get("worker") or ""),
                }
        except Exception:
            pass
    _health_cache[key] = (now, data)
    return data


def presence_directory(inst: dict[str, Any]) -> dict[str, dict]:
    """user_id -> {short_name, full_name} с инстанса (кэш 60 с)."""
    key = inst["name"]
    now = time.time()
    cached = _directory_cache.get(key)
    if cached and now - cached[0] < 60:
        return cached[1]
    result: dict[str, dict] = {}
    if inst.get("token") and inst.get("base_url"):
        try:
            r = requests.get(
                inst["base_url"].rstrip("/") + "/api/presence/users",
                headers={"Authorization": f"Bearer {inst['token']}"},
                timeout=8)
            if r.ok:
                for item in (r.json().get("connections") or []):
                    uid = str(item.get("user_id") or "")
                    if uid:
                        result[uid] = {
                            "short_name": item.get("short_name") or "",
                            "full_name": item.get("full_name") or "",
                            "online": bool(item.get("online")),
                        }
        except Exception:
            pass
    _directory_cache[key] = (now, result)
    return result


_PROFILE_RE = re.compile(
    r"Пользователь:\s*(\S+?)\s*\((.*?),\s*([^)]*)\)", re.S)
_SCOPE_RE = re.compile(r"Область:\s*(\w+)\s*(.*)")
_BOT_RE = re.compile(r"Бот:\s*(\S+)")


def parse_context(text: str) -> dict[str, str]:
    out = {"user": "", "full_name": "", "role": "", "scope": "", "bot": ""}
    if not text:
        return out
    m = _PROFILE_RE.search(text)
    if m:
        out["user"] = m.group(1)
        out["full_name"] = m.group(2)
        out["role"] = m.group(3).strip()
    m = _SCOPE_RE.search(text)
    if m:
        out["scope"] = f"{m.group(1)} {m.group(2)}".strip()
    m = _BOT_RE.search(text)
    if m:
        out["bot"] = m.group(1)
    return out


def parse_session_id(session_id: str) -> tuple[str, str]:
    parts = str(session_id or "").split(":", 2)
    if len(parts) == 3:
        return parts[1], parts[2]
    return "", str(session_id or "")


def _tokens(usage_json: str | None) -> tuple[int, int]:
    try:
        data = json.loads(usage_json or "{}")
        return int(data.get("input") or 0), int(data.get("output") or 0)
    except Exception:
        return 0, 0


def instance_stats(inst: dict[str, Any]) -> dict[str, Any]:
    sessions: list[dict[str, Any]] = []
    daily: dict[str, list[int]] = {}
    directory = presence_directory(inst)

    with ro_conn(inst["dir"] / "robot.sqlite3") as conn:
        if conn is not None:
            rows = conn.execute(
                f"""
                SELECT session_id,
                       count(*) AS messages,
                       sum(CASE WHEN role='user' THEN 1 ELSE 0 END) AS user_messages,
                       sum(COALESCE(json_extract(usage_json,'$.input'),0)) AS tokens_in,
                       sum(COALESCE(json_extract(usage_json,'$.output'),0)) AS tokens_out,
                       sum(CASE WHEN {TODAY_SQL}
                                THEN COALESCE(json_extract(usage_json,'$.input'),0)
                                ELSE 0 END) AS today_in,
                       sum(CASE WHEN {TODAY_SQL}
                                THEN COALESCE(json_extract(usage_json,'$.output'),0)
                                ELSE 0 END) AS today_out,
                       min(created_at) AS first_at,
                       max(created_at) AS last_at
                  FROM chat_messages
                 WHERE session_id LIKE 'synx:%'
                 GROUP BY session_id
                """).fetchall()
            previews = {
                str(r["session_id"]): r["content"]
                for r in conn.execute(
                    """SELECT m.session_id, m.content FROM chat_messages m
                         JOIN (SELECT session_id, max(id) AS mid
                                 FROM chat_messages
                                WHERE session_id LIKE 'synx:%'
                                GROUP BY session_id) t
                           ON t.mid=m.id""").fetchall()
            }
            first_user = {
                str(r["session_id"]): r["content"]
                for r in conn.execute(
                    """SELECT m.session_id, m.content FROM chat_messages m
                         JOIN (SELECT session_id, min(id) AS mid
                                 FROM chat_messages
                                WHERE session_id LIKE 'synx:%' AND role='user'
                                GROUP BY session_id) t
                           ON t.mid=m.id""").fetchall()
            }
            for r in conn.execute(
                    f"""SELECT date(created_at) AS d,
                               sum(COALESCE(json_extract(usage_json,'$.input'),0)) AS ti,
                               sum(COALESCE(json_extract(usage_json,'$.output'),0)) AS to_
                          FROM chat_messages WHERE session_id LIKE 'synx:%'
                         GROUP BY d ORDER BY d"""):
                daily[str(r["d"])] = [int(r["ti"] or 0), int(r["to_"] or 0)]

            for r in rows:
                sid = str(r["session_id"])
                bot_name, user_id = parse_session_id(sid)
                preview = str(previews.get(sid) or "")
                # имя пользователя: справочник инстанса → контекст → id
                info = directory.get(user_id) or {}
                name = info.get("short_name") or ""
                full = info.get("full_name") or ""
                if not name:
                    ctx = parse_context(str(first_user.get(sid) or ""))
                    name, full = ctx.get("user") or "", ctx.get("full_name") or ""
                sessions.append({
                    "instance": inst["name"],
                    "session_id": sid,
                    "bot": bot_name or inst["bot"],
                    "user_id": user_id,
                    "user": name or user_id[:8],
                    "full_name": full,
                    "messages": int(r["messages"] or 0),
                    "user_messages": int(r["user_messages"] or 0),
                    "tokens_in": int(r["tokens_in"] or 0),
                    "tokens_out": int(r["tokens_out"] or 0),
                    "tokens_today_in": int(r["today_in"] or 0),
                    "tokens_today_out": int(r["today_out"] or 0),
                    "first_at": r["first_at"],
                    "last_at": r["last_at"],
                    "preview": re.sub(r"\s+", " ", preview)[:160],
                    "scope": "",
                })

    # диалоги: область и проект
    with ro_conn(inst["dir"] / "bot_worker.sqlite3") as conn:
        if conn is not None:
            try:
                scopes = {
                    str(r["user_id"]): r
                    for r in conn.execute(
                        "SELECT user_id, project, scope_kind FROM dialogs").fetchall()
                }
            except Exception:
                scopes = {}
            for s in sessions:
                row = scopes.get(s["user_id"])
                if row:
                    kind = str(row["scope_kind"] or "")
                    s["scope"] = kind

    sessions.sort(key=lambda s: s["last_at"] or "", reverse=True)
    users: dict[str, dict[str, Any]] = {}
    for s in sessions:
        u = users.setdefault(s["user_id"], {
            "instance": inst["name"],
            "user_id": s["user_id"],
            "user": s["user"],
            "full_name": s["full_name"],
            "sessions": 0, "messages": 0,
            "tokens_in": 0, "tokens_out": 0,
            "tokens_today_in": 0, "tokens_today_out": 0,
            "first_at": s["first_at"], "last_at": s["last_at"],
        })
        u["sessions"] += 1
        u["messages"] += s["messages"]
        u["tokens_in"] += s["tokens_in"]
        u["tokens_out"] += s["tokens_out"]
        u["tokens_today_in"] += s["tokens_today_in"]
        u["tokens_today_out"] += s["tokens_today_out"]
        if (s["last_at"] or "") > (u["last_at"] or ""):
            u["last_at"] = s["last_at"]
        if (s["first_at"] or "") and (not u["first_at"] or s["first_at"] < u["first_at"]):
            u["first_at"] = s["first_at"]

    return {
        "sessions": sessions,
        "users": list(users.values()),
        "daily": daily,
        "bot_online": bool((directory.get(inst.get("bot_id") or "") or {})
                           .get("online")),
        "totals": {
            "sessions": len(sessions),
            "users": len(users),
            "messages": sum(s["messages"] for s in sessions),
            "tokens_in": sum(s["tokens_in"] for s in sessions),
            "tokens_out": sum(s["tokens_out"] for s in sessions),
            "tokens_today_in": sum(s["tokens_today_in"] for s in sessions),
            "tokens_today_out": sum(s["tokens_today_out"] for s in sessions),
            "last_at": max((s["last_at"] or "" for s in sessions), default=""),
        },
    }


def overview() -> dict[str, Any]:
    instances = load_instances()
    workers: list[dict[str, Any]] = []
    users: list[dict[str, Any]] = []
    sessions: list[dict[str, Any]] = []
    daily: dict[str, list[int]] = {}
    totals = {"sessions": 0, "users": 0, "messages": 0,
              "tokens_in": 0, "tokens_out": 0,
              "tokens_today_in": 0, "tokens_today_out": 0, "last_at": ""}
    online = 0
    for inst in instances:
        health = worker_health(inst)
        stats = instance_stats(inst)
        if health["online"]:
            online += 1
        last_at = stats["totals"]["last_at"]
        workers.append({
            "instance": inst["name"],
            "base_url": inst["base_url"],
            "bot": inst["bot"],
            "bot_id": inst["bot_id"],
            "port": inst["listen_port"],
            "engine_port": inst["engine_port"],
            "provider": inst["provider"],
            "model": inst["model"],
            "projects": inst["projects"],
            **health,
            **stats["totals"],
            "synx_online": stats.get("bot_online", False),
            "active": bool(last_at) and last_at >= time.strftime(
                "%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - 300)),
        })
        users.extend(stats["users"])
        sessions.extend(stats["sessions"])
        for day, pair in stats["daily"].items():
            cur = daily.setdefault(day, [0, 0])
            cur[0] += pair[0]
            cur[1] += pair[1]
        for key in totals:
            if key in ("sessions", "users", "messages", "tokens_in",
                       "tokens_out", "tokens_today_in", "tokens_today_out"):
                totals[key] += stats["totals"][key]
        totals["last_at"] = max(totals["last_at"], last_at)

    users.sort(key=lambda u: u["last_at"] or "", reverse=True)
    sessions.sort(key=lambda s: s["last_at"] or "", reverse=True)
    daily_rows = [{"date": d, "in": v[0], "out": v[1]}
                  for d, v in sorted(daily.items())][-14:]
    return {
        "version": VERSION,
        "now": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "totals": {**totals, "instances": len(instances),
                   "workers_online": online},
        "workers": workers,
        "users": users,
        "sessions": sessions,
        "daily": daily_rows,
    }


def session_detail(instance: str, session_id: str) -> dict[str, Any]:
    inst = next((i for i in load_instances() if i["name"] == instance), None)
    if not inst:
        raise HTTPException(404, "instance not found")
    with ro_conn(inst["dir"] / "robot.sqlite3") as conn:
        if conn is None:
            raise HTTPException(404, "no database")
        messages = []
        for r in conn.execute(
                """SELECT id, role, content, usage_json, created_at
                     FROM chat_messages WHERE session_id=? ORDER BY id""",
                (session_id,)):
            tin, tout = _tokens(r["usage_json"])
            messages.append({
                "id": r["id"], "role": r["role"],
                "content": r["content"] or "",
                "created_at": r["created_at"],
                "tokens_in": tin, "tokens_out": tout,
            })
        summary = conn.execute(
            """SELECT s.context_md, m.summary
                 FROM chat_sessions s
                 LEFT JOIN bot_memory m ON m.session_id=s.id
                WHERE s.id=?""", (session_id,)).fetchone()
    bot_name, user_id = parse_session_id(session_id)
    directory = presence_directory(inst)
    info = directory.get(user_id) or {}
    ctx = next((parse_context(m["content"]) for m in messages
                if m["role"] == "user" and m["content"].startswith("[Контекст")),
               {"user": "", "full_name": "", "role": ""})
    return {
        "instance": instance,
        "base_url": inst["base_url"],
        "session_id": session_id,
        "bot": bot_name or inst["bot"],
        "user_id": user_id,
        "user": info.get("short_name") or ctx.get("user") or user_id[:8],
        "full_name": info.get("full_name") or ctx.get("full_name") or "",
        "role": ctx.get("role") or "",
        "memory": (summary["summary"] if summary and summary["summary"] else ""),
        "context": (summary["context_md"] if summary and summary["context_md"] else ""),
        "messages": messages,
    }


# ------------------------------------------------------------------ HTTP ----

@app.get("/api/overview")
def api_overview():
    return JSONResponse(overview(), headers={"Cache-Control": "no-store"})


@app.get("/api/session")
def api_session(instance: str = Query(...), session: str = Query(...)):
    return JSONResponse(session_detail(instance, session),
                        headers={"Cache-Control": "no-store"})


def _find_instance(name: str) -> dict[str, Any]:
    inst = next((i for i in load_instances() if i["name"] == name), None)
    if not inst:
        raise HTTPException(404, "instance not found")
    return inst


@app.get("/api/instance-config")
def get_instance_config(instance: str = Query(...)):
    inst = _find_instance(instance)
    cfg = json.loads((inst["dir"] / "config.json").read_text(encoding="utf-8"))
    ai = cfg.get("ai") or {}
    synx = cfg.get("synx") or {}
    key = str(ai.get("api_key") or "")
    return {
        "instance": inst["name"],
        "provider": ai.get("base_url") or "",
        "model": ai.get("model") or "",
        "temperature": ai.get("temperature", 0.2),
        "max_tokens": ai.get("max_tokens", 4000),
        "timeout": ai.get("timeout", 180),
        "has_key": bool(key),
        "key_hint": ("…" + key[-4:]) if len(key) > 8 else ("*" * len(key)),
        "synx_base_url": synx.get("base_url") or "",
        "projects": synx.get("projects") or [],
        "worker_unit": f"iirobot-bot@{inst['name']}.service",
    }


def _num(payload: dict, key: str, lo: float, hi: float, current):
    if key not in payload or payload[key] in (None, ""):
        return current, None
    try:
        value = float(payload[key])
    except Exception:
        return None, f"{key}: нужно число"
    if not lo <= value <= hi:
        return None, f"{key}: допустимо {lo}..{hi}"
    return (int(value) if value.is_integer() and key != "temperature" else value), None


@app.post("/api/instance-config")
def set_instance_config(payload: dict = Body(...)):
    name = str(payload.get("instance") or "")
    inst = _find_instance(name)
    path = inst["dir"] / "config.json"
    cfg = json.loads(path.read_text(encoding="utf-8"))
    ai = cfg.setdefault("ai", {})

    provider = payload.get("provider")
    if provider is not None:
        provider = str(provider).strip()
        if provider and not provider.startswith(("http://", "https://")):
            raise HTTPException(422, "provider: нужен http(s) URL")
        ai["base_url"] = provider
    model = payload.get("model")
    if model is not None:
        model = str(model).strip()
        if not model:
            raise HTTPException(422, "model: пусто")
        ai["model"] = model
    key = payload.get("api_key")
    if key is not None and str(key).strip():
        ai["api_key"] = str(key).strip()

    for field, lo, hi in (("temperature", 0, 2),
                          ("max_tokens", 1, 1_000_000),
                          ("timeout", 1, 3600)):
        value, err = _num(payload, field, lo, hi, ai.get(field))
        if err:
            raise HTTPException(422, err)
        if value is not None:
            ai[field] = value

    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass

    result = {"ok": True, "restart": None}
    if payload.get("restart"):
        unit = f"iirobot-bot@{inst['name']}.service"
        try:
            p = subprocess.run(["systemctl", "--user", "restart", unit],
                               capture_output=True, text=True, timeout=40)
            result["restart"] = {"ok": p.returncode == 0, "unit": unit,
                                 "output": (p.stderr or p.stdout or "")[-500:]}
        except FileNotFoundError:
            result["restart"] = {"ok": False, "unit": unit,
                                 "output": "systemctl недоступен: перезапустите воркер вручную"}
        except Exception as exc:
            result["restart"] = {"ok": False, "unit": unit, "output": str(exc)}
    return result


@app.get("/")
def index():
    return FileResponse(WEB / "index.html",
                        headers={"Cache-Control": "no-store"})


@app.get("/session")
def session_page():
    return FileResponse(WEB / "session.html",
                        headers={"Cache-Control": "no-store"})


@app.get("/app.js")
def app_js():
    return FileResponse(WEB / "app.js", media_type="text/javascript")


@app.get("/style.css")
def style_css():
    return FileResponse(WEB / "style.css", media_type="text/css")


@app.get("/session.js")
def session_js():
    return FileResponse(WEB / "session.js", media_type="text/javascript")


# ------------------------------------------------------------------- GUI ----

class MonitorApi:
    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")

    def open_session(self, instance: str, session_id: str, title: str = ""):
        try:
            import webview
            url = (f"{self.base_url}/session?instance={quote(instance)}"
                   f"&session={quote(session_id)}")
            config = json.loads(
                (DATA_ROOT / instance / "config.json").read_text(encoding="utf-8"))
            bot = ((json.loads((DATA_ROOT / instance / "bot_worker.json")
                               .read_text(encoding="utf-8")).get("bot") or {})
                   .get("short_name") or "p.robot")
            webview.create_window(
                title or f"{bot} · {instance}",
                url, width=1000, height=760, min_size=(640, 420),
                text_select=True, background_color="#101316")
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}


def free_port(start: int = 8780) -> int:
    for port in range(start, start + 100):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("no free port")


def wait_ready(url: str, timeout: float = 20) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with requests.get(url + "/api/overview", timeout=1) as r:
                if r.ok:
                    return True
        except Exception:
            time.sleep(0.15)
    return False


def main() -> int:
    global DATA_ROOT
    ap = argparse.ArgumentParser(description="iiRobot bot monitor")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--server-only", action="store_true")
    ap.add_argument("--data", default=str(DATA_ROOT))
    args = ap.parse_args()

    DATA_ROOT = Path(args.data).expanduser()
    if not DATA_ROOT.is_absolute():
        DATA_ROOT = ROOT / DATA_ROOT

    port = args.port or free_port()
    url = f"http://127.0.0.1:{port}"
    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="warning",
        access_log=False))
    threading.Thread(target=server.run, name="monitor-http", daemon=True).start()
    if not wait_ready(url):
        raise SystemExit("monitor HTTP did not start")
    print(f"iiRobot monitor: {url}")

    if args.server_only:
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        server.should_exit = True
        return 0

    try:
        import webview
    except Exception as exc:
        print(f"pywebview недоступен ({exc}); открываю сервер без окна")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        server.should_exit = True
        return 0

    webview.create_window("iiRobot Monitor", url, width=1460, height=920,
                          min_size=(980, 620), js_api=MonitorApi(url),
                          text_select=True, background_color="#101316")
    import platform
    gui = "gtk" if platform.system() == "Linux" else None
    if gui:
        webview.start(gui=gui, debug=False)
    else:
        webview.start(debug=False)
    server.should_exit = True
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
