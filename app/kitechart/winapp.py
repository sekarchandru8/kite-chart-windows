"""Windows side of the desktop app: one copy at a time, the log file, message
boxes and the WebView2 check. No other module of the app is needed for these
(only store.py, for the data folder), so they work before anything else loads."""

from __future__ import annotations

import ctypes
import os
import sys
import winreg
from datetime import datetime

from . import store

TITLE = "Kite 2×2 Charts"            # the main window's title; also how a second start finds it
LOG_MAX_BYTES = 2 * 1024 * 1024      # past this, only the last LOG_KEEP_LINES are kept
LOG_KEEP_LINES = 5000
WEBVIEW2_URL = "https://developer.microsoft.com/microsoft-edge/webview2/"
_WEBVIEW2_KEY = r"Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"

_ERROR_ALREADY_EXISTS = 183
_SW_RESTORE = 9
_MB_ICONERROR, _MB_ICONINFORMATION, _MB_SETFOREGROUND = 0x10, 0x40, 0x10000

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32.CreateMutexW.restype = ctypes.c_void_p
_kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
_user32.FindWindowW.restype = ctypes.c_void_p
_user32.FindWindowW.argtypes = (ctypes.c_wchar_p, ctypes.c_wchar_p)
for _f in (_user32.IsIconic, _user32.SetForegroundWindow):
    _f.argtypes = (ctypes.c_void_p,)
_user32.ShowWindow.argtypes = (ctypes.c_void_p, ctypes.c_int)
_user32.MessageBoxW.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint)

_mutex = None                        # held (open) for as long as this copy runs


def message(text: str, error: bool = True) -> None:
    """A message box: a double-clicked app has no terminal to print to."""
    icon = _MB_ICONERROR if error else _MB_ICONINFORMATION
    _user32.MessageBoxW(None, text, "Kite Chart", icon | _MB_SETFOREGROUND)


def only_copy(name: str = "KiteChart-running") -> bool:
    """True if no other copy runs for this Windows user. Windows drops the
    mutex by itself when the app ends, however it ends."""
    global _mutex
    handle = _kernel32.CreateMutexW(None, 0, f"Local\\{name}")
    if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        return False
    _mutex = handle
    return True


def show_running_copy() -> bool:
    """Bring the open window forward; False if there is none (yet)."""
    hwnd = _user32.FindWindowW(None, TITLE)
    if not hwnd:
        return False
    if _user32.IsIconic(hwnd):
        _user32.ShowWindow(hwnd, _SW_RESTORE)
    _user32.SetForegroundWindow(hwnd)
    return True


def log_path() -> str:
    return os.path.join(store.DATA_DIR, "kitechart.log")


def trim_log(path: str) -> None:
    """Keep the log small: past LOG_MAX_BYTES, only its last LOG_KEEP_LINES."""
    try:
        if os.path.getsize(path) <= LOG_MAX_BYTES:
            return
        with open(path, "rb") as f:
            tail = f.read().splitlines(keepends=True)[-LOG_KEEP_LINES:]
        with open(path, "wb") as f:
            f.writelines(tail)
    except OSError:
        pass                         # no log yet, or it is open elsewhere: next time


def open_log() -> None:
    """Send everything the app prints or logs to kitechart.log. Must run before
    kite_client.py is imported (its log handler takes sys.stderr as it is then)."""
    path = log_path()
    trim_log(path)
    f = open(path, "a", encoding="utf-8", errors="backslashreplace", buffering=1)
    sys.stdout = sys.stderr = f
    print(f"--- {datetime.now():%Y-%m-%d %H:%M:%S} ---", file=f)


def webview2_version() -> str:
    """The installed Edge WebView2 runtime (it draws the window); "" if none."""
    for root, path in ((winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\WOW6432Node\\" + _WEBVIEW2_KEY),
                       (winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\" + _WEBVIEW2_KEY),
                       (winreg.HKEY_CURRENT_USER, "Software\\" + _WEBVIEW2_KEY)):
        try:
            with winreg.OpenKey(root, path) as key:
                version = str(winreg.QueryValueEx(key, "pv")[0])
        except OSError:
            continue
        if version and version != "0.0.0.0":
            return version
    return ""
