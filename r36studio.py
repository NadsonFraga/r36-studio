"""R36Studio desktop launcher (FastAPI backend + native Windows 10/11 window integration via PyWebView)."""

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

# Win32 constants for Plan A (integrated titlebar with native Aero Snap / DWM frame)
_WM_NCDESTROY = 0x0082
_WM_NCCALCSIZE = 0x0083
_WM_NCHITTEST = 0x0084
_WM_NCLBUTTONDOWN = 0x00A1
_WM_SETICON = 0x0080

_HTCLIENT = 1
_HTCAPTION = 2
_HTTOP = 12
_HTTOPLEFT = 13
_HTTOPRIGHT = 14

_SW_MINIMIZE = 6
_SW_MAXIMIZE = 3
_SW_RESTORE = 9
_MONITOR_DEFAULTTONEAREST = 2

_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_USE_IMMERSIVE_DARK_MODE_OLD = 19
_DWMWA_CAPTION_COLOR = 35
_CAPTION_COLOR_SURFACE_1_BGR = 0x00151313  # #131315 (--surface-1)

_SUBCLASS_ID = 0x3653
_ACTIVE_SUBCLASS_PROCS: dict[int, Any] = {}


class _MARGINS(ctypes.Structure):
    _fields_ = [
        ("cxLeftWidth", ctypes.c_int),
        ("cxRightWidth", ctypes.c_int),
        ("cyTopHeight", ctypes.c_int),
        ("cyBottomHeight", ctypes.c_int),
    ]


class _NCCALCSIZE_PARAMS(ctypes.Structure):
    _fields_ = [
        ("rgrc", ctypes.wintypes.RECT * 3),
        ("lppos", ctypes.c_void_p),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.wintypes.DWORD),
        ("rcMonitor", ctypes.wintypes.RECT),
        ("rcWork", ctypes.wintypes.RECT),
        ("dwFlags", ctypes.wintypes.DWORD),
    ]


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


def _get_window_dpi(user32: Any, hwnd: int) -> int:
    try:
        get_dpi = user32.GetDpiForWindow
        get_dpi.argtypes = [ctypes.wintypes.HWND]
        get_dpi.restype = ctypes.wintypes.UINT
        dpi = int(get_dpi(hwnd))
        return dpi if dpi > 0 else 96
    except Exception:
        return 96


def _install_integrated_chrome_subclass(hwnd: int) -> bool:
    """Install Plan A Win32 subclassing (WM_NCCALCSIZE + WM_NCHITTEST + DWM frame extend)."""
    if sys.platform != "win32" or not hwnd:
        return False

    try:
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        comctl32 = ctypes.windll.comctl32

        LRESULT = ctypes.c_ssize_t
        WPARAM = ctypes.c_size_t
        LPARAM = ctypes.c_ssize_t
        UINT_PTR = ctypes.c_size_t
        DWORD_PTR = ctypes.c_size_t

        SUBCLASSPROC = ctypes.WINFUNCTYPE(
            LRESULT,
            ctypes.wintypes.HWND,
            ctypes.wintypes.UINT,
            WPARAM,
            LPARAM,
            UINT_PTR,
            DWORD_PTR,
        )

        comctl32.SetWindowSubclass.argtypes = [
            ctypes.wintypes.HWND,
            SUBCLASSPROC,
            UINT_PTR,
            DWORD_PTR,
        ]
        comctl32.SetWindowSubclass.restype = ctypes.wintypes.BOOL

        comctl32.RemoveWindowSubclass.argtypes = [
            ctypes.wintypes.HWND,
            SUBCLASSPROC,
            UINT_PTR,
        ]
        comctl32.RemoveWindowSubclass.restype = ctypes.wintypes.BOOL

        comctl32.DefSubclassProc.argtypes = [
            ctypes.wintypes.HWND,
            ctypes.wintypes.UINT,
            WPARAM,
            LPARAM,
        ]
        comctl32.DefSubclassProc.restype = LRESULT

        user32.IsZoomed.argtypes = [ctypes.wintypes.HWND]
        user32.IsZoomed.restype = ctypes.wintypes.BOOL

        user32.GetWindowRect.argtypes = [ctypes.wintypes.HWND, ctypes.POINTER(ctypes.wintypes.RECT)]
        user32.GetWindowRect.restype = ctypes.wintypes.BOOL

        user32.MonitorFromWindow.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.DWORD]
        user32.MonitorFromWindow.restype = ctypes.wintypes.HANDLE

        user32.GetMonitorInfoW.argtypes = [ctypes.wintypes.HANDLE, ctypes.POINTER(_MONITORINFO)]
        user32.GetMonitorInfoW.restype = ctypes.wintypes.BOOL

        dwmapi.DwmExtendFrameIntoClientArea.argtypes = [ctypes.wintypes.HWND, ctypes.POINTER(_MARGINS)]
        dwmapi.DwmExtendFrameIntoClientArea.restype = ctypes.c_long

        def _subclass_proc(
            msg_hwnd: int,
            msg: int,
            w_param: int,
            l_param: int,
            _subclass_id: int,
            _ref_data: int,
        ) -> int:
            if msg == _WM_NCCALCSIZE and w_param == 1 and l_param:
                params = ctypes.cast(l_param, ctypes.POINTER(_NCCALCSIZE_PARAMS)).contents
                if user32.IsZoomed(msg_hwnd):
                    # Compensate maximized client rect with monitor rcWork so taskbar is never covered
                    hmon = user32.MonitorFromWindow(msg_hwnd, _MONITOR_DEFAULTTONEAREST)
                    if hmon:
                        mi = _MONITORINFO()
                        mi.cbSize = ctypes.sizeof(_MONITORINFO)
                        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                            params.rgrc[0].left = mi.rcWork.left
                            params.rgrc[0].top = mi.rcWork.top
                            params.rgrc[0].right = mi.rcWork.right
                            params.rgrc[0].bottom = mi.rcWork.bottom
                            return 0
                orig_top = params.rgrc[0].top
                res = comctl32.DefSubclassProc(msg_hwnd, msg, w_param, l_param)
                params.rgrc[0].top = orig_top
                return res

            if msg == _WM_NCHITTEST:
                hit = comctl32.DefSubclassProc(msg_hwnd, msg, w_param, l_param)
                if hit == _HTCLIENT and not user32.IsZoomed(msg_hwnd):
                    x = ctypes.c_short(l_param & 0xFFFF).value
                    y = ctypes.c_short((l_param >> 16) & 0xFFFF).value
                    rc = ctypes.wintypes.RECT()
                    if user32.GetWindowRect(msg_hwnd, ctypes.byref(rc)):
                        dpi = _get_window_dpi(user32, msg_hwnd)
                        top_border = max(6, int(round(6 * dpi / 96.0)))
                        side_corner = max(8, int(round(8 * dpi / 96.0)))
                        if 0 <= (y - rc.top) < top_border:
                            if (x - rc.left) < side_corner:
                                return _HTTOPLEFT
                            if (rc.right - x) < side_corner:
                                return _HTTOPRIGHT
                            return _HTTOP
                return hit

            if msg == _WM_NCDESTROY:
                proc_ref = _ACTIVE_SUBCLASS_PROCS.pop(int(msg_hwnd), None)
                if proc_ref is not None:
                    comctl32.RemoveWindowSubclass(msg_hwnd, proc_ref, _SUBCLASS_ID)

            return comctl32.DefSubclassProc(msg_hwnd, msg, w_param, l_param)

        proc = SUBCLASSPROC(_subclass_proc)
        ok = bool(comctl32.SetWindowSubclass(hwnd, proc, _SUBCLASS_ID, 0))
        if not ok:
            return False

        # Keep a strong global reference to prevent GC of the ctypes callback
        _ACTIVE_SUBCLASS_PROCS[hwnd] = proc

        # Extend 1px top frame into client area to preserve Win11 rounded corners and native shadow
        margins = _MARGINS(0, 0, 1, 0)
        dwmapi.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins))
        return True
    except Exception:
        return False


def _configure_windows_window(
    window: Any,
    icon_path: Path,
    js_api: "WindowApi",
    *,
    force_native_titlebar: bool = False,
) -> None:
    """Apply dark DWM styling, custom .ico and Plan A integrated chrome (with automatic Plan B fallback)."""
    mode = "native"
    hwnd = 0
    if sys.platform != "win32":
        js_api.set_window_mode("native", 0)
        return

    try:
        native = None
        # Wait briefly for the native WinForms handle to materialize
        for _ in range(50):
            native = getattr(window, "native", None)
            if native is not None:
                try:
                    if getattr(native, "IsHandleCreated", True):
                        hwnd = int(native.Handle.ToInt64())
                except Exception:
                    hwnd = 0
            if not hwnd:
                hwnd = int(ctypes.windll.user32.FindWindowW(None, "R36Studio") or 0)
            if hwnd:
                break
            time.sleep(0.05)

        if not hwnd:
            js_api.set_window_mode("native", 0)
            return

        dwmapi = ctypes.windll.dwmapi
        user32 = ctypes.windll.user32
        SWP_FLAGS = 0x0001 | 0x0002 | 0x0004 | 0x0020  # NOSIZE|NOMOVE|NOZORDER|FRAMECHANGED

        # 1. Enable immersive dark mode (attr 20 on Win11/Win10 20H1+, attr 19 on older Win10)
        dark_val = ctypes.c_int(1)
        dwmapi.DwmSetWindowAttribute(hwnd, _DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(dark_val), ctypes.sizeof(dark_val))
        dwmapi.DwmSetWindowAttribute(hwnd, _DWMWA_USE_IMMERSIVE_DARK_MODE_OLD, ctypes.byref(dark_val), ctypes.sizeof(dark_val))

        # 2. Match Windows 11 caption color to --surface-1 (#131315 -> BGR 0x00151313)
        caption_bgr = ctypes.c_int(_CAPTION_COLOR_SURFACE_1_BGR)
        dwmapi.DwmSetWindowAttribute(hwnd, _DWMWA_CAPTION_COLOR, ctypes.byref(caption_bgr), ctypes.sizeof(caption_bgr))

        # 3. Replace default Python icon with R36Studio custom .ico (small + big)
        if icon_path.is_file():
            IMAGE_ICON = 1
            LR_LOADFROMFILE = 0x0010
            hicon_small = user32.LoadImageW(None, str(icon_path), IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
            hicon_big = user32.LoadImageW(None, str(icon_path), IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
            if hicon_small:
                user32.SendMessageW(hwnd, _WM_SETICON, 0, hicon_small)
            if hicon_big:
                user32.SendMessageW(hwnd, _WM_SETICON, 1, hicon_big)

        # 4. Plan A (integrated menubar chrome) unless --native-titlebar forces Plan B.
        # comctl32.SetWindowSubclass requires execution on the window's owning UI thread.
        if not force_native_titlebar and native is not None and hasattr(native, "Invoke"):
            plan_a_result = {"ok": False}

            def _apply_plan_a_on_ui_thread() -> None:
                if _install_integrated_chrome_subclass(hwnd):
                    user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, SWP_FLAGS)
                    plan_a_result["ok"] = True

            try:
                from System import Action

                native.Invoke(Action(_apply_plan_a_on_ui_thread))
                if plan_a_result["ok"]:
                    mode = "integrated"
            except Exception:
                mode = "native"

        # Force non-client frame repaint on Plan B / fallback so dark caption renders immediately
        if mode != "integrated":
            user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, SWP_FLAGS)
    except Exception:
        mode = "native"
    finally:
        js_api.set_window_mode(mode, hwnd)


class WindowApi:
    """JS <-> PyWebView bridge for integrated Windows chrome, drag/Aero Snap and window controls."""

    def __init__(self, *, wait_for_mode: bool = True) -> None:
        self._window: Any = None
        self._hwnd: int = 0
        self._mode: str = "native"
        self._mode_ready = threading.Event()
        if not wait_for_mode:
            self._mode_ready.set()

    def attach(self, window: Any) -> None:
        self._window = window

    def set_window_mode(self, mode: str, hwnd: int = 0) -> None:
        self._mode = "integrated" if mode == "integrated" else "native"
        if hwnd:
            self._hwnd = int(hwnd)
        self._mode_ready.set()

    def _resolve_hwnd(self) -> int:
        if self._hwnd:
            return self._hwnd
        native = getattr(self._window, "native", None)
        if native is not None:
            try:
                self._hwnd = int(native.Handle.ToInt64())
            except Exception:
                pass
        return self._hwnd

    def get_window_mode(self) -> str:
        self._mode_ready.wait(timeout=2.5)
        return self._mode

    def is_maximized(self) -> bool:
        if sys.platform != "win32":
            return False
        hwnd = self._resolve_hwnd()
        if not hwnd:
            return False
        try:
            user32 = ctypes.windll.user32
            user32.IsZoomed.argtypes = [ctypes.wintypes.HWND]
            user32.IsZoomed.restype = ctypes.wintypes.BOOL
            return bool(user32.IsZoomed(hwnd))
        except Exception:
            return False

    def minimize(self) -> None:
        if sys.platform == "win32":
            hwnd = self._resolve_hwnd()
            if hwnd:
                try:
                    ctypes.windll.user32.ShowWindow(hwnd, _SW_MINIMIZE)
                    return
                except Exception:
                    pass
        if self._window and hasattr(self._window, "minimize"):
            self._window.minimize()

    def toggle_maximize(self) -> bool:
        if sys.platform == "win32":
            hwnd = self._resolve_hwnd()
            if hwnd:
                try:
                    was_max = self.is_maximized()
                    cmd = _SW_RESTORE if was_max else _SW_MAXIMIZE
                    ctypes.windll.user32.ShowWindow(hwnd, cmd)
                    return not was_max
                except Exception:
                    pass
        if self._window:
            if hasattr(self._window, "maximize"):
                self._window.maximize()
                return True
        return False

    def start_drag(self) -> None:
        if sys.platform != "win32":
            return
        hwnd = self._resolve_hwnd()
        if not hwnd:
            return

        def _trigger_native_drag() -> None:
            try:
                user32 = ctypes.windll.user32
                user32.ReleaseCapture()
                user32.SendMessageW(hwnd, _WM_NCLBUTTONDOWN, _HTCAPTION, 0)
            except Exception:
                pass

        # Dispatch onto the WinForms UI thread asynchronously so native drag + Aero Snap work cleanly
        native = getattr(self._window, "native", None)
        if native is not None and hasattr(native, "BeginInvoke"):
            try:
                from System import Action

                native.BeginInvoke(Action(_trigger_native_drag))
                return
            except Exception:
                pass

        try:
            user32 = ctypes.windll.user32
            user32.ReleaseCapture()
            user32.PostMessageW(hwnd, _WM_NCLBUTTONDOWN, _HTCAPTION, 0)
        except Exception:
            pass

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
        "--native-titlebar",
        action="store_true",
        help="Force Plan B native Windows titlebar instead of integrated topbar chrome",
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

        js_api = WindowApi(wait_for_mode=(sys.platform == "win32"))
        wa = _get_windows_work_area()
        init_w = min(1220, wa[0] - 48) if wa else 1200
        init_h = min(720, wa[1] - 40) if wa else 700
        icon_path = get_web_dir() / "assets" / "r36studio.ico"

        window = webview.create_window(
            title="R36Studio",
            url=url,
            width=max(760, init_w),
            height=max(520, init_h),
            min_size=(760, 520),
            background_color="#0c0c0d",
            frameless=False,
            js_api=js_api,
        )
        js_api.attach(window)
        webview.start(
            func=lambda: _configure_windows_window(
                window,
                icon_path,
                js_api,
                force_native_titlebar=args.native_titlebar,
            ),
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
