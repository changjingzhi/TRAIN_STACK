"""记录类表格的独立窗口（由左上角按钮打开）

外观：**无边框深色卡片**，自带标题行与关闭按钮。
这样就不依赖 Windows 的系统标题栏——系统为浅色主题时，
原生标题栏会变成白色，出现「白底白字」看不清的问题。
"""
from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets

from .panels import TablePanel

# 弹窗自身的保底样式：即使应用主题没生效也不会出现白底白字
DIALOG_QSS = """
QDialog { background: #0b0e11; border: 1px solid #2b3543; }
QWidget { color: #eaecef; }
QLabel { color: #eaecef; }
QLabel#dlgTitle { color: #eaecef; font-size: 13px; font-weight: 600; }
QLabel#dim { color: #848e9c; }
QWidget#dlgHeader { background: #151a21; border-bottom: 1px solid #2b3543; }
QTableWidget, QTableView { color: #eaecef; background: #0d1218; }
"""


class DialogHeader(QtWidgets.QWidget):
    """无边框弹窗的可拖动标题行（记录 / 量价知识共用）"""

    def __init__(self, dialog: QtWidgets.QWidget):
        super().__init__(dialog)
        self._dlg = dialog
        self._drag: QtCore.QPoint | None = None
        self.setObjectName("dlgHeader")
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(QtCore.Qt.CursorShape.SizeAllCursor)

    def mousePressEvent(self, ev: QtGui.QMouseEvent) -> None:
        if ev.button() == QtCore.Qt.MouseButton.LeftButton:
            self._drag = ev.globalPosition().toPoint() - self._dlg.frameGeometry().topLeft()
            ev.accept()
            return
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev: QtGui.QMouseEvent) -> None:
        if self._drag is not None and ev.buttons() & QtCore.Qt.MouseButton.LeftButton:
            self._dlg.move(ev.globalPosition().toPoint() - self._drag)
            ev.accept()
            return
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev: QtGui.QMouseEvent) -> None:
        self._drag = None
        super().mouseReleaseEvent(ev)


class RecordsDialog(QtWidgets.QDialog):
    """非模态窗口：可以一边看记录一边继续交易"""

    def __init__(self, title: str, headers: list[str], widths: list[int],
                 refresh_cb, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setObjectName("records")
        self.resize(880, 440)
        self.setModal(False)
        # 无边框：不再依赖系统标题栏（浅色系统主题下会出现白色标题栏）
        self.setWindowFlags(QtCore.Qt.WindowType.Window
                            | QtCore.Qt.WindowType.FramelessWindowHint)

        # 深色保底：底色 + 调色板
        self.setStyleSheet(DIALOG_QSS)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        pal = self.palette()
        for role, color in (
            (QtGui.QPalette.ColorRole.Window, "#0b0e11"),
            (QtGui.QPalette.ColorRole.Base, "#0d1218"),
            (QtGui.QPalette.ColorRole.AlternateBase, "#10151b"),
            (QtGui.QPalette.ColorRole.WindowText, "#eaecef"),
            (QtGui.QPalette.ColorRole.Text, "#eaecef"),
            (QtGui.QPalette.ColorRole.ButtonText, "#eaecef"),
        ):
            pal.setColor(role, QtGui.QColor(color))
        self.setPalette(pal)

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(1, 1, 1, 1)
        lay.setSpacing(0)

        # -------- 自绘标题行（标题 + 条数 + 刷新 + 关闭，可拖动） --------
        self.header = DialogHeader(self)
        bar = QtWidgets.QHBoxLayout(self.header)
        bar.setContentsMargins(10, 6, 8, 6)
        bar.setSpacing(8)

        self.lbl_title = QtWidgets.QLabel(title)
        self.lbl_title.setObjectName("dlgTitle")
        bar.addWidget(self.lbl_title)

        self.lbl_info = QtWidgets.QLabel("")
        self.lbl_info.setObjectName("dim")
        bar.addWidget(self.lbl_info)
        bar.addStretch(1)

        self.btn_refresh = QtWidgets.QPushButton("刷新")
        self.btn_refresh.setFixedSize(58, 22)
        bar.addWidget(self.btn_refresh)
        self.btn_close = QtWidgets.QPushButton("关闭")
        self.btn_close.setFixedSize(58, 22)
        bar.addWidget(self.btn_close)

        lay.addWidget(self.header)

        self.table = TablePanel(headers, widths)
        lay.addWidget(self.table, 1)

        self.btn_refresh.clicked.connect(refresh_cb)
        self.btn_close.clicked.connect(self.close)

    def set_rows(self, rows: list[list[str]], colors: dict[int, str] | None = None) -> None:
        self.table.set_rows(rows, colors)
        self.lbl_info.setText(f"共 {len(rows)} 条")

    def keyPressEvent(self, ev: QtGui.QKeyEvent) -> None:
        if ev.key() == QtCore.Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(ev)
