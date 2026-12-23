#!/usr/bin/env python3
"""Заглушка локального чат-движка: /api/chat/*.

Обычный запрос отвечает сразу. Если в тексте есть «@slow» или «медленно» —
задание выполняется ~7 секунд, по пути добавляя этапы (для проверки
одного редактируемого сообщения и кнопки Stop).
"""
from __future__ import annotations

import argparse
import itertools
import time

import uvicorn
from fastapi import FastAPI, HTTPException

app = FastAPI(title="stub chat engine")
JOBS: dict[str, dict] = {}
_ids = itertools.count(1)
STAGES = ["Анализирую запрос...", "Ищу данные...", "Формирую ответ..."]


@app.get("/api/health")
def health():
    return {"ok": True, "stub": True}


def _last_line(text: str) -> str:
    lines = [x for x in str(text or "").splitlines() if x.strip()]
    return lines[-1][:120] if lines else ""


@app.post("/api/chat/send")
def send(payload: dict):
    jid = f"job{next(_ids)}"
    text = str(payload.get("text") or "")
    slow = ("@slow" in text) or ("медленно" in text.lower())
    job = {
        "id": jid,
        "status": "running" if slow else "done",
        "events": [],
        "error": None,
        "result": None,
        "_slow": slow,
        "_start": time.time(),
        "_stages": 0,
        "_text": _last_line(text),
    }
    if not slow:
        job["events"] = [{"type": "stage", "text": "Анализирую запрос...",
                          "seq": 1, "ts": time.time()}]
        job["result"] = {
            "messages": [
                {"role": "user", "content": text},
                {"role": "assistant", "content": "Тестовый ответ. Получено: " + _last_line(text)},
            ],
            "generated": [], "usage": {"input": 1234, "output": 56},
        }
    JOBS[jid] = job
    return {"ok": True, "job_id": jid}


@app.get("/api/chat/jobs/{jid}")
def job(jid: str):
    if jid not in JOBS:
        raise HTTPException(404, "job not found")
    j = JOBS[jid]
    if j["status"] == "running":
        elapsed = time.time() - j["_start"]
        if j["_slow"]:
            want = min(len(STAGES), int(elapsed // 1.8) + 1)
            while j["_stages"] < want:
                j["events"].append({"type": "stage", "text": STAGES[j["_stages"]],
                                    "seq": j["_stages"] + 1, "ts": time.time()})
                j["_stages"] += 1
            if elapsed >= 7.0:
                j["status"] = "done"
                j["result"] = {
                    "messages": [
                        {"role": "assistant",
                         "content": "Готово после ожидания. Запрос: " + j["_text"]},
                    ],
                    "generated": [], "usage": {"input": 1234, "output": 56},
                }
    return {k: v for k, v in j.items() if not k.startswith("_")}


@app.post("/api/chat/jobs/{jid}/stop")
def stop(jid: str):
    if jid not in JOBS:
        raise HTTPException(404, "job not found")
    j = JOBS[jid]
    if j["status"] == "running":
        j["status"] = "cancelled"
        j["error"] = "Прервано пользователем"
    return {k: v for k, v in j.items() if not k.startswith("_")}


@app.post("/api/chat/stop-all")
def stop_all():
    n = 0
    for j in JOBS.values():
        if j["status"] == "running":
            j["status"] = "cancelled"
            j["error"] = "Остановлено пользователем"
            n += 1
    return {"ok": True, "stopped": n, "stopped_all": True}


@app.get("/api/chat/service")
def service(session_id: str = "default", since: int = 0, limit: int = 200):
    return {"events": [], "last": int(since or 0)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8792)
    args = ap.parse_args()
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
