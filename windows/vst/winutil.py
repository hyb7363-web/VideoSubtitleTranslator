"""Windows 平台小工具:DPI、鼠标穿透、阻止睡眠。"""

from __future__ import annotations

import ctypes
import os
import subprocess
from ctypes import wintypes

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002

_IS_WINDOWS = os.name == "nt"


def set_dpi_awareness() -> None:
    """让界面在高分屏上不发虚。必须在创建 Tk 根窗口之前调用。"""
    if not _IS_WINDOWS:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PER_MONITOR_AWARE_V2
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


# ---------- 鼠标穿透 ----------


def _get_style(hwnd: int) -> int:
    user32 = ctypes.windll.user32
    if hasattr(user32, "GetWindowLongPtrW"):
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        return int(user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE))
    user32.GetWindowLongW.restype = ctypes.c_long
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    return int(user32.GetWindowLongW(hwnd, GWL_EXSTYLE))


def _set_style(hwnd: int, style: int) -> None:
    user32 = ctypes.windll.user32
    if hasattr(user32, "SetWindowLongPtrW"):
        user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style)
    else:
        user32.SetWindowLongW.restype = ctypes.c_long
        user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)


def set_click_through(hwnd: int, enabled: bool) -> bool:
    """开启后鼠标点击会直接穿过窗口落到下面的播放器上。"""
    if not _IS_WINDOWS or not hwnd:
        return False
    try:
        style = _get_style(hwnd)
        style |= WS_EX_LAYERED
        if enabled:
            style |= WS_EX_TRANSPARENT
        else:
            style &= ~WS_EX_TRANSPARENT
        _set_style(hwnd, style)
        return True
    except Exception:
        return False


def mark_tool_window(hwnd: int) -> None:
    """从 Alt+Tab 列表里隐藏悬浮窗。"""
    if not _IS_WINDOWS or not hwnd:
        return
    try:
        style = _get_style(hwnd)
        style |= WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        style &= ~WS_EX_LAYERED  # 保留原有分层属性由 set_click_through 管理
        _set_style(hwnd, style)
    except Exception:
        pass


# ---------- 阻止睡眠 ----------


def keep_awake(enabled: bool) -> bool:
    """运行期间阻止系统/屏幕休眠(对应 Android 版的屏幕常亮)。"""
    if not _IS_WINDOWS:
        return False
    try:
        flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED if enabled else 0)
        ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(flags))
        return True
    except Exception:
        return False


# ---------- 杂项 ----------


def reveal_in_explorer(path: str) -> None:
    """在资源管理器中定位文件。"""
    try:
        if _IS_WINDOWS:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
    except Exception:
        pass
