# -*- coding: utf-8 -*-
"""枚举顶层窗口并用 PrintWindow 抓图（含标题栏）

    python tools/shot_window.py                 # 列出所有可见顶层窗口
    python tools/shot_window.py 训练台          # 抓标题含关键字的窗口
"""
import ctypes
import sys
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6 import QtGui

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.c_void_p]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.GetWindowDC.argtypes = [wintypes.HWND]
user32.GetWindowDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                            ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]


class RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


class BMPHDR(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


class BMPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BMPHDR), ("bmiColors", wintypes.DWORD * 3)]


def capture(hwnd: int, out: Path) -> tuple[int, int]:
    r = RECT()
    user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r))
    w, h = r.right - r.left, r.bottom - r.top
    if w <= 0 or h <= 0:
        return 0, 0
    # 高 DPI（125%/150%）下 PrintWindow 按物理像素绘制：
    # 位图若只按逻辑尺寸分配，就只会画出窗口左上角一小块，所以这里按 DPI 放大
    scale = 1.0
    try:
        user32.GetDpiForWindow.argtypes = [wintypes.HWND]
        user32.GetDpiForWindow.restype = wintypes.UINT
        scale = (user32.GetDpiForWindow(wintypes.HWND(hwnd)) or 96) / 96.0
    except Exception:  # noqa: BLE001
        pass
    W, H = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    hdc = user32.GetWindowDC(wintypes.HWND(hwnd))
    mdc = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, W, H)
    gdi32.SelectObject(mdc, bmp)
    user32.PrintWindow(wintypes.HWND(hwnd), mdc, 2)
    bi = BMPINFO()
    bi.bmiHeader.biSize = ctypes.sizeof(BMPHDR)
    bi.bmiHeader.biWidth = W
    bi.bmiHeader.biHeight = -H
    bi.bmiHeader.biPlanes = 1
    bi.bmiHeader.biBitCount = 32
    buf = ctypes.create_string_buffer(W * H * 4)
    gdi32.GetDIBits(mdc, bmp, 0, H, buf, ctypes.byref(bi), 0)
    img = QtGui.QImage(buf, W, H, QtGui.QImage.Format.Format_RGB32).copy()
    img.save(str(out))
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mdc)
    user32.ReleaseDC(wintypes.HWND(hwnd), hdc)
    return W, H


def main() -> int:
    try:   # GBK 控制台可能装不下部分窗口标题字符
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    keyword = sys.argv[1] if len(sys.argv) > 1 else ""
    found: list[tuple[int, str]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def enum_proc(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        title = buf.value
        r = RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        w, h = r.right - r.left, r.bottom - r.top
        if w > 200 and h > 100:
            found.append((int(hwnd), f"{title}  [{w}x{h}]"))
        return True

    user32.EnumWindows(enum_proc, 0)
    for hwnd, title in found:
        mark = "*" if (keyword and keyword in title) else " "
        print(f"{mark} {hwnd:>10}  {title}")
    if keyword:
        for hwnd, title in found:
            if keyword in title:
                out = ROOT / "_analysis" / "win_shot.png"
                w, h = capture(hwnd, out)
                print(f"captured {w}x{h} -> {out}")
                break
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
