"""Live console buffer for the robot UI.

The desktop window shows a separate console with what the robot is doing:
tool calls, shell commands, their stdout/stderr and the resulting artifacts.
Everything is kept in a bounded in-memory ring so the UI can open the console
at any moment (including after a job has already finished).
"""
from __future__ import annotations

import shlex
import subprocess
import threading
import time
from typing import Any

MAX_ENTRIES = 6000

_LOCK = threading.Lock()
_ENTRIES: list[dict[str, Any]] = []
_SEQ = 0


def log(kind: str, text: Any, **fields: Any) -> dict[str, Any]:
    """Append one console entry and return a copy of it."""
    global _SEQ
    text = "" if text is None else str(text)
    with _LOCK:
        _SEQ += 1
        entry: dict[str, Any] = {
            "seq": _SEQ,
            "ts": time.time(),
            "kind": kind or "info",
            "text": text,
        }
        for key, value in fields.items():
            if value is not None:
                entry[key] = value
        _ENTRIES.append(entry)
        if len(_ENTRIES) > MAX_ENTRIES:
            del _ENTRIES[: len(_ENTRIES) - MAX_ENTRIES]
        return dict(entry)


def snapshot(since: int = 0, limit: int = 3000) -> list[dict[str, Any]]:
    """Return entries after ``since`` (or the newest ``limit`` for 0)."""
    try:
        since = int(since or 0)
    except Exception:
        since = 0
    try:
        limit = max(1, min(MAX_ENTRIES, int(limit or 3000)))
    except Exception:
        limit = 3000
    with _LOCK:
        if since > 0:
            rows = [dict(e) for e in _ENTRIES if int(e.get("seq") or 0) > since]
        else:
            rows = [dict(e) for e in _ENTRIES]
        return rows[-limit:]


def last_seq() -> int:
    with _LOCK:
        return _SEQ


def clear() -> None:
    with _LOCK:
        _ENTRIES.clear()


def _command_text(command: Any) -> str:
    if isinstance(command, str):
        return command
    try:
        return " ".join(shlex.quote(str(part)) for part in command)
    except Exception:
        return str(command)


def run_command(command: Any, *, shell: bool = False, cwd: str | None = None,
                timeout: float = 120, label: str = "script",
                env: dict[str, str] | None = None) -> dict[str, Any]:
    """Run a command, streaming stdout/stderr into the console buffer.

    Returns the same shape that the old ``subprocess.run(capture_output=True)``
    call produced: ``ok``, ``returncode``, ``stdout``, ``stderr`` and optional
    ``error``/``timed_out`` fields.
    """
    shown = _command_text(command)
    log("cmd", shown, label=label, cwd=cwd)
    started = time.time()
    try:
        proc = subprocess.Popen(
            command,
            shell=shell,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            text=True,
            errors="replace",
            bufsize=1,
            env=env,
        )
    except Exception as exc:
        log("err", f"{label}: не удалось запустить: {exc}", label=label)
        return {"ok": False, "returncode": None, "stdout": "", "stderr": "",
                "error": str(exc)}

    stdout_lines: list[str] = []
    stderr_lines: list[str] = []

    def pump(pipe: Any, bucket: list[str], kind: str) -> None:
        try:
            for line in iter(pipe.readline, ""):
                bucket.append(line)
                log(kind, line.rstrip("\r\n"), label=label)
        except Exception as exc:
            log("err", f"{label}: чтение вывода: {exc}", label=label)
        finally:
            try:
                pipe.close()
            except Exception:
                pass

    out_thread = threading.Thread(target=pump, args=(proc.stdout, stdout_lines, "out"),
                                  name="console-stdout", daemon=True)
    err_thread = threading.Thread(target=pump, args=(proc.stderr, stderr_lines, "err"),
                                  name="console-stderr", daemon=True)
    out_thread.start()
    err_thread.start()

    timed_out = False
    try:
        proc.wait(timeout=max(1, timeout))
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
    out_thread.join(timeout=5)
    err_thread.join(timeout=5)

    elapsed = time.time() - started
    code = proc.returncode
    ok = (not timed_out) and code == 0
    log("exit",
        f"{label}: код {code if code is not None else '—'} · {elapsed:.1f} с",
        label=label, code=code, ok=ok, timed_out=timed_out)
    result: dict[str, Any] = {
        "ok": ok,
        "returncode": code,
        "stdout": "".join(stdout_lines),
        "stderr": "".join(stderr_lines),
        "elapsed_sec": round(elapsed, 2),
    }
    if timed_out:
        result["error"] = f"timeout after {int(timeout)}s"
        result["timed_out"] = True
    return result
