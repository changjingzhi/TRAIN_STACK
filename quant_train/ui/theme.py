"""深色主题 QSS（沿用原软件 #0b0e11 深色调）"""
from __future__ import annotations

import sys


def apply_theme(app) -> None:
    """应用级主题：保证独立对话框/弹出窗也生效"""
    app.setStyle("Fusion")
    app.setStyleSheet(DARK_QSS)


def dark_titlebar(widget) -> None:
    """把窗口标题栏改为深色（Windows 10/11），非 Windows 直接返回"""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes

        hwnd = wintypes.HWND(int(widget.winId()))
        if not hwnd:
            return
        dwm = ctypes.windll.dwmapi
        one = ctypes.c_int(1)
        # 20 = Win11+ (DWMWA_USE_IMMERSIVE_DARK_MODE)，19 = 早期 Win10
        for attr in (20, 19):
            if dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(one),
                                         ctypes.sizeof(one)) == 0:
                break
    except Exception:
        pass

DARK_QSS = """
* { font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif; }
QMainWindow, QDialog { background: #0b0e11; }
QWidget { color: #eaecef; font-size: 12px; }
QDockWidget {
    titlebar-close-icon: none; titlebar-normal-icon: none;
    color: #848e9c; font-size: 12px;
}
QDockWidget::title {
    background: #151a21; padding: 6px 8px; border: 1px solid #232a33;
    border-bottom: none;
}
QGroupBox {
    border: 1px solid #232a33; border-radius: 4px; margin-top: 14px;
    padding-top: 8px; background: #10151b;
}
QGroupBox::title {
    subcontrol-origin: margin; left: 8px; padding: 0 4px; color: #848e9c;
}
QPushButton {
    background: #1c2430; border: 1px solid #2b3543; border-radius: 3px;
    padding: 5px 12px; color: #eaecef;
}
QPushButton:hover { background: #253040; border-color: #3a4757; }
QPushButton:disabled { color: #5b6675; background: #151a21; border-color: #222a35; }
QPushButton#buy { background: #b3313d; border-color: #d13b4a; font-weight: 600; }
QPushButton#buy:hover { background: #cc3a48; }
QPushButton#sell { background: #0b7a51; border-color: #0e9a66; font-weight: 600; }
QPushButton#sell:hover { background: #0e9a66; }
QPushButton#flat { background: #2a3240; }
QPushButton#next { background: #1f6feb; border-color: #3b82f6; font-weight: 600; padding: 8px 16px; }
QPushButton#next:disabled { background: #1a2331; border-color: #232a33; color: #5b6675; }
QPushButton:checked { background: #1f6feb; border-color: #3b82f6; }
QLineEdit, QDateEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit {
    background: #0d1218; border: 1px solid #2b3543; border-radius: 3px;
    padding: 3px 6px; selection-background-color: #1f6feb;
}
QDateEdit::drop-down {
    width: 18px; border-left: 1px solid #2b3543; background: #151a21;
}
QCalendarWidget QWidget#qt_calendar_navigationbar { background: #151a21; }
QCalendarWidget QToolButton {
    background: transparent; color: #eaecef; padding: 3px 6px;
}
QCalendarWidget QToolButton:hover { background: #253040; }
QCalendarWidget QAbstractItemView {
    background: #0d1218; color: #eaecef;
    selection-background-color: #1f6feb; selection-color: #ffffff;
}
QComboBox QAbstractItemView { background: #10151b; border: 1px solid #2b3543; }
QListWidget, QListView {
    background: #0d1218; border: 1px solid #2b3543;
    alternate-background-color: #10151b;
    selection-background-color: #1b2a45; selection-color: #ffffff;
}
QListWidget::item { padding: 3px 6px; }
QListWidget::item:selected { background: #1f6feb; color: #ffffff; }
QTableWidget, QTableView {
    background: #0d1218; gridline-color: #1e252f; border: 1px solid #232a33;
    selection-background-color: #1b2a45; alternate-background-color: #10151b;
}
QHeaderView::section {
    background: #151a21; color: #848e9c; border: none;
    border-right: 1px solid #232a33; border-bottom: 1px solid #232a33; padding: 4px;
}
QTabWidget::pane { border: 1px solid #232a33; }
QTabBar::tab {
    background: #151a21; color: #848e9c; padding: 5px 12px; border: 1px solid #232a33;
    border-bottom: none;
}
QTabBar::tab:selected { background: #1f6feb; color: #ffffff; }
QScrollBar:vertical { background: #0b0e11; width: 10px; }
QScrollBar::handle:vertical { background: #2b3543; border-radius: 5px; min-height: 24px; }
QScrollBar:horizontal { background: #0b0e11; height: 10px; }
QScrollBar::handle:horizontal { background: #2b3543; border-radius: 5px; }
QProgressBar {
    background: #0d1218; border: 1px solid #2b3543; border-radius: 3px;
    text-align: center; height: 18px;
}
QProgressBar::chunk { background: #1f6feb; border-radius: 2px; }
QStatusBar { background: #10151b; color: #848e9c; }
QMenuBar, QMenu { background: #151a21; color: #eaecef; border: none; }
QMenuBar::item { background: transparent; padding: 4px 10px; }
QMenuBar::item:selected, QMenu::item:selected { background: #1f6feb; }
QMenu::item { padding: 4px 22px 4px 18px; }
QMenu::separator { height: 1px; background: #232a33; margin: 4px 8px; }
QToolBar {
    background: #151a21; border: none; border-bottom: 1px solid #232a33;
    spacing: 4px; padding: 3px 4px;
}
QToolBar::separator { width: 1px; background: #232a33; margin: 3px 6px; }
QToolBar QToolButton {
    background: transparent; color: #eaecef; border: 1px solid transparent;
    border-radius: 3px; padding: 4px 9px;
}
QToolBar QToolButton:hover { background: #253040; border-color: #3a4757; }
QToolBar QToolButton:pressed { background: #1f6feb; }
QToolTip { background: #151a21; color: #eaecef; border: 1px solid #2b3543; }
QLabel#h1 { font-size: 16px; font-weight: 600; }
QLabel#dim { color: #848e9c; }
QLabel#up { color: #f6465d; font-weight: 600; }
QLabel#down { color: #0ecb81; font-weight: 600; }
QLabel#warn { color: #f0b90b; }
QCheckBox { spacing: 6px; }
"""
