"""Глобальное управление расходами токенов моделью робота.

* `request_stop()` — «Стоп»: любые новые обращения к модели запрещены;
  текущие циклы/фоновые потоки прерываются. `clear_stop()` вызывается при
  новом запросе пользователя.
* Учёт токенов: `begin(...)` открывает область (ответ в чате, фоновая
  сводка, разбор комментариев), `AIClient.chat_message` добавляет токены
  через `record_tokens()`, `end()` пишет сервисное событие `llm_events`
  для отображения в чате. Если обращение к модели идёт вне области,
  события пишутся сразу (ничего не тратится «молча»).
"""
from __future__ import annotations

import contextvars
import threading
from typing import Any


class LLMStopped(BaseException):
    """Прерывание из-за кнопки Stop.

    Наследуемся от BaseException, чтобы исключение не глоталось
    многочисленными `except Exception` внутри веток chat_turn.
    """


_STOP = threading.Event()


def request_stop() -> None:
    _STOP.set()


def clear_stop() -> None:
    _STOP.clear()


def is_stopped() -> bool:
    return _STOP.is_set()


def check_stop() -> None:
    if _STOP.is_set():
        raise LLMStopped("Остановлено пользователем")


_CURRENT: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "llm_usage_tracker", default=None)


def begin(label: str, session_id: str | None = None) -> contextvars.Token:
    tracker: dict[str, Any] = {
        "label": label,
        "session_id": session_id,
        "tokens_in": 0,
        "tokens_out": 0,
        "model": "",
    }
    return _CURRENT.set(tracker)


def _write_event(session_id: str | None, label: str, tokens_in: int,
                 tokens_out: int, model: str, status: str) -> None:
    try:
        import db  # локальный импорт: llm_control не должен тянуть db при импорте
        db.add_llm_event(
            session_id=session_id, label=label,
            tokens_in=int(tokens_in or 0), tokens_out=int(tokens_out or 0),
            model=model or "", status=status or "ok")
    except Exception:
        pass


def record_tokens(tokens_in: int, tokens_out: int, model: str = "") -> None:
    tokens_in = int(tokens_in or 0)
    tokens_out = int(tokens_out or 0)
    if not (tokens_in or tokens_out):
        return
    tracker = _CURRENT.get()
    if tracker is not None:
        tracker["tokens_in"] += tokens_in
        tracker["tokens_out"] += tokens_out
        if model:
            tracker["model"] = str(model)
        return
    # Вызов вне именованной области — всё равно показываем в чате.
    _write_event(None, "запрос к модели", tokens_in, tokens_out, model, "ok")


def flush(label: str | None = None) -> None:
    """Записать накопленные токены сервисной строкой, не закрывая область."""
    tracker = _CURRENT.get()
    if not tracker:
        return
    if tracker["tokens_in"] or tracker["tokens_out"]:
        _write_event(tracker["session_id"],
                     tracker["label"] if label is None else label,
                     tracker["tokens_in"], tracker["tokens_out"],
                     tracker["model"], "ok")
        tracker["tokens_in"] = 0
        tracker["tokens_out"] = 0


def end(token: contextvars.Token, status: str = "ok") -> None:
    tracker = _CURRENT.get()
    try:
        _CURRENT.reset(token)
    except Exception:
        pass
    if not tracker:
        return
    if tracker["tokens_in"] or tracker["tokens_out"] or status == "stopped":
        _write_event(tracker["session_id"], tracker["label"],
                     tracker["tokens_in"], tracker["tokens_out"],
                     tracker["model"], status)


def record_stop_event(label: str = "Остановлено пользователем") -> None:
    _write_event(None, label, 0, 0, "", "stopped")
