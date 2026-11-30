#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""离屏截图 + 布局自检（无需人工操作）

    python tools/shot.py [输出路径]
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6 import QtCore, QtWidgets

from quant_train.ui.main_window import MainWindow
from quant_train.ui.theme import apply_theme


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "_analysis" / "ui_qt.png"
    out.parent.mkdir(parents=True, exist_ok=True)

    app = QtWidgets.QApplication(sys.argv[:1])
    apply_theme(app)
    win = MainWindow()
    win.resize(1270, 715)
    win.show()
    app.processEvents()
    for _ in range(5):
        app.processEvents()

    print(f"窗口尺寸: {win.width()}x{win.height()}")
    for name in ("dock_order", "dock_decision", "dock_stats", "dock_pos",
                 "dock_trades", "dock_reviews", "dock_decisions"):
        d = getattr(win, name, None)
        if d is None:
            continue
        g = d.geometry()
        print(f"  {name:<15} visible={d.isVisible()!s:<5} "
              f"geom=({g.x()},{g.y()},{g.width()},{g.height()})")
    cg = win.centralWidget().geometry()
    print(f"  chart          geom=({cg.x()},{cg.y()},{cg.width()},{cg.height()})")

    win.grab().save(str(out))
    print(f"截图已保存: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
