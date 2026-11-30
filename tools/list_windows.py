# -*- coding: utf-8 -*-
"""列出指定进程的全部顶层窗口（含不可见/最小化）"""
import ctypes
import sys
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.c_void_p]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsIconic.argtypes = [wintypes.HWND]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.c_void_p]


class RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


try:
    sys.stdout.reconfigure(errors="replace")
except Exception:
    pass

pid = int(sys.argv[1])
rows = []


@ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
def enum_proc(hwnd, _l):
    owner = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
    if owner.value != pid:
        return True
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 2)
    user32.GetWindowTextW(hwnd, buf, n + 2)
    r = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    rows.append((int(hwnd), buf.value, r.left, r.top,
                 r.right - r.left, r.bottom - r.top,
                 bool(user32.IsWindowVisible(hwnd)), bool(user32.IsIconic(hwnd))))
    return True


user32.EnumWindows(enum_proc, 0)
for hwnd, title, x, y, w, h, vis, minz in rows:
    print(f"hwnd={hwnd:<10} {w}x{h} at ({x},{y}) visible={vis} minimized={minz} title={title!r}")
