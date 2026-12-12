"""Онлайн-статус робота в synx, пока запущен процесс.

Движок считает бота онлайн по heartbeat воркера. Локальное окно робота
(без воркера) тоже должно быть видно как online, поэтому раз в
`presence.interval_sec` отправляем `POST /api/bots/presence`.

Контракт движка — в `synx_engine/BOT_ONLINE_TASK.md`:

    POST /api/bots/presence
    {"source": "desktop"|"worker", "version": "1.1.0"}
    -> {"ok": true, "ttl_sec": 120}

Пока endpoint не развёрнут (404), модуль молчит и пробует реже, чтобы не
спамить лог; после обновления движка всё заработает без перезапуска окна.
"""
from __future__ import annotations

import threading
import time
from typing import Any

import synx as synx_mod

_STARTED = False
_LOCK = threading.Lock()


class PresenceHeartbeat:
    def __init__(self, cfg: dict[str, Any], version: str, logger=None):
        self.cfg = cfg
        self.version = version
        self.log = logger
        pres = cfg.get("presence") or {}
        self.enabled = pres.get("enabled", True) is not False
        self.interval = max(10, int(pres.get("interval_sec") or 25))
        self.source = str(pres.get("source") or "desktop")
        self.synx_cfg = cfg.get("synx") or {}
        self.stop_event = threading.Event()
        self._client_obj = None
        self._missing = False
        self._forbidden = False

    # ------------------------------------------------------------------
    def _client(self):
        if self._client_obj is None:
            self._client_obj = synx_mod.SynxClient(
                str(self.synx_cfg.get("base_url") or ""),
                self.synx_cfg.get("login") or None,
                self.synx_cfg.get("password") or None)
        return self._client_obj

    def _post(self) -> None:
        client = self._client()
        url = f"{client.base}/api/bots/presence"
        r = client.s.post(url, json={"source": self.source,
                                     "version": self.version}, timeout=15)
        # 404/405: движок ещё без endpoint (405 — путь перехвачен
        # динамическим /api/bots/{bot_id}, пока POST не добавлен).
        if r.status_code in (404, 405):
            if not self._missing:
                self._missing = True
                self._log("engine не знает /api/bots/presence — ждём обновления")
            return
        self._missing = False
        if r.status_code in (401, 403):
            # не бот или истекла сессия: пробуем перелогиниться паролем
            if not self._forbidden:
                self._log(f"presence: HTTP {r.status_code} {r.text[:120]}")
            self._forbidden = True
            if self.synx_cfg.get("password"):
                try:
                    client.login(str(self.synx_cfg.get("login") or ""),
                                 str(self.synx_cfg.get("password") or ""))
                    self._forbidden = False
                except Exception:
                    pass
            return
        self._forbidden = False
        if r.status_code >= 400:
            self._log(f"presence: HTTP {r.status_code} {r.text[:120]}")

    def _log(self, text: str) -> None:
        if self.log:
            self.log.info(text)

    def _loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                self._post()
            except Exception as exc:
                if self.log:
                    self.log.debug("presence: %s", exc)
            # 404 — движок старый: проверяем редко, чтобы подхватить обновление
            delay = min(300, self.interval * 12) if self._missing else self.interval
            self.stop_event.wait(delay)

    def start(self) -> None:
        if not self.enabled:
            return
        if not (self.synx_cfg.get("base_url")
                and (self.synx_cfg.get("token") or self.synx_cfg.get("password"))):
            return
        threading.Thread(target=self._loop, name="robot-presence",
                         daemon=True).start()


def start(cfg: dict[str, Any], version: str, logger=None) -> None:
    """Запустить heartbeat один раз на процесс (идемпотентно)."""
    global _STARTED
    with _LOCK:
        if _STARTED:
            return
        _STARTED = True
    PresenceHeartbeat(cfg, version, logger).start()
