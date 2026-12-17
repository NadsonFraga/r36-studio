"""R36Studio desktop launcher (FastAPI backend + native Windows 11 dark titlebar via PyWebView)."""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Optional

import psutil
import uvicorn

from r36studio.api.server import create_app
from r36studio.paths import get_web_dir

PID_FILE = Path(tempfile.gettempdir()) / "r36studio.pid"


def _ensure_stdio_for_windowless_python() -> None:
    """Prevent uvicorn/logging crashes when launched via pythonw.exe (where stdout/stderr are None)."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def _get_ancestor_pids(pid: int) -> set[int]:
    """Return pid and all of its parent/ancestor PIDs (critical for Windows venv pythonw.exe stub)."""
    ancestors: set[int] = {pid}
    try:
        proc = psutil.Process(pid)
        for parent in proc.parents():
            ancestors.add(parent.pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        pass
    return ancestors


def _is_r36studio_process(proc: psutil.Process, excluded_pids: set[int]) -> bool:
    if proc.pid in excluded_pids:
        return False
    try:
        name = (proc.name() or "").lower()
        if name not in {"python.exe", "pythonw.exe", "r36studio.exe"}:
            return False
        cmdline = proc.cmdline()
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        return False
    joined = " ".join(cmdline).lower()
    if "r36studio.py" not in joined:
        return False
    # Never kill internal UAC read-only ext4 helper calls
    if "--read-linux-ext4" in joined:
        return False
    return True


def _terminate_previous_instances() -> int:
    """Gracefully terminate any previously running R36Studio desktop instance before restarting."""
    excluded_pids = _get_ancestor_pids(os.getpid())
    targets: dict[int, psutil.Process] = {}

    if PID_FILE.is_file():
        try:
            old_pid = int(PID_FILE.read_text(encoding="utf-8").strip())
            if old_pid not in excluded_pids and psutil.pid_exists(old_pid):
                proc = psutil.Process(old_pid)
                if _is_r36studio_process(proc, excluded_pids):
                    targets[old_pid] = proc
        except Exception:
            pass

    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            if _is_r36studio_process(proc, excluded_pids):
                targets[proc.pid] = proc
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    if not targets:
        return 0

    for proc in targets.values():
        try:
            proc.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    _, alive = psutil.wait_procs(list(targets.values()), timeout=3.0)
    for proc in alive:
        try:
            proc.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return len(targets)


def _get_windows_work_area() -> Optional[tuple[int, int]]:
    """Return (width, height) of primary monitor working area excluding taskbar."""
    if sys.platform != "win32":
        return None
    try:
        rc = ctypes.wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rc), 0):
            return rc.right - rc.left, rc.bottom - rc.top
    except Exception:
        pass
    return None


def _apply_win11_dark_titlebar_and_icon(window: Any, icon_path: Path) -> None:
    """Apply native Windows 10/11 dark titlebar, caption color, and custom app icon."""
    if sys.platform != "win32":
        return
    try:
        hwnd = 0
        # Wait briefly for the native WinForms handle to materialize
        for _ in range(40):
            native = getattr(window, "native", None)
            if native is not None:
                try:
                    hwnd = int(native.Handle.ToInt64())
                except Exception:
                    hwnd = 0
            if not hwnd:
                hwnd = ctypes.windll.user32.FindWindowW(None, "R36Studio")
            if hwnd:
                break
            time.sleep(0.05)

        if not hwnd:
            return

        dwmapi = ctypes.windll.dwmapi
        user32 = ctypes.windll.user32

        # 1. Enable immersive dark mode (attr 20 on Win11/Win10 20H1+, attr 19 on older Win10)
        dark_val = ctypes.c_int(1)
        dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark_val), ctypes.sizeof(dark_val))
        dwmapi.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(dark_val), ctypes.sizeof(dark_val))

        # 2. Match Windows 11 caption color to our menubar background (#121212 -> BGR 0x00121212)
        caption_bgr = ctypes.c_int(0x00121212)
        dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(caption_bgr), ctypes.sizeof(caption_bgr))

        # 3. Replace default Python icon with R36Studio custom .ico (small + big)
        if icon_path.is_file():
            IMAGE_ICON = 1
            LR_LOADFROMFILE = 0x0010
            WM_SETICON = 0x0080
            hicon_small = user32.LoadImageW(None, str(icon_path), IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
            hicon_big = user32.LoadImageW(None, str(icon_path), IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
            if hicon_small:
                user32.SendMessageW(hwnd, WM_SETICON, 0, hicon_small)
            if hicon_big:
                user32.SendMessageW(hwnd, WM_SETICON, 1, hicon_big)

        # Force non-client frame repaint so dark caption renders immediately
        SWP_FLAGS = 0x0001 | 0x0002 | 0x0004 | 0x0020  # NOSIZE|NOMOVE|NOZORDER|FRAMECHANGED
        user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, SWP_FLAGS)
    except Exception:
        pass


class WindowApi:
    """Minimal JS bridge for closing the window from the System -> Exit menu."""

    def __init__(self) -> None:
        self._window: Any = None

    def attach(self, window: Any) -> None:
        self._window = window

    def close(self) -> None:
        if self._window:
            self._window.destroy()


def _find_free_port(preferred: int = 8765) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", preferred))
            return preferred
        except OSError:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])


def _wait_for_server(url: str, timeout: float = 10.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/api/health", timeout=1.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.15)
    return False


def main() -> None:
    parser = argparse.ArgumentParser(description="R36Studio - R36S Handheld Manager")
    parser.add_argument("--port", type=int, default=8765, help="Local API port")
    parser.add_argument(
        "--browser",
        action="store_true",
        help="Open R36Studio in the default web browser instead of PyWebView",
    )
    parser.add_argument(
        "--restart",
        action="store_true",
        help="Close any running R36Studio instance before starting a fresh one",
    )
    parser.add_argument("--debug", action="store_true", help="Enable WebView DevTools")
    parser.add_argument("--read-linux-ext4", default="", help="Internal read-only ext4 helper mode")
    parser.add_argument("--out", default="", help="Output JSON path for ext4 helper")
    parser.add_argument("--err", default="", help="Error path for ext4 helper")
    args = parser.parse_args()

    if args.read_linux_ext4 and args.out:
        import json
        from r36studio.services.linux_partition_reader import inspect_linux_partition_direct

        try:
            rep = inspect_linux_partition_direct(args.read_linux_ext4)
            Path(args.out).write_text(json.dumps(rep, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception as exc:
            if args.err:
                Path(args.err).write_text(str(exc), encoding="utf-8")
            sys.exit(1)
        return

    _ensure_stdio_for_windowless_python()

    if args.restart:
        _terminate_previous_instances()

    try:
        PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass

    port = _find_free_port(args.port)
    url = f"http://127.0.0.1:{port}"
    app = create_app()

    is_windowless = Path(sys.executable).name.lower() == "pythonw.exe"
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        log_config=None if is_windowless else uvicorn.config.LOGGING_CONFIG,
    )
    server = uvicorn.Server(config)

    server_thread = threading.Thread(target=server.run, daemon=True)
    server_thread.start()

    if not _wait_for_server(url):
        raise RuntimeError("R36Studio local API server failed to start.")

    if args.browser:
        print(f"R36Studio running at {url} (press Ctrl+C to quit)")
        webbrowser.open(url)
        try:
            while server_thread.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            server.should_exit = True
        return

    try:
        import webview

        js_api = WindowApi()
        wa = _get_windows_work_area()
        init_w = min(1220, wa[0] - 48) if wa else 1200
        init_h = min(720, wa[1] - 40) if wa else 700
        icon_path = get_web_dir() / "assets" / "r36studio.ico"

        window = webview.create_window(
            title="R36Studio",
            url=url,
            width=max(900, init_w),
            height=max(560, init_h),
            min_size=(900, 560),
            background_color="#111113",
            frameless=False,
            js_api=js_api,
        )
        js_api.attach(window)
        webview.start(
            func=lambda: _apply_win11_dark_titlebar_and_icon(window, icon_path),
            debug=args.debug,
        )
    except Exception as exc:
        print(f"PyWebView unavailable ({exc}); falling back to default browser at {url}")
        webbrowser.open(url)
        try:
            while server_thread.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
    finally:
        server.should_exit = True
        try:
            if PID_FILE.is_file() and PID_FILE.read_text(encoding="utf-8").strip() == str(os.getpid()):
                PID_FILE.unlink()
        except OSError:
            pass


if __name__ == "__main__":
    main()
