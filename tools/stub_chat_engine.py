#!/usr/bin/env python3
"""Заглушка локального чат-движка: мгновенно отвечает на /api/chat/*.

Нужна для проверки транспорта бот-воркера без LLM и без запуска всего
робота:
    python3 tools/stub_chat_engine.py --port 8792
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


@app.get("/api/health")
def health():
    return {"ok": True, "stub": True}


@app.post("/api/chat/send")
def send(payload: dict):
    jid = f"job{next(_ids)}"
    text = str(payload.get("text") or "")
    JOBS[jid] = {
        "id": jid,
        "status": "done",
        "events": [{"type": "stage", "text": "Анализирую запрос...", "seq": 1,
                    "ts": time.time()}],
        "error": None,
        "result": {
            "messages": [
                {"role": "user", "content": text},
                {"role": "assistant",
                 "content": "Тестовый ответ. Получено: " + text.splitlines()[-1][:120]},
            ],
            "generated": [],
            "usage": {"input": 0, "output": 0},
        },
    }
    return {"ok": True, "job_id": jid}


@app.get("/api/chat/jobs/{jid}")
def job(jid: str):
    if jid not in JOBS:
        raise HTTPException(404, "job not found")
    return JOBS[jid]


@app.post("/api/chat/jobs/{jid}/stop")
def stop(jid: str):
    if jid not in JOBS:
        raise HTTPException(404, "job not found")
    JOBS[jid]["status"] = "cancelled"
    return JOBS[jid]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8792)
    args = ap.parse_args()
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
