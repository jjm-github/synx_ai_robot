#!/usr/bin/env python3
"""Synx AI Robot — native desktop window with a local FastAPI backend.

The UI is a real desktop window (pywebview), not a browser tab.  The FastAPI
server binds to localhost only and is started in a background thread.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import platform
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import uvicorn

import presence as presence_mod

from config import APP_VERSION, ensure_files, load_config


def _augment_tool_path() -> None:
    """Make bundled Windows tools (ffmpeg, poppler) available to subprocesses."""
    base = Path(os.environ.get("IIROBOT_TOOLS_DIR") or (Path(__file__).resolve().parent / "tools"))
    for sub in ("ffmpeg/bin", "ffmpeg", "poppler/Library/bin", "poppler/bin"):
        path = base / sub
        if not path.is_dir():
            continue
        current = os.environ.get("PATH", "")
        if str(path) not in current.split(os.pathsep):
            os.environ["PATH"] = str(path) + (os.pathsep + current if current else "")


_augment_tool_path()

from server import app


class ConsoleApi:
    """JS bridge for the separate console window."""

    def __init__(self):
        self._window = None

    def close_console(self):
        try:
            if self._window is not None:
                self._window.destroy()
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}


class DesktopApi:
    """Small JS bridge for native Save As / clipboard actions."""

    def __init__(self, base_url: str = ""):
        self.base_url = base_url.rstrip("/")
        self._console_window = None
        self._console_lock = threading.Lock()

    @staticmethod
    def _decode(data_url: str):
        import base64
        raw = data_url.split(",", 1)[-1]
        return base64.b64decode(raw)

    def _console_in_browser(self, reason: str = ""):
        try:
            import webbrowser
            webbrowser.open(self.base_url + "/console", new=1)
            return {"ok": True, "browser": True, "warning": reason}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "reason": reason}

    def open_console(self):
        """Open the robot console in its own native window (or focus it)."""
        try:
            import webview
        except Exception as exc:
            return self._console_in_browser(str(exc))
        with self._console_lock:
            if self._console_window is not None:
                try:
                    if self._console_window in webview.windows:
                        self._console_window.restore()
                        self._console_window.show()
                        return {"ok": True, "existing": True}
                except Exception:
                    pass
                self._console_window = None
            console_api = ConsoleApi()
            try:
                window = webview.create_window(
                    f"iiRobot {APP_VERSION} — консоль",
                    self.base_url + "/console",
                    width=1080,
                    height=740,
                    min_size=(560, 360),
                    text_select=True,
                    background_color="#101316",
                    js_api=console_api,
                )
            except Exception as exc:
                return self._console_in_browser(str(exc))
            if window is None:
                return self._console_in_browser("не удалось создать окно консоли")
            console_api._window = window
            self._console_window = window
            return {"ok": True}

    def save_chat_image(self, data_url: str, filename: str = "image.png"):
        try:
            import webview
            window = webview.windows[0] if webview.windows else None
            if not window:
                return {"ok": False, "error": "no window"}
            path = window.create_file_dialog(webview.SAVE_DIALOG, save_filename=filename)
            if not path:
                return {"ok": False, "cancelled": True}
            if isinstance(path, (list, tuple)):
                path = path[0]
            Path(path).write_bytes(self._decode(data_url))
            return {"ok": True, "path": str(path)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def save_text_file(self, text: str, filename: str = "chat.md"):
        try:
            import webview
            window = webview.windows[0] if webview.windows else None
            if not window:
                return {"ok": False, "error": "no window"}
            path = window.create_file_dialog(webview.SAVE_DIALOG, save_filename=filename)
            if not path:
                return {"ok": False, "cancelled": True}
            if isinstance(path, (list, tuple)):
                path = path[0]
            Path(path).write_text(text or "", encoding="utf-8")
            return {"ok": True, "path": str(path)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def pick_folder(self):
        try:
            import webview
            window = webview.windows[0] if webview.windows else None
            if not window:
                return {"ok": False, "error": "no window"}
            path = window.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=False)
            if not path:
                return {"ok": False, "cancelled": True}
            if isinstance(path, (list, tuple)):
                path = path[0]
            return {"ok": True, "path": str(path)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def open_url(self, url: str):
        try:
            import webbrowser
            webbrowser.open(url)
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def open_path(self, path: str):
        try:
            target = Path(path).expanduser()
            if not target.exists():
                return {"ok": False, "error": "file not found"}
            if platform.system() == "Windows":
                os.startfile(str(target))  # type: ignore[attr-defined]
            elif platform.system() == "Darwin":
                subprocess.Popen(["open", str(target)])
            else:
                subprocess.Popen(["xdg-open", str(target)])
            return {"ok": True, "path": str(target)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def copy_chat_image(self, data_url: str):
        raw = self._decode(data_url)
        try:
            import gi
            gi.require_version("Gtk", "3.0")
            gi.require_version("Gdk", "3.0")
            from gi.repository import Gtk, Gdk, GdkPixbuf
            import io
            loader = GdkPixbuf.PixbufLoader()
            loader.write(raw)
            loader.close()
            pixbuf = loader.get_pixbuf()
            clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
            clipboard.set_image(pixbuf)
            clipboard.store()
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}


def free_port(start: int = 8765) -> int:
    for port in range(start, start + 100):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("no free localhost port")


def _rust_gateway_exe() -> Path | None:
    """Rust-фасад, если он собран (`rust/target/{release,debug}/iirobot-gateway`)."""
    base = Path(__file__).resolve().parent
    names = ("iirobot-gateway.exe", "iirobot-gateway")
    # 1) упакованный бинарник (deb / установщик / бандл)
    for name in names:
        exe = base / "rust" / "bin" / name
        if exe.is_file():
            return exe
    # 2) локальная сборка cargo
    for profile in ("release", "debug"):
        for name in names:
            exe = base / "rust" / "target" / profile / name
            if exe.is_file():
                return exe
    return None


def start_rust_gateway(exe: Path, port: int) -> subprocess.Popen:
    """Запускает Rust-шлюз; Python-сервер он поднимет сам как сайдкар."""
    env = {**os.environ, "IIROBOT_NO_GATEWAY": "1",
           "IIROBOT_ROOT": str(Path(__file__).resolve().parent)}
    if getattr(sys, "frozen", False):
        # В замороженной сборке нет main.py/.venv: шлюз должен запускать
        # этот же исполняемый файл с --server-only.
        env["IIROBOT_SIDECAR_EXE"] = sys.executable
    return subprocess.Popen(
        [str(exe), "--port", str(port), "--parent-pid", str(os.getpid())],
        cwd=str(Path(__file__).resolve().parent),
        env=env,
    )


def wait_server(url: str, timeout: float = 15.0,
                proc: subprocess.Popen | None = None) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if proc is not None and proc.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(url + "/api/health", timeout=1) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--server-only", action="store_true", help="run FastAPI without opening a window")
    ap.add_argument("--no-rust", action="store_true",
                    help="run the all-Python server even if the Rust gateway is built")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args()

    ensure_files()
    cfg = load_config()

    # Онлайн-статус в synx, пока процесс жив (см. presence.py).
    if (os.environ.get("IIROBOT_NO_PRESENCE") or "").strip().lower() \
            not in ("1", "true", "yes"):
        try:
            presence_mod.start(cfg, APP_VERSION)
        except Exception:
            pass

    port = args.port or free_port()
    url = f"http://{args.host}:{port}"

    # Всегда, когда сборка доступна, публичный порт держит Rust-фасад
    # (`rust/target/.../iirobot-gateway`). Он сам поднимает этот Python-сервер
    # как сайдкар на внутреннем порту, поэтому здесь uvicorn не нужен.
    # IIROBOT_NO_GATEWAY ставит сам Rust: так сайдкар не рекурсирует.
    gateway = None
    server = None
    exe = None
    if not args.server_only and not args.no_rust and not os.environ.get("IIROBOT_NO_GATEWAY"):
        exe = _rust_gateway_exe()
    if exe is not None:
        print(f"iiRobot: запускаю Rust-шлюз {exe}")
        gateway = start_rust_gateway(exe, port)
        if not wait_server(url, timeout=120, proc=gateway):
            code = gateway.poll()
            gateway.terminate()
            gateway.wait(timeout=10)
            if code is not None:
                raise SystemExit(f"Rust gateway exited with code {code}; see the log above")
            raise SystemExit("Rust gateway did not start; see the log above")
        print(f"iiRobot gateway: {url}")
    else:
        config = uvicorn.Config(app, host=args.host, port=port, log_level="warning",
                                access_log=False)
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, name="fastapi", daemon=True)
        thread.start()

    if args.server_only:
        wait_server(url)
        print(f"iiRobot server: {url}")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            if server is not None:
                server.should_exit = True
        return 0

    try:
        if not wait_server(url):
            raise SystemExit("FastAPI did not start")
        try:
            import webview  # pywebview
        except Exception as exc:
            raise SystemExit(
                "pywebview is not installed. Install requirements.txt or run with --server-only.\n"
                f"Original error: {exc}"
            )
        width = int(cfg.get("ui", {}).get("window_width", 1500))
        height = int(cfg.get("ui", {}).get("window_height", 960))
        webview.create_window(f"iiRobot {APP_VERSION}", url, width=width, height=height,
                              min_size=(1100, 700), confirm_close=True,
                              js_api=DesktopApi(url))
        gui = "gtk" if platform.system() == "Linux" and importlib.util.find_spec("gi") else None
        if gui:
            webview.start(gui=gui, debug=False)
        else:
            webview.start(debug=False)
    finally:
        if server is not None:
            server.should_exit = True
        if gateway is not None:
            gateway.terminate()
            try:
                gateway.wait(timeout=10)
            except subprocess.TimeoutExpired:
                gateway.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
