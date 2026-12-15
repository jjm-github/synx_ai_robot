#!/usr/bin/env python3
"""Заглушка synx_engine для локальной проверки бот-воркера.

Реализует только контракт из BOT_WORKER_TASK.md:
регистрация воркера, heartbeat, inbox/ack, typing, отправка DM,
и админский /admin/dm — «пользователь написал боту» с push на воркер.

Запуск:
    python3 tools/mock_synx_bot.py --port 8899 \
        --worker-url http://127.0.0.1:8771 --secret test-secret
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import requests
import uvicorn
from fastapi import Body, FastAPI, Form, HTTPException, Request, UploadFile, File
from fastapi.responses import JSONResponse

BOT = {"id": "bot1", "short_name": "p.robot.test", "full_name": "Test Bot",
       "permission_group": "coordinator"}
USER = {"id": "u1", "short_name": "j.klimova", "full_name": "Julia Klimova",
        "permission_group": "artist"}
PROJECT = {"kind": "project", "id": "p1", "alias": "colossus", "name": "Colossus"}

RUN = uuid.uuid4().hex[:6]

STATE: dict[str, Any] = {
    "inbox": [],
    "replies": [],
    "typing": {},
    "seq": 100000 + int(RUN[:4], 16) % 10000,
    "worker_url": "",
    "secret": "",
    "workers": {},
    "dialogs": {},
    "stop": {},
}

app = FastAPI(title="mock synx")


def _push(payload: dict[str, Any]) -> tuple[bool, str]:
    url = STATE["worker_url"].rstrip("/") + "/synx/inbox"
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    ts = str(int(time.time()))
    sig = hmac.new(STATE["secret"].encode(), f"{ts}.".encode() + raw,
                   hashlib.sha256).hexdigest()
    try:
        r = requests.post(url, data=raw, timeout=5, headers={
            "Content-Type": "application/json",
            "X-Synx-Timestamp": ts,
            "X-Synx-Signature": sig,
        })
        return r.status_code < 300, f"{r.status_code}"
    except Exception as exc:
        return False, str(exc)


def _auth(request: Request) -> dict[str, Any]:
    if request.headers.get("authorization", "").startswith("Bearer "):
        return BOT
    if request.cookies.get("synx_session") == "test-session":
        return BOT
    raise HTTPException(401, "unauthorized")


@app.post("/api/auth/login")
def login(payload: dict):
    return {"user": BOT, "ok": True}


@app.get("/api/auth/me")
def me(request: Request):
    return _auth(request)


@app.post("/api/bots/workers/register")
def register(request: Request, payload: dict):
    _auth(request)
    worker_id = "w1"
    STATE["workers"][worker_id] = {"url": payload.get("url"),
                                   "last_seen": time.time()}
    return {"worker_id": worker_id, "secret": STATE["secret"]}


@app.post("/api/bots/workers/{worker_id}/heartbeat")
def heartbeat(worker_id: str, request: Request, payload: dict):
    _auth(request)
    worker = STATE["workers"].setdefault(worker_id, {})
    worker["last_seen"] = time.time()
    return {"ok": True, "pending": len([i for i in STATE["inbox"] if not i.get("acked")])}


@app.get("/api/bots/inbox")
def inbox(request: Request, after: int = 0, limit: int = 20):
    _auth(request)
    items = [i for i in STATE["inbox"] if i["seq"] > after][:limit]
    return {"items": items, "last": items[-1]["seq"] if items else after}


@app.post("/api/bots/inbox/{seq}/ack")
def inbox_ack(seq: int, request: Request):
    _auth(request)
    for item in STATE["inbox"]:
        if item["seq"] == seq:
            item["acked"] = True
    return {"ok": True}


@app.post("/api/bots/dialogs/{dialog_id}/typing")
def typing(dialog_id: str, request: Request):
    _auth(request)
    STATE["typing"][dialog_id] = time.time()
    return {"ok": True}


@app.post("/api/bots/dialogs/{dialog_id}/token")
def dialog_token(dialog_id: str, request: Request):
    _auth(request)
    token = "dialog-" + dialog_id
    STATE["dialogs"][dialog_id] = token
    return {"token": token,
            "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}


@app.post("/api/direct/{user_id}/messages")
async def send_dm(user_id: str, request: Request,
                  body: str = Form(""),
                  files: list[UploadFile] | None = File(None)):
    _auth(request)
    saved = []
    for f in files or []:
        saved.append({"name": f.filename, "size": len(await f.read())})
    rid = "r" + uuid.uuid4().hex[:10]
    reply = {"id": rid, "to": user_id, "body": body, "files": saved,
             "history": [body], "author_id": BOT["id"],
             "at": datetime.now(timezone.utc).isoformat()}
    STATE["replies"].append(reply)
    return {"ok": True, "comments": [{
        "id": rid, "author_id": BOT["id"], "author": BOT["short_name"],
        "body": body, "attachments": saved,
        "created_at": reply["at"], "updated_at": None}]}


@app.patch("/api/direct/messages/{message_id}")
def edit_dm(message_id: str, request: Request, payload: dict = Body(...)):
    _auth(request)
    for reply in reversed(STATE["replies"]):
        if reply["id"] == message_id:
            reply["body"] = str(payload.get("body") or "")
            reply["history"].append(reply["body"])
            return {"ok": True}
    raise HTTPException(404, "Message not found")


@app.get("/api/bots/dialogs/{dialog_id}/control")
def control(dialog_id: str, request: Request):
    _auth(request)
    return {"stop": bool(STATE["stop"].get(dialog_id))}


@app.post("/api/bots/dialogs/{dialog_id}/control/ack")
def control_ack(dialog_id: str, request: Request):
    _auth(request)
    STATE["stop"][dialog_id] = False
    return {"ok": True}


@app.post("/admin/stop")
def admin_stop(payload: dict = Body(default={})):
    dialog_id = str(payload.get("dialog") or "d1")
    STATE["stop"][dialog_id] = True
    return {"ok": True, "dialog": dialog_id}


@app.get("/files/{file_id}")
def files(file_id: str, request: Request):
    _auth(request)
    return JSONResponse({"id": file_id})


@app.post("/admin/dm")
def admin_dm(payload: dict):
    """Сымитировать сообщение пользователя боту."""
    STATE["seq"] += 1
    dialog_id = "d1"
    token = STATE["dialogs"].setdefault(dialog_id, "dialog-" + dialog_id)
    item = {
        "v": 1,
        "event": "dm",
        "seq": STATE["seq"],
        "bot": BOT,
        "dialog": {"id": dialog_id, "token": token,
                   "expires_at": (datetime.now(timezone.utc)
                                  + timedelta(hours=1)).isoformat()},
        "scope": PROJECT,
        "user": USER,
        "message": {"id": f"{RUN}-m{STATE['seq']}", "body": payload.get("body", ""),
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "attachments": payload.get("attachments") or []},
    }
    STATE["inbox"].append(item)
    ok, detail = _push(item)
    return {"ok": True, "seq": item["seq"], "pushed": ok, "push": detail}


@app.get("/admin/replies")
def admin_replies(clear: bool = False):
    data = list(STATE["replies"])
    if clear:
        STATE["replies"].clear()
    return {"replies": data}


@app.get("/admin/state")
def admin_state():
    return {"typing": STATE["typing"], "workers": STATE["workers"],
            "inbox": len(STATE["inbox"])}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8899)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--worker-url", default="http://127.0.0.1:8771")
    ap.add_argument("--secret", default="test-secret")
    args = ap.parse_args()
    STATE["worker_url"] = args.worker_url
    STATE["secret"] = args.secret
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
