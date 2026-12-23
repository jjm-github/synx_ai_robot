#!/usr/bin/env python3
"""Бот-воркер synx — отдельный процесс для машины, где «живёт» бот.

Схема (см. BOT_WORKER_TASK.md в synx_engine):

    пользователь synx ──DM──► synx_engine ──push/pull──► этот воркер
                                              ▲              │
                                              └── DM-ответ ──┘

Воркер не содержит своей логики ответов: он передаёт текст локальному
чат-движку робота (`main.py --server-only`), который умеет все 57
инструментов. Диалог с каждым пользователем synx хранится в отдельной
сессии чата, поэтому история у всех своя.

Запуск:
    .venv/bin/python bot_worker.py --config data/bot_worker.json

Проверка без запуска сервера:
    .venv/bin/python bot_worker.py --check
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import logging
import mimetypes
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("IIROBOT_DATA_DIR") or (ROOT / "data")).expanduser()
UPLOADS = DATA_DIR / "chat" / "uploads"
DB_PATH = DATA_DIR / "bot_worker.sqlite3"
LOG_PATH = DATA_DIR / "logs" / "bot_worker.log"
DEFAULT_CONFIG_PATH = DATA_DIR / "bot_worker.json"
VERSION = "0.1.0"

DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "synx": {
        "base_url": "https://synks.ru",
        "token": "",          # Bearer-токен бота (api_tokens)
        "login": "",          # запасной вход по паролю
        "password": "",
        "verify_tls": True,
        "timeout": 60,
    },
    "bot": {"id": "", "short_name": ""},
    "worker": {
        "id": "",
        "secret": "",
        "kind": "push",
        "listen_host": "127.0.0.1",
        "listen_port": 8770,
        "public_url": "",     # что движок увидит как адрес воркера
    },
    "engine": {
        "url": "http://127.0.0.1:8790",
        "spawn": True,
        "spawn_timeout_sec": 120,
    },
    "poll": {"enabled": True, "interval_sec": 3, "limit": 20},
    "dialog": {
        "session_prefix": "synx:",
        "inject_context": True,
        "ack_message": True,
        "ack_text": "Принял, работаю…",
        "progress": True,
        "progress_every_sec": 25,
        "max_reply_chars": 3500,
        "max_job_sec": 3600,
        "keep_files": True,
    },
    "retention": {"days": 14},
    "hmac_window_sec": 300,
}


# ---------------------------------------------------------------- утилиты --

def deep_merge(base: dict, current: dict) -> dict:
    out = dict(base)
    for key, value in (current or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(path: Path) -> dict[str, Any]:
    if path.exists():
        try:
            current = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise SystemExit(f"не читается {path}: {exc}")
    else:
        current = {}
    cfg = deep_merge(DEFAULTS, current)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    return cfg


def save_config(path: Path, cfg: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    tmp.replace(path)


def setup_logging() -> logging.Logger:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("bot_worker")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
        fh = logging.FileHandler(LOG_PATH, encoding="utf-8")
        fh.setFormatter(fmt)
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        logger.addHandler(fh)
        logger.addHandler(sh)
    return logger


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def safe_name(value: str) -> str:
    name = Path(str(value or "file")).name
    return re.sub(r"[^A-Za-zА-Яа-я0-9_.-]+", "_", name) or "file"


def split_reply(text: str, limit: int) -> list[str]:
    """Режем длинный ответ по абзацам, чтобы влез в лимит сообщения."""
    text = (text or "").strip()
    if not text:
        return []
    if limit <= 0 or len(text) <= limit:
        return [text]
    chunks: list[str] = []
    current = ""
    for block in re.split(r"(\n\s*\n)", text):
        if not block:
            continue
        if len(current) + len(block) <= limit:
            current += block
            continue
        if current.strip():
            chunks.append(current.strip())
        while len(block) > limit:
            chunks.append(block[:limit])
            block = block[limit:]
        current = block
    if current.strip():
        chunks.append(current.strip())
    return chunks


# ------------------------------------------------------------------- БД ----

class Store:
    def __init__(self, path: Path):
        self.path = path
        self._local = threading.local()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=30)
            conn.row_factory = sqlite3.Row
            # journal_mode меняем только один раз в _init: повторный PRAGMA
            # на новом соединении может упереться в чужую транзакцию.
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
        return conn

    def _init(self) -> None:
        conn = self.conn()
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS pending (
                seq INTEGER PRIMARY KEY,
                payload TEXT NOT NULL,
                received_at TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                next_at REAL NOT NULL DEFAULT 0,
                last_error TEXT
            );
            CREATE TABLE IF NOT EXISTS seen (
                message_id TEXT PRIMARY KEY,
                seen_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS dialogs (
                user_id TEXT PRIMARY KEY,
                dialog_id TEXT,
                token TEXT,
                expires_at TEXT,
                project TEXT,
                scope_kind TEXT,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS cursors (
                name TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        conn.commit()

    def add_pending(self, seq: int, payload: dict[str, Any]) -> bool:
        conn = self.conn()
        try:
            conn.execute(
                "INSERT INTO pending (seq, payload, received_at) VALUES (?,?,?)",
                (int(seq), json.dumps(payload, ensure_ascii=False), now_iso()),
            )
            conn.commit()
            return True
        except sqlite3.IntegrityError:
            conn.rollback()
            return False

    def pending_count(self) -> int:
        row = self.conn().execute("SELECT count(*) AS n FROM pending").fetchone()
        return int(row["n"]) if row else 0

    def next_pending(self) -> sqlite3.Row | None:
        return self.conn().execute(
            "SELECT * FROM pending WHERE next_at <= ? ORDER BY seq LIMIT 1",
            (time.time(),),
        ).fetchone()

    def finish_pending(self, seq: int) -> None:
        conn = self.conn()
        conn.execute("DELETE FROM pending WHERE seq=?", (int(seq),))
        conn.commit()

    def fail_pending(self, seq: int, error: str, delay: float) -> int:
        conn = self.conn()
        conn.execute(
            "UPDATE pending SET attempts=attempts+1, next_at=?, last_error=? WHERE seq=?",
            (time.time() + delay, error[:1000], int(seq)),
        )
        conn.commit()
        row = conn.execute("SELECT attempts FROM pending WHERE seq=?", (int(seq),)).fetchone()
        return int(row["attempts"]) if row else 0

    def seen(self, message_id: str) -> bool:
        row = self.conn().execute(
            "SELECT 1 FROM seen WHERE message_id=?", (message_id,)
        ).fetchone()
        return row is not None

    def mark_seen(self, message_id: str) -> None:
        conn = self.conn()
        conn.execute(
            "INSERT OR IGNORE INTO seen (message_id, seen_at) VALUES (?,?)",
            (message_id, now_iso()),
        )
        conn.commit()

    def put_dialog(self, user_id: str, dialog: dict[str, Any],
                   scope: dict[str, Any] | None) -> None:
        conn = self.conn()
        scope = scope or {}
        conn.execute(
            """INSERT INTO dialogs (user_id, dialog_id, token, expires_at, project,
                                    scope_kind, updated_at)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(user_id) DO UPDATE SET
                 dialog_id=excluded.dialog_id, token=excluded.token,
                 expires_at=excluded.expires_at, project=excluded.project,
                 scope_kind=excluded.scope_kind, updated_at=excluded.updated_at""",
            (user_id, dialog.get("id"), dialog.get("token"),
             dialog.get("expires_at"), scope.get("alias") or scope.get("id"),
             scope.get("kind"), now_iso()),
        )
        conn.commit()

    def get_dialog(self, user_id: str) -> sqlite3.Row | None:
        return self.conn().execute(
            "SELECT * FROM dialogs WHERE user_id=?", (user_id,)
        ).fetchone()

    def cursor(self, name: str) -> int:
        row = self.conn().execute(
            "SELECT value FROM cursors WHERE name=?", (name,)
        ).fetchone()
        try:
            return int(row["value"]) if row else 0
        except Exception:
            return 0

    def set_cursor(self, name: str, value: int) -> None:
        conn = self.conn()
        conn.execute(
            "INSERT INTO cursors (name, value) VALUES (?,?) ON CONFLICT(name) "
            "DO UPDATE SET value=excluded.value",
            (name, str(int(value))),
        )
        conn.commit()

    def purge(self, days: int) -> None:
        if days <= 0:
            return
        conn = self.conn()
        conn.execute(
            "DELETE FROM seen WHERE julianday(seen_at) < julianday('now', ?)",
            (f"-{int(days)} days",),
        )
        conn.execute(
            "DELETE FROM dialogs WHERE julianday(updated_at) < julianday('now', ?)",
            (f"-{int(days)} days",),
        )
        conn.commit()


# ---------------------------------------------------------------- synx -----

class SynxError(RuntimeError):
    pass


class SynxBotClient:
    """HTTP-клиент бота. Bearer-токен предпочтительнее пароля."""

    def __init__(self, cfg: dict[str, Any]):
        synx = cfg["synx"]
        self.base = str(synx["base_url"]).rstrip("/")
        self.token = str(synx.get("token") or "")
        self.login_name = str(synx.get("login") or "")
        self.password = str(synx.get("password") or "")
        self.timeout = int(synx.get("timeout") or 60)
        self.s = requests.Session()
        self.s.verify = bool(synx.get("verify_tls", True))
        self.s.headers.update({"Accept": "application/json"})
        if not self.s.verify:
            requests.packages.urllib3.disable_warnings()

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = dict(extra or {})
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def request(self, method: str, path: str, **kwargs: Any) -> requests.Response:
        kwargs.setdefault("timeout", self.timeout)
        headers = dict(kwargs.pop("headers", {}) or {})
        headers.update(self._headers())
        r = self.s.request(method, f"{self.base}{path}", headers=headers, **kwargs)
        if r.status_code == 401 and self.password and not self.token:
            self.login()
            r = self.s.request(method, f"{self.base}{path}",
                               headers=self._headers(headers), **kwargs)
        return r

    def login(self) -> dict[str, Any]:
        if not self.login_name or not self.password:
            raise SynxError("не задан token и нет login/password")
        r = self.s.post(
            f"{self.base}/api/auth/login",
            json={"short_name": self.login_name, "password": self.password},
            timeout=self.timeout,
        )
        if r.status_code >= 400:
            raise SynxError(f"login {self.login_name}: {r.status_code} {r.text[:300]}")
        return r.json()

    def me(self) -> dict[str, Any]:
        r = self.request("GET", "/api/auth/me")
        if r.status_code >= 400:
            raise SynxError(f"me: {r.status_code} {r.text[:300]}")
        return r.json()

    def send_dm(self, user_id: str, body: str,
                files: list[Path] | None = None) -> dict[str, Any]:
        handles = []
        multipart = []
        try:
            for path in files or []:
                path = Path(path)
                if not path.is_file():
                    continue
                fh = path.open("rb")
                handles.append(fh)
                mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                multipart.append(("files", (path.name, fh, mime)))
            r = self.request(
                "POST", f"/api/direct/{user_id}/messages",
                data={"body": body},
                files=multipart or None,
            )
        finally:
            for fh in handles:
                try:
                    fh.close()
                except Exception:
                    pass
        if r.status_code >= 400:
            raise SynxError(f"send dm: {r.status_code} {r.text[:500]}")
        return r.json()

    def edit_dm(self, message_id: str, body: str) -> dict[str, Any]:
        r = self.request("PATCH", f"/api/direct/messages/{message_id}",
                         json={"body": body})
        if r.status_code >= 400:
            raise SynxError(f"edit dm: {r.status_code} {r.text[:300]}")
        return r.json()

    def control_stop(self, dialog_id: str) -> bool | None:
        """True/False — запрошен ли стоп; None — endpoint не поддержан."""
        try:
            r = self.request("GET", f"/api/bots/dialogs/{dialog_id}/control",
                             timeout=10)
        except Exception:
            return None
        if r.status_code in (404, 405):
            return None
        if r.status_code >= 400:
            return False
        try:
            return bool((r.json() or {}).get("stop"))
        except Exception:
            return False

    def control_ack(self, dialog_id: str) -> None:
        try:
            self.request("POST", f"/api/bots/dialogs/{dialog_id}/control/ack",
                         timeout=10)
        except Exception:
            pass

    def download(self, url: str, dst: Path) -> Path:
        dst.parent.mkdir(parents=True, exist_ok=True)
        r = self.request("GET", url, stream=True)
        if r.status_code >= 400:
            raise SynxError(f"download {url}: {r.status_code}")
        with dst.open("wb") as fh:
            for chunk in r.iter_content(1 << 20):
                if chunk:
                    fh.write(chunk)
        return dst

    def typing(self, dialog_id: str) -> None:
        if not dialog_id:
            return
        try:
            self.request("POST", f"/api/bots/dialogs/{dialog_id}/typing")
        except Exception:
            pass

    def refresh_dialog(self, dialog_id: str) -> dict[str, Any] | None:
        r = self.request("POST", f"/api/bots/dialogs/{dialog_id}/token")
        if r.status_code >= 400:
            return None
        return r.json()

    def register_worker(self, url: str, kind: str) -> dict[str, Any]:
        r = self.request("POST", "/api/bots/workers/register",
                         json={"url": url, "kind": kind, "version": VERSION})
        if r.status_code >= 400:
            raise SynxError(f"register: {r.status_code} {r.text[:300]}")
        return r.json()

    def heartbeat(self, worker_id: str) -> dict[str, Any]:
        r = self.request("POST", f"/api/bots/workers/{worker_id}/heartbeat",
                         json={"version": VERSION, "status": "online"})
        if r.status_code >= 400:
            raise SynxError(f"heartbeat: {r.status_code} {r.text[:300]}")
        return r.json()

    def inbox(self, after: int, limit: int) -> dict[str, Any]:
        r = self.request("GET", f"/api/bots/inbox?after={int(after)}&limit={int(limit)}")
        if r.status_code >= 400:
            raise SynxError(f"inbox: {r.status_code} {r.text[:300]}")
        return r.json()

    def ack(self, seq: int) -> None:
        try:
            self.request("POST", f"/api/bots/inbox/{int(seq)}/ack")
        except Exception:
            pass


# --------------------------------------------------------------- engine ----

class ChatEngine:
    """Клиент локального чат-движка (тот же процесс, что и у окна робота)."""

    def __init__(self, base_url: str, logger: logging.Logger):
        self.base = base_url.rstrip("/")
        self.log = logger
        self.s = requests.Session()

    def healthy(self) -> bool:
        try:
            r = self.s.get(f"{self.base}/api/health", timeout=2)
            return r.status_code == 200
        except Exception:
            return False

    def send(self, session_id: str, text: str,
             images: list[dict[str, Any]],
             delegation: dict[str, Any] | None) -> str:
        r = self.s.post(
            f"{self.base}/api/chat/send",
            json={"session_id": session_id, "text": text, "images": images,
                  "delegation": delegation},
            timeout=60,
        )
        if r.status_code >= 400:
            raise RuntimeError(f"chat send: {r.status_code} {r.text[:500]}")
        return str(r.json()["job_id"])

    def job(self, job_id: str) -> dict[str, Any]:
        r = self.s.get(f"{self.base}/api/chat/jobs/{job_id}", timeout=30)
        if r.status_code >= 400:
            raise RuntimeError(f"chat job: {r.status_code} {r.text[:300]}")
        return r.json()

    def stop(self, job_id: str) -> None:
        try:
            self.s.post(f"{self.base}/api/chat/jobs/{job_id}/stop", timeout=10)
        except Exception:
            pass

    def stop_all(self) -> None:
        """Глобальный Stop: все задания и любые обращения к модели."""
        try:
            self.s.post(f"{self.base}/api/chat/stop-all", timeout=10)
        except Exception:
            pass

    def service(self, session_id: str, since: int = 0, limit: int = 50) -> dict[str, Any]:
        try:
            r = self.s.get(f"{self.base}/api/chat/service",
                           params={"session_id": session_id, "since": int(since),
                                   "limit": int(limit)}, timeout=10)
            if r.status_code >= 400:
                return {}
            return r.json()
        except Exception:
            return {}

    def service_last(self, session_id: str) -> int:
        try:
            return int(self.service(session_id, 0, 1).get("last") or 0)
        except Exception:
            return 0


# --------------------------------------------------------------- worker ----

class BotWorker:
    def __init__(self, cfg: dict[str, Any], cfg_path: Path,
                 logger: logging.Logger):
        self.cfg = cfg
        self.cfg_path = cfg_path
        self.log = logger
        self.store = Store(DB_PATH)
        self.synx = SynxBotClient(cfg)
        self.engine = ChatEngine(cfg["engine"]["url"], logger)
        self.engine_proc: subprocess.Popen | None = None
        self.stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._hb: threading.Thread | None = None
        self._pull: threading.Thread | None = None
        self._purge: threading.Thread | None = None
        self._control_ok = False
        self._control_checked = 0.0

    # --- жизненный цикл ---------------------------------------------------

    def start(self) -> None:
        self._ensure_engine()
        self._ensure_registration()
        self._thread = threading.Thread(target=self._loop, name="bot-jobs", daemon=True)
        self._thread.start()
        self._hb = threading.Thread(target=self._heartbeat_loop, name="bot-heartbeat",
                                    daemon=True)
        self._hb.start()
        if self.cfg["poll"]["enabled"]:
            self._pull = threading.Thread(target=self._pull_loop, name="bot-pull",
                                          daemon=True)
            self._pull.start()
        self._purge = threading.Thread(target=self._purge_loop, name="bot-purge",
                                       daemon=True)
        self._purge.start()
        self.log.info("воркер запущен (bot=%s)", self.cfg["bot"].get("short_name") or "?")

    def stop(self) -> None:
        self.stop_event.set()
        if self.engine_proc is not None:
            try:
                self.engine_proc.terminate()
                self.engine_proc.wait(timeout=10)
            except Exception:
                try:
                    self.engine_proc.kill()
                except Exception:
                    pass

    def _ensure_engine(self) -> None:
        if self.engine.healthy():
            return
        if not self.cfg["engine"].get("spawn", True):
            raise SystemExit(f"чат-движок недоступен: {self.engine.base}")
        port = urlparse(self.engine.base).port or 8790
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        log = (LOG_PATH.parent / "engine.log").open("ab")
        env = {**os.environ, "IIROBOT_NO_GATEWAY": "1",
               "IIROBOT_NO_SCAN": "1"}
        self.engine_proc = subprocess.Popen(
            [sys.executable, "main.py", "--server-only", "--port", str(port),
             "--host", "127.0.0.1"],
            cwd=str(ROOT), env=env, stdin=subprocess.DEVNULL,
            stdout=log, stderr=log,
        )
        deadline = time.time() + int(self.cfg["engine"].get("spawn_timeout_sec", 120))
        while time.time() < deadline:
            if self.engine.healthy():
                self.log.info("чат-движок запущен на %s", self.engine.base)
                return
            if self.engine_proc.poll() is not None:
                raise SystemExit("чат-движок завершился при старте; см. engine.log")
            time.sleep(0.5)
        raise SystemExit("чат-движок не поднялся за отведённое время")

    def _ensure_registration(self) -> None:
        worker = self.cfg["worker"]
        if worker.get("id"):
            return
        url = str(worker.get("public_url") or "").strip()
        if not url:
            self.log.warning("worker.public_url пуст — регистрация пропущена (pull-режим)")
            return
        data = self.synx.register_worker(url, str(worker.get("kind") or "push"))
        worker["id"] = str(data.get("worker_id") or "")
        worker["secret"] = str(data.get("secret") or "")
        save_config(self.cfg_path, self.cfg)
        self.log.info("воркер зарегистрирован: %s", worker["id"])

    # --- очередь ----------------------------------------------------------

    def _loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                row = self.store.next_pending()
            except Exception as exc:
                self.log.error("очередь недоступна: %s", exc)
                time.sleep(2)
                continue
            if row is None:
                time.sleep(0.4)
                continue
            seq = int(row["seq"])
            try:
                payload = json.loads(row["payload"])
            except Exception as exc:
                self.log.error("битый payload seq=%s: %s", seq, exc)
                self.store.finish_pending(seq)
                continue
            try:
                self.process(payload)
                self.store.finish_pending(seq)
                self.synx.ack(seq)
            except Exception as exc:
                delay = min(600, 5 * (2 ** min(int(row["attempts"]), 6)))
                try:
                    attempts = self.store.fail_pending(seq, str(exc), delay)
                    self.log.error("seq=%s ошибка (%s): %s", seq, attempts, exc)
                    if attempts >= 6:
                        self._reply_error(payload, exc)
                        self.store.finish_pending(seq)
                        self.synx.ack(seq)
                except Exception as inner:
                    # сбой обработчика ошибки не должен убивать очередь
                    self.log.error("seq=%s не удалось отложить: %s", seq, inner)
                    time.sleep(2)

    def _pull_loop(self) -> None:
        interval = max(1, int(self.cfg["poll"]["interval_sec"]))
        limit = max(1, int(self.cfg["poll"]["limit"]))
        while not self.stop_event.is_set():
            try:
                cursor = self.store.cursor("inbox")
                data = self.synx.inbox(cursor, limit)
                for item in data.get("items") or []:
                    seq = int(item.get("seq") or 0)
                    if seq:
                        self.store.add_pending(seq, item)
                        if seq > cursor:
                            cursor = seq
                            self.store.set_cursor("inbox", cursor)
            except Exception as exc:
                self.log.debug("pull: %s", exc)
            self.stop_event.wait(interval)

    def _heartbeat_loop(self) -> None:
        while not self.stop_event.is_set():
            worker_id = str(self.cfg["worker"].get("id") or "")
            if not worker_id:
                try:
                    self._ensure_registration()
                except Exception as exc:
                    self.log.debug("register: %s", exc)
            else:
                try:
                    self.synx.heartbeat(worker_id)
                except Exception as exc:
                    text = str(exc)
                    self.log.debug("heartbeat: %s", text)
                    if "404" in text:
                        # строку воркера удалили на сервере — регистрируемся заново
                        self.cfg["worker"]["id"] = ""
                        self.cfg["worker"]["secret"] = ""
                        save_config(self.cfg_path, self.cfg)
            # 20 с: при TTL 2 минуты остаётся два шанса на сетевой сбой
            self.stop_event.wait(20)

    def _purge_loop(self) -> None:
        days = int(self.cfg["retention"].get("days") or 0)
        while not self.stop_event.is_set():
            try:
                self.store.purge(days)
            except Exception as exc:
                self.log.debug("purge: %s", exc)
            self.stop_event.wait(6 * 3600)

    # --- обработка сообщения ----------------------------------------------

    def _session_id(self, payload: dict[str, Any]) -> str:
        user = payload.get("user") or {}
        bot = payload.get("bot") or {}
        prefix = str(self.cfg["dialog"].get("session_prefix") or "synx:")
        bot_name = str(bot.get("short_name") or self.cfg["bot"].get("short_name") or "bot")
        return f"{prefix}{bot_name}:{user.get('id')}"

    def _download_attachments(self, payload: dict[str, Any]) -> tuple[list[dict], str]:
        images: list[dict] = []
        notes: list[str] = []
        message = payload.get("message") or {}
        for att in message.get("attachments") or []:
            url = str(att.get("url") or "")
            file_id = str(att.get("id") or "")
            name = safe_name(str(att.get("name") or file_id or "file"))
            mime = str(att.get("mime") or "")
            if not url:
                continue
            dst = UPLOADS / f"{uuid.uuid4().hex[:12]}_{name}"
            try:
                self.synx.download(url, dst)
            except Exception as exc:
                notes.append(f"[вложение не скачалось: {name} — {exc}]")
                continue
            if mime.startswith("image/") or dst.suffix.lower() in {
                ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"
            }:
                if dst.suffix.lower() not in {
                    ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"
                }:
                    ext = (mimetypes.guess_extension(
                        (mime or "image/png").split(";")[0].strip())
                        or ".png")
                    new_dst = dst.with_suffix(ext)
                    try:
                        dst.rename(new_dst)
                        dst = new_dst
                    except Exception:
                        pass
                images.append({"name": name, "path": str(dst),
                               "url": f"/api/chat/file/uploads/{dst.name}",
                               "mime": mime or "image/png", "kind": "image"})
            else:
                notes.append(f"[вложение: {name} — локально {dst}]")
        return images, "\n".join(notes)

    def _engine_config(self) -> dict[str, Any]:
        """Конфиг движка этого воркера (IIROBOT_CONFIG), не общий."""
        path = os.environ.get("IIROBOT_CONFIG") or str(ROOT / "config.json")
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _instance_host(self) -> str:
        base = str(self.cfg["synx"].get("base_url") or "")
        return urlparse(base).hostname or base

    def _context(self, payload: dict[str, Any]) -> str:
        if not self.cfg["dialog"].get("inject_context", True):
            return ""
        user = payload.get("user") or {}
        scope = payload.get("scope") or {}
        projects = (self._engine_config().get("synx") or {}).get("projects") or []
        lines = [
            "[Контекст synx]",
            f"Инстанс: {self._instance_host()}",
            f"Работай только с этим инстансом и его проектами: "
            f"{', '.join(projects) or '—'}.",
            f"Бот: {payload.get('bot', {}).get('short_name') or '?'}",
            f"Область: {scope.get('kind') or '?'} "
            f"{scope.get('name') or scope.get('alias') or scope.get('id') or ''}".strip(),
            f"Пользователь: {user.get('short_name') or '?'} "
            f"({user.get('full_name') or '—'}, {user.get('permission_group') or '—'})",
        ]
        if scope.get("kind") == "project":
            lines.insert(3, f"Проект: {scope.get('alias') or scope.get('name') or scope.get('id')}")
        return "\n".join(lines)

    def _typing_loop(self, dialog_id: str, done: threading.Event) -> None:
        # TTL на сервере 6 с — пингуем чаще, чтобы «печатает…» и кнопка Stop
        # не мигали.
        while not self.stop_event.is_set() and not done.is_set():
            self.synx.typing(dialog_id)
            if done.wait(3):
                return

    def _bot_message_id(self, data: dict[str, Any], bot_id: str) -> str:
        for c in reversed(data.get("comments") or []):
            if str(c.get("author_id") or "") == str(bot_id) and c.get("id"):
                return str(c["id"])
        return ""

    def _edit_message(self, message_id: str, body: str) -> bool:
        if not message_id:
            return False
        try:
            self.synx.edit_dm(message_id, body)
            return True
        except Exception as exc:
            self.log.debug("edit dm: %s", exc)
            return False

    def _stop_requested(self, dialog_id: str) -> bool:
        now = time.time()
        if not self._control_ok and now - self._control_checked < 30:
            return False
        res = self.synx.control_stop(dialog_id)
        self._control_checked = now
        if res is None:
            self._control_ok = False
            return False
        self._control_ok = True
        return bool(res)

    def _stage_fmt(self, text: str) -> str:
        """Курсив для нового engine (есть control-endpoint), иначе простой текст."""
        return f"*{text}*" if self._control_ok else str(text)

    @staticmethod
    def _fmt_tokens(n: int) -> str:
        try:
            return f"{int(n):,}".replace(",", " ")
        except Exception:
            return str(n)

    def _usage_from_job(self, job: dict[str, Any]) -> tuple[int, int]:
        result = job.get("result") or {}
        usage = result.get("usage") or {}
        tin = int(usage.get("input") or 0)
        tout = int(usage.get("output") or 0)
        if not (tin or tout):
            for evt in job.get("events") or []:
                if isinstance(evt, dict) and evt.get("type") == "step_usage":
                    tin += int(evt.get("input") or 0)
                    tout += int(evt.get("output") or 0)
        return tin, tout

    def _token_line(self, tin: int, tout: int) -> str:
        if not (tin or tout):
            return ""
        return self._stage_fmt(
            f"⚙ токены: вход {self._fmt_tokens(tin)}, выход {self._fmt_tokens(tout)}")

    def _watch_background_tokens(self, user_id: str, message_id: str,
                                 session_id: str, baseline: int,
                                 base_body: str) -> None:
        """Дописать в сообщение сервисные строки о фоновом расходе токенов."""
        if not message_id:
            return
        seen: set[int] = set()
        deadline = time.time() + 45
        while time.time() < deadline and not self.stop_event.is_set():
            data = self.engine.service(session_id, baseline, 50)
            events = data.get("events") or []
            lines: list[str] = []
            new_any = False
            for ev in events:
                try:
                    eid = int(ev.get("id") or 0)
                except Exception:
                    eid = 0
                if not eid or eid in seen or eid <= baseline:
                    continue
                if str(ev.get("label") or "") == "ответ в чате":
                    continue
                tin = int(ev.get("tokens_in") or 0)
                tout = int(ev.get("tokens_out") or 0)
                if not (tin or tout):
                    continue
                seen.add(eid)
                new_any = True
                label = str(ev.get("label") or "фон")
                lines.append(self._stage_fmt(
                    f"⚙ {label}: вход {self._fmt_tokens(tin)}, "
                    f"выход {self._fmt_tokens(tout)}"))
            if lines:
                self._edit_message(message_id,
                                   (base_body + "\n\n" + "\n".join(lines)).strip())
            if new_any:
                break
            time.sleep(2)

    def _finalize_message(self, user_id: str, message_id: str,
                          body: str, files: list[Path]) -> None:
        limit = int(self.cfg["dialog"].get("max_reply_chars") or 3500)
        chunks = split_reply(body, limit)
        if not chunks and files:
            chunks = [""]
        if not chunks:
            chunks = ["Готово."]
        if not message_id or not self._edit_message(message_id, chunks[0]):
            self._send_reply(user_id, body, files)
            return
        rest = chunks[1:]
        for idx, chunk in enumerate(rest):
            last = idx == len(rest) - 1
            self.synx.send_dm(user_id, chunk, files if last else None)
        if files and not rest:
            self.synx.send_dm(user_id, "", files)

    def process(self, payload: dict[str, Any]) -> None:
        message = payload.get("message") or {}
        message_id = str(message.get("id") or "")
        if not message_id:
            return
        if self.store.seen(message_id):
            return

        user = payload.get("user") or {}
        user_id = str(user.get("id") or "")
        if not user_id:
            return
        dialog = payload.get("dialog") or {}
        dialog_id = str(dialog.get("id") or "")
        bot = payload.get("bot") or {}
        bot_id = str(bot.get("id") or self.cfg["bot"].get("id") or "")
        self.store.put_dialog(user_id, dialog, payload.get("scope") or {})

        text = str(message.get("body") or "").strip()
        images, notes = self._download_attachments(payload)
        context = self._context(payload)
        full_text = "\n\n".join(part for part in (context, text, notes) if part)
        if not full_text:
            full_text = "(пустое сообщение)"

        delegation = {"token": dialog.get("token"), "dialog_id": dialog_id}

        typing_done = threading.Event()
        if dialog_id:
            threading.Thread(target=self._typing_loop, args=(dialog_id, typing_done),
                             daemon=True).start()
            # стоп, оставшийся с прошлого хода, не должен прервать новый
            self.synx.control_ack(dialog_id)
            # заодно узнаём, поддерживает ли движок control/Stop
            self._stop_requested(dialog_id)

        # Одно сообщение на весь ход: этапы дописываются в него курсивом,
        # в конце оно заменяется ответом.
        try:
            sent = self.synx.send_dm(user_id, self._stage_fmt("Анализирую запрос…"))
            reply_id = self._bot_message_id(sent, bot_id)
        except Exception:
            typing_done.set()
            raise

        session_id = self._session_id(payload)
        service_baseline = self.engine.service_last(session_id)
        try:
            job_id = self.engine.send(session_id, full_text, images,
                                      delegation)
        except Exception:
            typing_done.set()
            self._edit_message(reply_id, "*Не удалось запустить задачу.*")
            raise
        self.log.info("job %s: %s / %s", job_id, user.get("short_name"), text[:200])

        started = time.time()
        stages: list[str] = []
        seen_stages: set[str] = set()
        last_edit = 0.0
        stop_sent = False
        result: dict[str, Any] | None = None
        while True:
            if not stop_sent and self.stop_event.is_set():
                self.engine.stop_all()
                stop_sent = True
                typing_done.set()
            if not stop_sent and dialog_id and self._stop_requested(dialog_id):
                self.log.info("job %s: запрошен Stop", job_id)
                # Глобальный Stop: останавливаем все задания и фоновые вызовы модели
                self.engine.stop_all()
                stop_sent = True
                typing_done.set()
            job = self.engine.job(job_id)
            status = str(job.get("status") or "")
            if status in ("done", "error", "cancelled"):
                result = job
                break
            if time.time() - started > int(self.cfg["dialog"].get("max_job_sec", 3600)):
                self.engine.stop_all()
                raise RuntimeError("превышено время выполнения задания")
            if not stop_sent:
                changed = False
                for evt in job.get("events") or []:
                    if (isinstance(evt, dict) and evt.get("type") == "stage"
                            and evt.get("text")):
                        raw = str(evt["text"]).strip()
                        key = raw.rstrip(".… ").lower()
                        if key and key not in seen_stages:
                            seen_stages.add(key)
                            stages.append(raw)
                            changed = True
                if changed and time.time() - last_edit >= 0.5:
                    progress = "\n".join(self._stage_fmt(s) for s in stages[-12:])
                    if self._edit_message(reply_id, progress):
                        last_edit = time.time()
            time.sleep(1)

        if result is None:
            raise RuntimeError("нет результата задания")
        typing_done.set()
        tin, tout = self._usage_from_job(result)
        token_line = self._token_line(tin, tout)
        if stop_sent or result.get("status") == "cancelled":
            text = self._stage_fmt("Остановлено.")
            if token_line:
                text = text + "\n\n" + token_line
            self._edit_message(reply_id, text)
            if dialog_id:
                self.synx.control_ack(dialog_id)
            self.store.mark_seen(message_id)
            return
        if result.get("status") != "done":
            raise RuntimeError(str(result.get("error") or result.get("status")))

        payload_result = result.get("result") or {}
        body, generated = self._extract_result(payload_result)
        images = self._collect_images(payload_result)
        files = (generated + images)[:10]
        if not body and not files:
            body = "Готово."
        if token_line:
            body = (body.rstrip() + "\n\n" + token_line).strip()
        self._finalize_message(user_id, reply_id, body, files)
        self.store.mark_seen(message_id)
        if reply_id and not self.stop_event.is_set():
            threading.Thread(
                target=self._watch_background_tokens,
                args=(user_id, reply_id, session_id, service_baseline, body),
                daemon=True, name="bot-service-watch").start()

    def _download_web_image(self, url: str, dst: Path,
                            referer: str = "") -> Path:
        """Скачать картинку из интернета с браузерными заголовками и лимитом."""
        headers = {
            "User-Agent": ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                           "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
            "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
        }
        if referer:
            headers["Referer"] = referer
        r = requests.get(url, headers=headers, timeout=30, stream=True)
        if r.status_code >= 400:
            raise SynxError(f"image {url}: HTTP {r.status_code}")
        ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype and not ctype.startswith("image/"):
            raise SynxError(f"image {url}: не картинка ({ctype})")
        known = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
        ext = ""
        if ctype.startswith("image/"):
            ext = mimetypes.guess_extension(ctype) or ""
            if ext == ".jpe":
                ext = ".jpg"
        if ext:
            if dst.suffix.lower() != ext:
                dst = dst.with_suffix(ext)
        elif dst.suffix.lower() not in known:
            dst = dst.with_suffix(".jpg")
        limit = 25 * 1024 * 1024
        size = 0
        try:
            with dst.open("wb") as fh:
                for chunk in r.iter_content(1 << 16):
                    if not chunk:
                        continue
                    size += len(chunk)
                    if size > limit:
                        raise SynxError(f"image too large: {url}")
                    fh.write(chunk)
            if size == 0:
                raise SynxError(f"empty image: {url}")
        except Exception:
            try:
                dst.unlink(missing_ok=True)
            except Exception:
                pass
            raise
        return dst

    def _collect_images(self, result: dict[str, Any]) -> list[Path]:
        """Картинки из artifact-событий (chat_show_image, версии и т.п.)."""
        out: list[Path] = []
        seen: set[str] = set()
        for evt in result.get("stages") or []:
            if not isinstance(evt, dict):
                continue
            if evt.get("type") != "artifact" or evt.get("artifact") != "image":
                continue
            path = str(evt.get("path") or "")
            url = str(evt.get("url") or "")
            referer = str(evt.get("referer") or "")
            thumb = str(evt.get("thumbnail") or "")
            dst: Path | None = None
            if path and Path(path).is_file():
                dst = Path(path)
            elif url:
                name = safe_name(Path(urlparse(url).path).name or "image")
                base_dst = UPLOADS / f"{uuid.uuid4().hex[:12]}_{name}"
                UPLOADS.mkdir(parents=True, exist_ok=True)
                if url.startswith("/"):
                    try:
                        dst = self.synx.download(url, base_dst)
                    except Exception as exc:
                        self.log.warning("картинка %s: %s", url, exc)
                        dst = None
                else:
                    last_err = ""
                    attempts = [(url, referer), (url, "")]
                    if thumb:
                        attempts.append((thumb, "https://www.bing.com/"))
                    for try_url, ref in attempts:
                        try:
                            dst = self._download_web_image(try_url, base_dst,
                                                           referer=ref)
                            last_err = ""
                            break
                        except Exception as exc:
                            last_err = str(exc)
                            dst = None
                    if dst is None:
                        self.log.warning("картинка %s: %s", url, last_err)
            if dst and dst.is_file():
                key = str(dst.resolve())
                if key not in seen:
                    seen.add(key)
                    out.append(dst)
        return out[:5]

    def _extract_result(self, result: dict[str, Any]) -> tuple[str, list[Path]]:
        messages = result.get("messages") or []
        body = ""
        for msg in reversed(messages):
            if msg.get("role") == "assistant" and (msg.get("content") or "").strip():
                body = str(msg["content"]).strip()
                break
        files: list[Path] = []
        for item in result.get("generated") or []:
            path = Path(str(item.get("path") or ""))
            if path.is_file():
                files.append(path)
        return body, files

    def _send_reply(self, user_id: str, body: str, files: list[Path]) -> None:
        limit = int(self.cfg["dialog"].get("max_reply_chars") or 3500)
        chunks = split_reply(body, limit)
        if not chunks and files:
            chunks = [""]
        for idx, chunk in enumerate(chunks):
            last = idx == len(chunks) - 1
            self.synx.send_dm(user_id, chunk, files if last else None)
        if not chunks and not files:
            self.synx.send_dm(user_id, "Готово.")

    def _reply_error(self, payload: dict[str, Any], exc: Exception) -> None:
        user = payload.get("user") or {}
        user_id = str(user.get("id") or "")
        if not user_id:
            return
        text = f"Не смог выполнить запрос: {exc}"[:1500]
        try:
            self.synx.send_dm(user_id, text)
        except Exception:
            pass


# ----------------------------------------------------------------- HTTP ----

def create_app(worker: BotWorker) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        worker.start()
        try:
            yield
        finally:
            worker.stop()

    app = FastAPI(title="iiRobot bot worker", version=VERSION, lifespan=lifespan)

    @app.get("/health")
    def health():
        return {"ok": True, "version": VERSION,
                "bot": worker.cfg["bot"].get("short_name"),
                "worker": worker.cfg["worker"].get("id"),
                "pending": worker.store.pending_count()}

    @app.post("/synx/inbox")
    async def inbox(request: Request):
        raw = await request.body()
        secret = str(worker.cfg["worker"].get("secret") or "")
        if secret:
            ts = request.headers.get("x-synx-timestamp", "")
            sig = request.headers.get("x-synx-signature", "")
            if not ts or not sig:
                raise HTTPException(401, "missing signature")
            try:
                skew = abs(time.time() - int(ts))
            except Exception:
                skew = 10 ** 9
            if skew > int(worker.cfg.get("hmac_window_sec", 300)):
                raise HTTPException(401, "stale timestamp")
            expected = hmac.new(secret.encode(), f"{ts}.".encode() + raw,
                                hashlib.sha256).hexdigest()
            if not hmac.compare_digest(expected, sig):
                raise HTTPException(401, "bad signature")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            raise HTTPException(400, "bad json")
        seq = int(payload.get("seq") or 0)
        if not seq:
            raise HTTPException(400, "missing seq")
        worker.store.add_pending(seq, payload)
        return {"ok": True}

    return app


def main() -> int:
    ap = argparse.ArgumentParser(description="synx bot worker")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    ap.add_argument("--check", action="store_true",
                    help="проверить конфиг, вход в synx и движок, затем выйти")
    ap.add_argument("--no-engine-spawn", action="store_true")
    ap.add_argument("--enable", action="store_true",
                    help="включить режим воркера в конфиге и выйти")
    ap.add_argument("--disable", action="store_true",
                    help="выключить режим воркера в конфиге и выйти")
    args = ap.parse_args()

    logger = setup_logging()
    cfg_path = Path(args.config).expanduser()
    cfg = load_config(cfg_path)
    if args.enable or args.disable:
        cfg["enabled"] = bool(args.enable and not args.disable)
        save_config(cfg_path, cfg)
        print(f"bot_worker: enabled={cfg['enabled']} ({cfg_path})")
        return 0
    if args.no_engine_spawn:
        cfg["engine"]["spawn"] = False
    if not cfg.get("enabled", True):
        print(f"bot_worker: выключен в {cfg_path} (enabled=false). "
              "Включить: --enable")
        return 0

    worker = BotWorker(cfg, cfg_path, logger)

    if args.check:
        try:
            me = worker.synx.me()
            print("synx:", json.dumps(me, ensure_ascii=False)[:300])
        except Exception as exc:
            print("synx FAIL:", exc)
        if not worker.engine.healthy():
            print("engine FAIL:", worker.engine.base)
        else:
            print("engine OK:", worker.engine.base)
        ecfg = worker._engine_config()
        ai = ecfg.get("ai") or {}
        print("LLM:", ai.get("base_url"), "| model:", ai.get("model"),
              "| key:", "есть" if ai.get("api_key") else "нет")
        print("projects:", ", ".join((ecfg.get("synx") or {}).get("projects") or []) or "—")
        print("pending:", worker.store.next_pending() is not None)
        return 0

    app = create_app(worker)
    host = str(cfg["worker"].get("listen_host") or "127.0.0.1")
    port = int(cfg["worker"].get("listen_port") or 8770)
    try:
        uvicorn.run(app, host=host, port=port, log_level="warning")
    finally:
        worker.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
