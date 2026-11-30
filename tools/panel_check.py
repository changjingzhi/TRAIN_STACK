#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""检查右侧决策面板是否能在默认窗口下一屏显示（不需要滚动）

    python tools/panel_check.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6 import QtWidgets

from quant_train.db import Database
from quant_train.ui.main_window import MainWindow
from quant_train.ui.theme import apply_theme


def main() -> int:
    app = QtWidgets.QApplication(sys.argv[:1])
    apply_theme(app)
    win = MainWindow(Database())
    win.resize(1240, 700)
    win.show()
    for _ in range(10):
        app.processEvents()

    panel = win.decision_panel
    sa = win.dock_decision.widget()
    viewport_h = sa.viewport().height() if isinstance(sa, QtWidgets.QScrollArea) else -1
    need_h = panel.sizeHint().height()
    content_h = panel.height()

    print(f"窗口 {win.width()}x{win.height()}")
    print(f"面板 sizeHint 高度 = {need_h}px，实际高度 = {content_h}px")
    print(f"滚动区视口高度 = {viewport_h}px")
    fits = viewport_h < 0 or need_h <= viewport_h
    print(f"是否一屏放下：{'是' if fits else '否（仍需滚动）'}")
    if not fits:
        print(f"  还差 {need_h - viewport_h}px")
    win.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
