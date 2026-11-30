"""应用入口"""
from __future__ import annotations

import sys

from PySide6 import QtWidgets

from .. import APP_NAME
from .main_window import MainWindow
from .theme import apply_theme


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    app = QtWidgets.QApplication(argv)   # Qt6 默认启用高 DPI 缩放
    app.setApplicationName(APP_NAME)
    apply_theme(app)

    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
